"""M17-C1 tests: optional AI-assisted test generation.

Covers: disabled-by-default behaviour, valid suggestions rendered through
the deterministic renderer, rejection of unsupported/ungrounded/unsafe
specs, oversized-response truncation, timeout and unavailable fallbacks,
sandbox integration (files land where the sandbox executes, raw model text
never does), and security invariants for the new service module.
"""

import ast
import json
import time
from pathlib import Path

import pytest

from app.agents import llm
from app.core import config
from app.services import ai_testgen as ai_gen


@pytest.fixture(autouse=True)
def _clean_registry():
    saved_backends = dict(llm._BACKENDS)
    saved_local = llm._LOCAL_BACKEND
    yield
    llm._BACKENDS.clear()
    llm._BACKENDS.update(saved_backends)
    llm._LOCAL_BACKEND = saved_local


def _enable(monkeypatch):
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "GENERATE_AI_ENABLED", True)
    monkeypatch.setattr(config, "LLM_PROVIDER", "c1-fake")


class _FakeSuggestBackend:
    name = "c1-fake"

    def __init__(self, result=None, error=None, delay=0):
        self.result = result
        self.error = error
        self.delay = delay
        self.calls: list = []

    def analyze(self, context):
        return None

    def suggest_tests(self, context):
        self.calls.append(context)
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.result

    def suggest_fix(self, context, findings):
        return None


def _ai_spec(name="test_add_ai_basic", **overrides):
    base = {
        "target_qualified_name": "add",
        "target_file": "calc.py",
        "target_type": "function",
        "priority": 2,
        "test_type": "unit",
        "suggested_test_name": name,
        "risk_score": 0.5,
    }
    base.update(overrides)
    return base


def _mk_artifacts(ws):
    from app.services import project_discovery as discovery
    from app.services import project_ingestion as ingestion
    from app.services import project_profiler as profiler
    from app.services.call_graph import build_call_graph
    from app.services.test_planner import generate_test_plan

    pid = ingestion.save_upload(
        [("calc.py", b"def add(a, b):\n    return a + b\n")], ws
    ).project_id
    profile = profiler.profile_project(pid, ws)
    codemap = discovery.discover_project(pid, ws)
    source = (Path(ingestion.source_dir(ws, pid)) / "calc.py").read_text()
    plan = generate_test_plan(codemap, profile, build_call_graph([("calc.py", source)]))
    return pid, plan, codemap, profile


def _mk_result(plan, codemap, profile):
    from app.services.test_generator import generate_test_scaffolds

    return generate_test_scaffolds(plan, codemap, profile)


# ── Disabled by default ─────────────────────────────────────────────────

class TestDisabledByDefault:
    def test_stage_flag_defaults_off(self):
        assert config.GENERATE_AI_ENABLED is False

    def test_apply_is_noop_when_disabled(self, tmp_path):
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        before = result.model_dump_json()
        assert ai_gen.apply_ai_suggestions(result, plan, codemap, profile) == []
        assert result.model_dump_json() == before

    def test_apply_noop_master_on_stage_off(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "LLM_ENABLED", True)
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        before = result.model_dump_json()
        assert ai_gen.apply_ai_suggestions(result, plan, codemap, profile) == []
        assert result.model_dump_json() == before

    def test_suggest_silent_when_disabled(self, tmp_path):
        _, plan, codemap, _ = _mk_artifacts(tmp_path)
        specs, warnings = ai_gen.suggest_ai_specs(plan, codemap)
        assert specs == [] and warnings == []


# ── Valid suggestions ───────────────────────────────────────────────────

class TestValidSuggestions:
    def test_ai_specs_rendered_as_separate_files(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        fake = _FakeSuggestBackend(result=[_ai_spec()])
        llm.register_backend("c1-fake", fake)
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        det_files = [f.file_path for f in result.files]
        det_content = {f.file_path: f.content for f in result.files}

        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)

        paths = [f.file_path for f in result.files]
        assert "test_ai_calc.py" in paths
        # Deterministic files are untouched: additive only.
        for p in det_files:
            content = next(f.content for f in result.files if f.file_path == p)
            assert content == det_content[p]
        assert any("added 1 test file" in w for w in warnings)
        assert result.summary.total_files == len(det_files) + 1

    def test_ai_file_matches_deterministic_renderer(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=[_ai_spec()]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)

        from app.models.test_plan import TestSpec
        from app.services.test_generator import _build_source_index, _render_module

        spec = TestSpec.model_validate(_ai_spec())
        expected, _, _ = _render_module(
            "calc.py", [spec], _build_source_index(codemap), "pytest"
        )
        actual = next(f.content for f in result.files if f.file_path == "test_ai_calc.py")
        assert actual == expected

    def test_context_minimization(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        fake = _FakeSuggestBackend(result=[])
        llm.register_backend("c1-fake", fake)
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert len(fake.calls) == 1
        sent = json.dumps(fake.calls[0], default=str)
        assert "return a + b" not in sent  # no file contents sent
        assert '"qualified_name": "add"' in sent


# ── Rejection ───────────────────────────────────────────────────────────

class TestRejection:
    def test_unsupported_fields_rejected(self, tmp_path):
        from app.services.test_generator import _build_source_index

        _, _, codemap, _ = _mk_artifacts(tmp_path)
        bad = _ai_spec()
        bad["description"] = "RAW-MARKER-SHOULD-NEVER-LAND"
        bad["code"] = "import os; os.system('x')"
        spec, reason = ai_gen._validate_ai_spec(
            bad, 0, _build_source_index(codemap)
        )
        assert spec is None
        assert reason is not None and "unsupported fields" in reason

    def test_extra_fields_stripped_end_to_end(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        bad = _ai_spec()
        bad["code"] = "import os; os.system('x')"
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=[bad]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = next(
            f.content for f in result.files if f.file_path == "test_ai_calc.py"
        )
        # The M17-A layer drops unknown keys during schema validation, so
        # unvalidated model content can never reach the renderer.
        assert "os.system" not in content

    def test_ungrounded_target_rejected(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend(
            "c1-fake",
            _FakeSuggestBackend(result=[_ai_spec(target_qualified_name="ghost.missing")]),
        )
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert [f.file_path for f in result.files] == ["test_calc.py"]
        assert any("not in the codemap" in w for w in warnings)

    @pytest.mark.parametrize("name", [
        "test_x():\nimport os",
        "not a name!",
        "test-ok",
        "",
        "test_x; import os",
    ])
    def test_unsafe_names_rejected(self, name, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend(
            "c1-fake", _FakeSuggestBackend(result=[_ai_spec(name=name)])
        )
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert [f.file_path for f in result.files] == ["test_calc.py"]
        assert any("unsafe test name" in w for w in warnings)

    def test_malicious_edge_description_neutralized(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        spec = _ai_spec()
        spec["edge_cases"] = [{
            "parameter": "x",
            "case_type": "boundary",
            "description": 'evil"""\nimport os\n"""',
        }]
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=[spec]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = next(f.content for f in result.files if f.file_path == "test_ai_calc.py")
        ast.parse(content)  # must be valid Python
        assert not any(
            line.strip().startswith("import os") for line in content.splitlines()
        )

    def test_oversized_response_truncated(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        many = [_ai_spec(name=f"test_ai_n_{i}") for i in range(60)]
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=many))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        before_funcs = result.summary.total_test_functions
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert any("truncated to 50" in w for w in warnings)
        assert result.summary.total_test_functions - before_funcs == 50


# ── Failure fallback ────────────────────────────────────────────────────

class TestFallback:
    def test_unavailable_backend_keeps_baseline(self, tmp_path, monkeypatch):
        _enable(monkeypatch)  # no backend registered
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        before = result.model_dump_json()
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert result.model_dump_json() == before
        assert any("unavailable" in w for w in warnings)

    def test_timeout_keeps_baseline(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=[], delay=5))
        monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 1)
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        before = result.model_dump_json()
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert result.model_dump_json() == before
        assert any("unavailable" in w for w in warnings)

    def test_all_invalid_keeps_baseline(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=[{"bogus": 1}]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert [f.file_path for f in result.files] == ["test_calc.py"]
        # Schema-invalid output fails at the M17-A validation layer and
        # surfaces through the standard unavailable path.
        assert any("unavailable" in w for w in warnings)

    def test_no_baseline_no_ai(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=[_ai_spec()]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        result.files = []  # simulate empty deterministic generation
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert result.files == []
        assert any("no deterministic baseline" in w for w in warnings)

    def test_empty_plan_fails_closed_with_ai_enabled(self, tmp_path, monkeypatch):
        # The user's "generate failed" case: an empty (zero-spec) plan fails
        # closed identically with AI enabled — AI can neither mask the empty
        # baseline nor rescue it, and the stage reason stays specific.
        from datetime import datetime, timezone

        from app.models.test_plan import TestPlan, TestPlanSummary
        from app.services import pipeline as pl
        from app.services import project_ingestion as ingestion

        _enable(monkeypatch)  # AI on, no backend registered
        pid, _, codemap, profile = _mk_artifacts(tmp_path)
        ingestion.save_profile(tmp_path, profile.model_dump_json())
        ingestion.save_codemap(tmp_path, codemap.model_dump_json())
        ingestion.save_test_plan(
            tmp_path,
            TestPlan(
                project_id=pid,
                created_at=datetime.now(timezone.utc),
                summary=TestPlanSummary(
                    total_specs=0, critical_count=0, high_count=0,
                    medium_count=0, low_count=0),
            ).model_dump_json(),
        )
        status, _, reason, _ = pl._exec_generate(tmp_path, pid)
        assert status == pl.STAGE_FAILED
        assert "no executable test files" in reason.lower()


# ── Sandbox integration ─────────────────────────────────────────────────

class TestSandboxIntegration:
    def test_ai_files_land_where_the_sandbox_executes(self, tmp_path, monkeypatch):
        from app.services import project_ingestion as ingestion
        from app.services.test_generator import write_generated_files

        _enable(monkeypatch)
        llm.register_backend("c1-fake", _FakeSuggestBackend(result=[_ai_spec()]))
        pid, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        write_generated_files(result, tmp_path)

        gen_dir = tmp_path / pid / "generated_tests"
        ai_path = gen_dir / "test_ai_calc.py"
        assert ai_path.is_file()
        # Collectable by pytest's default python_files patterns.
        assert ai_path.name.startswith("test_")
        content = ai_path.read_text(encoding="utf-8")
        ast.parse(content)
        # Deterministic scaffold shape: placeholder body, no model prose.
        assert "NotImplementedError" in content
        assert "import os" not in content


# ── Security invariants for the new module ──────────────────────────────

class TestAiTestgenSecurity:
    @pytest.mark.parametrize("token", [
        "exec(", "eval(", "subprocess", "os.system",
        "socket", "urllib", "requests", "openai", "api_key",
    ])
    def test_no_dangerous_tokens_in_module(self, token):
        src = Path("app/services/ai_testgen.py").read_text(encoding="utf-8")
        assert token not in src, f"ai_testgen.py must not contain {token!r}"

    def test_no_network_token_in_module(self):
        # "http" checked separately: it also matches inside harmless words,
        # so any hit must be individually justified (none are allowed).
        src = Path("app/services/ai_testgen.py").read_text(encoding="utf-8")
        assert "http" not in src
