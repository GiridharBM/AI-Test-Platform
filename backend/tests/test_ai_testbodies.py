"""M17-C1 enhancement tests: complete AI test bodies.

Covers: valid bodies with concrete assertions, the concrete-expected-value
rule, syntax errors, unsafe imports and prohibited operations, oversized
bodies, unsupported targets and frameworks, truncation rejection, sandbox
integration of completed files, and preservation of deterministic behavior.
"""

import ast
from pathlib import Path

import pytest

from app.agents import llm
from app.core import config
from app.services import ai_testgen as ai_gen

_FIXTURE = (
    "def add(a, b):\n"
    "    return a + b\n"
    "\n"
    "def sub(a, b):\n"
    "    return a - b\n"
    "\n"
    "async def afetch(n):\n"
    "    return n\n"
    "\n"
    "class Calc:\n"
    "    def double(self, x):\n"
    "        return x * 2\n"
)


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
    monkeypatch.setattr(config, "LLM_PROVIDER", "c1b-fake")


class _FakeSuggestBackend:
    name = "c1b-fake"

    def __init__(self, result=None):
        self.result = result
        self.calls: list = []

    def analyze(self, context):
        return None

    def suggest_tests(self, context):
        self.calls.append(context)
        return self.result

    def suggest_fix(self, context, findings):
        return None


def _spec(name="test_add_ai_complete", body=None, **overrides):
    base = {
        "target_qualified_name": "add",
        "target_file": "calc.py",
        "target_type": "function",
        "priority": 2,
        "test_type": "unit",
        "suggested_test_name": name,
        "risk_score": 0.5,
    }
    if body is not None:
        base["test_body"] = body
    base.update(overrides)
    return base


_GOOD_BODY = "result = add(1, 2)\nassert result == 3"


def _mk_artifacts(ws):
    from app.services import project_discovery as discovery
    from app.services import project_ingestion as ingestion
    from app.services import project_profiler as profiler
    from app.services.call_graph import build_call_graph
    from app.services.test_planner import generate_test_plan

    pid = ingestion.save_upload([("calc.py", _FIXTURE.encode())], ws).project_id
    profile = profiler.profile_project(pid, ws)
    codemap = discovery.discover_project(pid, ws)
    src = (Path(ingestion.source_dir(ws, pid)) / "calc.py").read_text()
    plan = generate_test_plan(codemap, profile, build_call_graph([("calc.py", src)]))
    return pid, plan, codemap, profile


def _mk_result(plan, codemap, profile):
    from app.services.test_generator import generate_test_scaffolds

    return generate_test_scaffolds(plan, codemap, profile)


def _ai_content(result):
    return next(
        f.content for f in result.files if f.file_path == "test_ai_calc.py"
    )


# ── Valid complete bodies ───────────────────────────────────────────────

class TestCompleteBodies:
    def test_body_rendered_with_import_and_asserts(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=_GOOD_BODY)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)

        content = _ai_content(result)
        assert "from calc import add" in content
        assert "from calc.py import" not in content
        assert "assert result == 3" in content
        assert "NotImplementedError" not in content
        ast.parse(content)
        assert any("1 with complete bodies" in w for w in warnings)

    def test_docstring_annotated_augassign_kwargs_accepted(
        self, tmp_path, monkeypatch
    ):
        body = (
            '"""Check add."""\n'
            "total: int = 0\n"
            "total += add(a=1, b=2)\n"
            "label = f\"sum={total}\"\n"
            "assert total == 3\n"
            "assert label == \"sum=3\"\n"
        )
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = _ai_content(result)
        ast.parse(content)
        assert "NotImplementedError" not in content

    def test_mixed_completed_and_scaffold_in_one_file(
        self, tmp_path, monkeypatch
    ):
        _enable(monkeypatch)
        llm.register_backend("c1b-fake", _FakeSuggestBackend(result=[
            _spec(name="test_add_ai_complete", body=_GOOD_BODY),
            _spec(name="test_sub_ai_scaffold",
                  target_qualified_name="sub"),
        ]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = _ai_content(result)
        ast.parse(content)
        assert "from calc import add" in content
        assert "assert result == 3" in content
        # Scaffold remainder for the body-less spec lives in the same file.
        assert "def test_sub_ai_scaffold():" in content
        assert "NotImplementedError" in content

    def test_test_body_field_roundtrip(self):
        from app.models.test_plan import TestSpec

        spec = TestSpec.model_validate(_spec(body=_GOOD_BODY))
        assert spec.test_body == _GOOD_BODY
        plain = TestSpec.model_validate(
            {k: v for k, v in _spec().items() if k != "test_body"})
        assert plain.test_body is None


# ── Assertion quality ───────────────────────────────────────────────────

class TestAssertionQuality:
    @pytest.mark.parametrize("body", [
        "result = add(1, 2)\nassert result",
        "assert True",
    ])
    def test_assert_without_concrete_value_falls_back(
        self, body, tmp_path, monkeypatch
    ):
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = _ai_content(result)
        assert "NotImplementedError" in content
        assert any("concrete expected value" in w for w in warnings)

    @pytest.mark.parametrize("body", [
        "x = 1\nassert x == x",
        "assert add(1, 2) == add(1, 2)",
    ])
    def test_tautological_comparison_falls_back(
        self, body, tmp_path, monkeypatch
    ):
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("tautological comparison" in w for w in warnings)

    def test_truthy_call_assert_with_argument_constants_is_accepted(
        self, tmp_path, monkeypatch
    ):
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(
                body="assert add(1, 2)")]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = _ai_content(result)
        assert "assert add(1, 2)" in content
        assert "NotImplementedError" not in content
        assert not any("concrete expected value" in w for w in warnings)


# ── Malformed and hostile bodies ────────────────────────────────────────

class TestHostileBodies:
    @pytest.mark.parametrize("body,fragment", [
        ("result = add(1,\nassert result == 3", "syntax error"),
        ("import os\nassert True", "prohibited Import"),
        ("import os as o\nassert True", "prohibited Import"),
        ("x = open('f')\nassert x", "unknown name 'open'"),
        ("x = eval('1')\nassert x == 1", "unknown name 'eval'"),
        ("x = exec('y=1')\nassert True", "unknown name 'exec'"),
        ("x = __import__('os')\nassert True", "unknown name '__import__'"),
        ("x = os.system('ls')\nassert x == 0", "no attribute access"),
        ("x = missing(1)\nassert x == 1", "unknown name 'missing'"),
        ("try:\n    assert add(1, 2) == 3\nexcept Exception:\n    pass",
         "try blocks are not allowed"),
        ("def inner():\n    x = 1\nassert x == 1", "unknown name 'x'"),
        ("f = lambda x: x\nassert f(1) == 1", "lambdas are not allowed"),
        ("return 1", "return is allowed only inside helpers"),
        ("x = add(*[1, 2])\nassert x == 3", "starred arguments"),
        ("x = [1]\nx[0] = 2\nassert x == [2]", "simple name assignment"),
        ("x = 1\ndel x\nassert True", "del statements are not allowed"),
    ])
    def test_hostile_body_falls_back_to_scaffold(
        self, body, fragment, tmp_path, monkeypatch
    ):
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = _ai_content(result)
        assert "NotImplementedError" in content
        assert any(fragment in w for w in warnings), warnings

    def test_oversized_body_refused(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        big = "x = 1\nassert x == 1\n" * 500  # > 4000 chars
        assert len(big) > config.GENERATE_AI_MAX_BODY_CHARS
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=big)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("exceeds" in w for w in warnings)

    def test_excessive_line_count_refused(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        many = "".join(f"v{i} = {i}\n" for i in range(61)) + "assert v0 == 0"
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=many)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("60 lines" in w for w in warnings)

    def test_non_string_body_fails_batch_safely(self, tmp_path, monkeypatch):
        # A non-string body breaks TestSpec schema validation at the M17-A
        # layer, so the whole batch takes the standard unavailable path —
        # deterministic baseline intact, never partially applied.
        _enable(monkeypatch)
        spec = _spec()
        spec["test_body"] = ["not", "a", "string"]
        llm.register_backend("c1b-fake", _FakeSuggestBackend(result=[spec]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        before = result.model_dump_json()
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert result.model_dump_json() == before
        assert any("unavailable" in w for w in warnings)


# ── Scoping: targets and frameworks ─────────────────────────────────────

class TestBodyScoping:
    def test_method_target_body_ignored(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend("c1b-fake", _FakeSuggestBackend(result=[_spec(
            name="test_double_ai",
            target_qualified_name="Calc.double",
            target_file="calc.py",
            target_type="method",
            body="x = 1\nassert x == 1",
        )]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = _ai_content(result)
        assert "NotImplementedError" in content
        assert any("function targets only" in w for w in warnings)

    def test_async_target_body_ignored(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend("c1b-fake", _FakeSuggestBackend(result=[_spec(
            name="test_afetch_ai",
            target_qualified_name="afetch",
            body="x = 1\nassert x == 1",
        )]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("synchronous targets only" in w for w in warnings)

    def test_unittest_framework_renders_scaffolds(self, tmp_path, monkeypatch):
        _enable(monkeypatch)
        monkeypatch.setattr(
            ai_gen, "_detect_framework", lambda profile: "unittest")
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=_GOOD_BODY)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("need the pytest framework" in w for w in warnings)


# ── Sandbox integration for completed files ─────────────────────────────

class TestCompletedSandboxIntegration:
    def test_completed_file_lands_executable(self, tmp_path, monkeypatch):
        from app.services import project_ingestion as ingestion
        from app.services.test_generator import write_generated_files

        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=_GOOD_BODY)]))
        pid, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        write_generated_files(result, tmp_path)

        ai_path = tmp_path / pid / "generated_tests" / "test_ai_calc.py"
        assert ai_path.is_file()
        content = ai_path.read_text(encoding="utf-8")
        ast.parse(content)
        assert "from calc import add" in content
        assert "NotImplementedError" not in content
        # Deterministic baseline file is untouched.
        det = (tmp_path / pid / "generated_tests" / "test_calc.py").read_text()
        assert "NotImplementedError" in det


# ── Security invariants still hold ──────────────────────────────────────

class TestBodySecurity:
    @pytest.mark.parametrize("token", [
        "exec(", "eval(", "subprocess", "os.system",
        "socket", "urllib", "requests", "openai", "api_key", "http",
    ])
    def test_no_dangerous_tokens_in_module(self, token):
        src = Path("app/services/ai_testgen.py").read_text(encoding="utf-8")
        assert token not in src, f"ai_testgen.py must not contain {token!r}"
