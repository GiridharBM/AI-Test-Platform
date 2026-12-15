"""M17-A tests: the provider-independent inference interface.

Covers: disabled-by-default behaviour, backend registration, missing and
unknown providers, malformed backend output, backend exceptions, per-call
timeouts, legacy injected-backend compatibility, and deterministic fallback
at the diagnose_project level. No model, runtime, or GPU is involved: every
backend here is an in-process fake.
"""

import importlib
import os
import time

import pytest

from app.agents import llm
from app.core import config
from app.models.diagnosis import PotentialBug

_ATP_LLM_VARS = (
    "ATP_LLM_ENABLED",
    "ATP_LLM_PROVIDER",
    "ATP_LLM_TIMEOUT_SECONDS",
)

_FAILED_STDOUT = """\
/tests/test_calc.py::test_add_basic FAILED

============================= FAILURES =============================
________________________________ test_add_basic ________________________________
/tests/test_calc.py:7: in test_add_basic
    raise NotImplementedError('scaffold placeholder')
E   NotImplementedError: scaffold placeholder
1 failed in 0.2s
"""


class _FakeBackend:
    """Minimal in-process provider double with scripted outputs."""

    name = "fake"

    def __init__(
        self,
        analyze_result=None,
        tests_result=None,
        fix_result=None,
        error=None,
        delay=0,
    ):
        self._analyze_result = analyze_result
        self._tests_result = tests_result
        self._fix_result = fix_result
        self._error = error
        self._delay = delay
        self.calls: list[str] = []

    def _run(self, entry, result):
        self.calls.append(entry)
        if self._delay:
            time.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return result

    def analyze(self, context):
        return self._run("analyze", self._analyze_result)

    def suggest_tests(self, context):
        return self._run("suggest_tests", self._tests_result)

    def suggest_fix(self, context, findings):
        return self._run("suggest_fix", self._fix_result)


def _spec_dict(**overrides):
    base = {
        "target_qualified_name": "calc.add",
        "target_file": "calc.py",
        "target_type": "function",
        "priority": 2,
        "test_type": "unit",
        "suggested_test_name": "test_add_basic",
        "risk_score": 0.5,
    }
    base.update(overrides)
    return base


@pytest.fixture(autouse=True)
def _clean_registry():
    saved_backends = dict(llm._BACKENDS)
    saved_local = llm._LOCAL_BACKEND
    yield
    llm._BACKENDS.clear()
    llm._BACKENDS.update(saved_backends)
    llm._LOCAL_BACKEND = saved_local


@pytest.fixture
def llm_env(request):
    """Reload config with ATP_LLM_* overrides; restore afterwards."""

    def _apply(env):
        saved = {name: os.environ.get(name) for name in _ATP_LLM_VARS}
        for name in _ATP_LLM_VARS:
            os.environ.pop(name, None)
        os.environ.update(env)

        def _restore():
            for name, old in saved.items():
                if old is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = old
            importlib.reload(config)

        request.addfinalizer(_restore)
        return importlib.reload(config)

    return _apply


# ── Configuration: disabled by default, bounded, validated ───────────────

class TestLlmConfig:
    def test_disabled_by_default(self, llm_env):
        mod = llm_env({})
        assert mod.LLM_ENABLED is False
        assert mod.LLM_PROVIDER == "none"
        assert mod.LLM_TIMEOUT_SECONDS == 60

    @pytest.mark.parametrize("raw", ["1", "true", "True", "YES", "on", "  yes  "])
    def test_enabled_values(self, raw, llm_env):
        assert llm_env({"ATP_LLM_ENABLED": raw}).LLM_ENABLED is True

    @pytest.mark.parametrize("raw", ["0", "false", "False", "NO", "off"])
    def test_disabled_values(self, raw, llm_env):
        assert llm_env({"ATP_LLM_ENABLED": raw}).LLM_ENABLED is False

    @pytest.mark.parametrize("raw", ["2", "maybe", "enabled", "  "])
    def test_invalid_bool_rejected(self, raw, llm_env):
        with pytest.raises(ValueError):
            llm_env({"ATP_LLM_ENABLED": raw})

    def test_provider_override(self, llm_env):
        assert llm_env({"ATP_LLM_PROVIDER": "sidecar"}).LLM_PROVIDER == "sidecar"

    def test_timeout_override(self, llm_env):
        assert llm_env({"ATP_LLM_TIMEOUT_SECONDS": "10"}).LLM_TIMEOUT_SECONDS == 10

    @pytest.mark.parametrize("bad", ["0", "-3", "abc", "99999"])
    def test_timeout_bounds_rejected(self, bad, llm_env):
        with pytest.raises(ValueError):
            llm_env({"ATP_LLM_TIMEOUT_SECONDS": bad})

    @pytest.mark.parametrize("name", list(_ATP_LLM_VARS))
    def test_explicitly_empty_value_is_error(self, name, llm_env):
        with pytest.raises(ValueError):
            llm_env({name: ""})


# ── Registration ──────────────────────────────────────────────────────────

class TestRegistration:
    def test_empty_registry_by_default(self):
        assert llm.registered_providers() == []
        assert llm.get_backend("anything") is None

    def test_register_unregister_roundtrip(self):
        fake = _FakeBackend()
        assert llm.register_backend("fake", fake) == "fake"
        assert llm.registered_providers() == ["fake"]
        assert llm.get_backend("fake") is fake
        assert llm.unregister_backend("fake") is True
        assert llm.registered_providers() == []
        assert llm.unregister_backend("fake") is False

    def test_names_sorted_and_stripped(self):
        llm.register_backend("zeta", _FakeBackend())
        llm.register_backend("  alpha  ", _FakeBackend())
        assert llm.registered_providers() == ["alpha", "zeta"]

    @pytest.mark.parametrize("bad", ["", "   ", 123, None])
    def test_bad_name_rejected(self, bad):
        with pytest.raises(ValueError):
            llm.register_backend(bad, _FakeBackend())

    def test_incomplete_backend_rejected(self):
        class _Partial:
            name = "partial"

            def analyze(self, context):
                return None

        with pytest.raises(ValueError):
            llm.register_backend("partial", _Partial())
        assert llm.get_backend("partial") is None


# ── Disabled behaviour: never touches a backend ───────────────────────────

class TestDisabledBehaviour:
    def test_analyze_disabled_ignores_registered_backend(self, monkeypatch):
        fake = _FakeBackend(analyze_result={"description": "must not run"})
        llm.register_backend("fake", fake)
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", False)
        assert llm.analyze({"project_id": "p"}) is None
        assert fake.calls == []

    def test_new_methods_disabled_by_default(self, monkeypatch):
        fake = _FakeBackend(tests_result=[], fix_result=[])
        llm.register_backend("fake", fake)
        monkeypatch.setattr(config, "LLM_ENABLED", False)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        assert llm.suggest_tests({"project_id": "p"}) is None
        assert llm.suggest_fix({"project_id": "p"}, []) is None
        assert fake.calls == []


# ── Missing / unknown providers fail safe ─────────────────────────────────

class TestMissingBackend:
    def test_analyze_enabled_without_backend_raises(self, monkeypatch):
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "none")
        with pytest.raises(RuntimeError):
            llm.analyze({"project_id": "p"})

    def test_unknown_provider_raises(self, monkeypatch):
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "ghost")
        with pytest.raises(RuntimeError):
            llm.suggest_tests({"project_id": "p"})
        with pytest.raises(RuntimeError):
            llm.suggest_fix({"project_id": "p"}, [])

    def test_legacy_injected_backend_takes_precedence(self, monkeypatch):
        fake = _FakeBackend(analyze_result={"description": "legacy bug"})
        monkeypatch.setattr(llm, "_LOCAL_BACKEND", fake)
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        bug = llm.analyze({"project_id": "p"})
        assert isinstance(bug, PotentialBug)
        assert bug.description == "legacy bug"


# ── Result validation: malformed output never flows on ─────────────────────

class TestValidation:
    def test_analyze_accepts_mapping_and_instance(self, monkeypatch):
        llm.register_backend("fake", _FakeBackend(
            analyze_result={"description": "x", "confidence": 0.5, "model": "m"},
        ))
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        bug = llm.analyze({"project_id": "p"})
        assert isinstance(bug, PotentialBug)
        assert bug.confidence == 0.5

        direct = PotentialBug(description="direct")
        llm.register_backend("direct", _FakeBackend(analyze_result=direct))
        monkeypatch.setattr(config, "LLM_PROVIDER", "direct")
        assert llm.analyze({"project_id": "p"}) is direct

    def test_analyze_none_passthrough(self, monkeypatch):
        llm.register_backend("fake", _FakeBackend(analyze_result=None))
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        assert llm.analyze({"project_id": "p"}) is None

    @pytest.mark.parametrize("bad", [
        {},
        {"confidence": 0.5},
        {"description": "x", "confidence": 2.0},
        "oops",
        42,
        ["not", "a", "mapping"],
    ])
    def test_analyze_malformed_raises(self, bad, monkeypatch):
        llm.register_backend("fake", _FakeBackend(analyze_result=bad))
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        with pytest.raises(ValueError):
            llm.analyze({"project_id": "p"})

    def test_analyze_non_mapping_context_rejected(self, monkeypatch):
        llm.register_backend("fake", _FakeBackend())
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        with pytest.raises(ValueError):
            llm.analyze("not-a-mapping")

    def test_suggest_tests_contract(self, monkeypatch):
        llm.register_backend("fake", _FakeBackend(tests_result=[_spec_dict()]))
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        specs = llm.suggest_tests({"project_id": "p"})
        assert len(specs) == 1
        assert specs[0].suggested_test_name == "test_add_basic"
        assert specs[0].target_qualified_name == "calc.add"

    @pytest.mark.parametrize("bad", [
        {"not": "a list"},
        "oops",
        [{}],
        [_spec_dict(suggested_test_name=None)],
        [_spec_dict(priority=99)],
    ])
    def test_suggest_tests_malformed_raises(self, bad, monkeypatch):
        llm.register_backend("fake", _FakeBackend(tests_result=bad))
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        with pytest.raises(ValueError):
            llm.suggest_tests({"project_id": "p"})

    def test_suggest_fix_contract(self, monkeypatch):
        suggestion = {
            "file_path": "calc.py",
            "before": "return a - b",
            "after": "return a + b",
            "rationale": "operator looks flipped",
            "confidence": 0.7,
        }
        llm.register_backend("fake", _FakeBackend(fix_result=[suggestion]))
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        out = llm.suggest_fix({"project_id": "p"}, [{"finding_id": "f1"}])
        assert out == [suggestion]
        # Returned mappings are copies: mutating them cannot corrupt the backend.
        out[0]["after"] = "MUTATED"
        assert llm.get_backend("fake")._fix_result[0]["after"] == "return a + b"

    @pytest.mark.parametrize("bad", [
        {"file_path": "x"},
        [{"file_path": "calc.py", "before": "a"}],
        [{"file_path": "calc.py", "before": "a", "after": ""}],
        [{"file_path": "calc.py", "before": "a", "after": "b", "confidence": 2}],
        "oops",
    ])
    def test_suggest_fix_malformed_raises(self, bad, monkeypatch):
        llm.register_backend("fake", _FakeBackend(fix_result=bad))
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        with pytest.raises(ValueError):
            llm.suggest_fix({"project_id": "p"}, [])

    def test_suggest_fix_non_list_findings_rejected(self, monkeypatch):
        llm.register_backend("fake", _FakeBackend(fix_result=[]))
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        with pytest.raises(ValueError):
            llm.suggest_fix({"project_id": "p"}, "not-a-list")


# ── Exceptions and timeouts propagate for deterministic handling ──────────

class TestFailurePropagation:
    def test_backend_exception_propagates(self, monkeypatch):
        llm.register_backend("fake", _FakeBackend(error=RuntimeError("boom")))
        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        with pytest.raises(RuntimeError, match="boom"):
            llm.analyze({"project_id": "p"})

    def test_slow_backend_times_out(self, monkeypatch):
        llm.register_backend("slow", _FakeBackend(tests_result=[], delay=5))
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "slow")
        monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 1)
        with pytest.raises(TimeoutError):
            llm.suggest_tests({"project_id": "p"})

    def test_non_positive_timeout_rejected(self, monkeypatch):
        llm.register_backend("fake", _FakeBackend(tests_result=[]))
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "fake")
        monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 0)
        with pytest.raises(ValueError):
            llm.suggest_tests({"project_id": "p"})


# ── Deterministic fallback at the stage level ─────────────────────────────

class TestDeterministicFallback:
    def test_diagnose_project_falls_back_with_warning(self, monkeypatch, tmp_path):
        from app.models.execution import ExecutionSummary, TestExecutionResult
        from app.services import project_ingestion as ingestion
        from app.agents.diagnose import diagnose_project

        pid = ingestion.save_upload(
            [("calc.py", b"def add(a, b):\n    return a + b\n")], tmp_path
        ).project_id
        exec_result = TestExecutionResult(
            project_id=pid,
            overall_status="failed",
            exit_code=1,
            stdout=_FAILED_STDOUT,
            stderr="",
            summary=ExecutionSummary(),
        )
        ingestion.save_execution(tmp_path, exec_result.model_dump_json())

        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        result = diagnose_project(pid, tmp_path)

        # Deterministic core is intact: findings diagnosed, no AI bugs.
        assert result.summary.total_findings >= 1
        assert result.potential_bugs == []
        assert any(
            "Optional AI analysis unavailable" in w for w in result.warnings
        )

    def test_master_switch_gates_diagnosis_gate(self, monkeypatch, tmp_path):
        # Master off + stage flag on: silent skip, no backend touch, no
        # warning. Documents the M17-C2 gating contract.
        from app.models.execution import ExecutionSummary, TestExecutionResult
        from app.services import project_ingestion as ingestion
        from app.agents import llm
        from app.agents.diagnose import diagnose_project

        monkeypatch.setattr(llm, "_LOCAL_BACKEND", object())
        pid = ingestion.save_upload(
            [("calc.py", b"def add(a, b):\n    return a + b\n")], tmp_path
        ).project_id
        exec_result = TestExecutionResult(
            project_id=pid,
            overall_status="failed",
            exit_code=1,
            stdout=_FAILED_STDOUT,
            stderr="",
            summary=ExecutionSummary(),
        )
        ingestion.save_execution(tmp_path, exec_result.model_dump_json())

        monkeypatch.setattr(config, "DIAGNOSIS_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_ENABLED", False)
        result = diagnose_project(pid, tmp_path)

        assert result.summary.total_findings >= 1
        assert result.potential_bugs == []
        assert result.warnings == []
