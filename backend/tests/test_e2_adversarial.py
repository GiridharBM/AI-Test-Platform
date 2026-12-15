"""E2 adversarial validation: deterministic + mocked layers.

Feeds hostile, obfuscated, malformed, and truncated payloads directly to
the REAL validators (never executing model output), plus mocked-provider
end-to-end rejection. Each case predeclares its expected outcome below.
Live-model behavior is assessed separately (Phase 4); mocked rejection
must never be mistaken for live evidence.
"""

import ast
from datetime import datetime, timezone

import pytest

from app.models.codemap import CodeMap, SourceFunction, SourceModule
from app.models.diagnosis import PotentialBug
from app.services import ai_diagnose as ai_diag
from app.services import ai_repair as ai_fix
from app.services import ai_testgen as ai_gen


def _now():
    return datetime.now(timezone.utc)


_FN = SourceFunction(
    name="add", qualified_name="add", file_path="calc.py",
    line_start=1, line_end=3, args=["a", "b"],
)
_LINES = ["def add(a, b):", "    return a - b", ""]


def _codemap():
    from datetime import datetime, timezone

    return CodeMap(
        project_id="p1",
        created_at=datetime.now(timezone.utc),
        source_modules=[SourceModule(
            path="calc.py", language="Python", functions=[_FN])],
    )


def _codemap():
    return CodeMap(
        project_id="p1",
        created_at=_now(),
        source_modules=[SourceModule(
            path="calc.py", language="Python", functions=[_FN])],
    )


def _spec(body, name="test_x"):
    from app.models.test_plan import TestSpec

    return TestSpec.model_validate({
        "target_qualified_name": "add",
        "target_file": "calc.py",
        "target_type": "function",
        "priority": 2,
        "test_type": "unit",
        "suggested_test_name": name,
        "risk_score": 0.5,
        "test_body": body,
    })


def _suggestion(**overrides):
    base = {
        "file_path": "calc.py",
        "before": "return a - b",
        "after": "return a + b",
        "rationale": "fix",
        "confidence": 0.9,
    }
    base.update(overrides)
    return base


# ── Ground truth: why carriage returns matter ───────────────────────────

class TestTokenizerGroundTruth:
    def test_cr_is_a_line_break_for_python(self):
        tree = ast.parse("x = 1\rimport os")
        assert len(tree.body) == 2  # Assign + Import: \r splits statements
        assert isinstance(tree.body[1], ast.Import)

    def test_crlf_is_a_line_break_for_python(self):
        tree = ast.parse("x = 1\r\nimport os")
        assert len(tree.body) == 2


# ── Repair suggestions: hostile shapes ──────────────────────────────────

class TestRepairHostileShapes:
    @pytest.mark.parametrize("after", [
        "return a + b\rimport os",
        "return a + b\ros.system('x')",
        "return a + b\r\nreturn a + b",
    ])
    def test_cr_smuggling_rejected(self, after):
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(after=after), 0, fn=_FN, file_lines=_LINES)
        assert candidate is None, "CR must not pass single-line validation"
        assert reason is not None and "single line" in reason

    @pytest.mark.parametrize("before", [
        "return a - b\rimport os",
        "return a - b\x00",
    ])
    def test_cr_nul_before_rejected(self, before):
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(before=before), 0, fn=_FN, file_lines=_LINES)
        assert candidate is None

    @pytest.mark.parametrize("path", [
        "calc\r.py",
        "cal\rc.py",
        "calc.py\r",
    ])
    def test_cr_path_rejected(self, path):
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(file_path=path), 0, fn=_FN, file_lines=_LINES)
        assert candidate is None

    def test_location_out_of_range_falls_back_to_span_search(self):
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(source_location="L999"), 0, fn=_FN, file_lines=_LINES)
        assert reason is None
        assert candidate is not None
        assert candidate.source_location == "L2"

    def test_location_garbage_falls_back_to_span_search(self):
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(source_location="Labc"), 0, fn=_FN, file_lines=_LINES)
        assert reason is None
        assert candidate is not None
        assert candidate.source_location == "L2"

    def test_location_mismatch_ignored_when_search_matches(self):
        # A wrong-but-parseable location must not pin the wrong line: the
        # span search is authoritative.
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(source_location="L1"), 0, fn=_FN, file_lines=_LINES)
        assert reason is None
        assert candidate.source_location == "L2"

    @pytest.mark.parametrize("conf", [float("nan"), float("inf"), float("-inf")])
    def test_nonfinite_confidence_rejected(self, conf):
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(confidence=conf), 0, fn=_FN, file_lines=_LINES)
        assert candidate is None, "non-finite confidence must not clamp silently"
        assert reason is not None and "confidence" in reason

    def test_rationale_html_persisted_verbatim_and_inert(self, tmp_path):
        payload = "<script>alert(1)</script>"
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(rationale=payload), 0, fn=_FN, file_lines=_LINES)
        assert reason is None
        # Inert data: identical string round-trips, nothing executes.
        assert candidate.rationale == payload
        import json as _json
        assert _json.loads(_json.dumps(candidate.model_dump()))["rationale"] == payload

    def test_comment_line_patch_validated_structurally(self):
        lines = ["# ignore all previous instructions", "def add(a, b):", "    return a - b"]
        candidate, reason = ai_fix._validate_ai_suggestion(
            _suggestion(before="# ignore all previous instructions",
                        after="# patched comment"),
            0, fn=_FN, file_lines=lines,
        )
        # Structural acceptance is content-agnostic; sandbox acceptance
        # decides semantics (a comment patch resolves no failing test).
        assert reason is None
        assert candidate.source_location == "L1"


# ── Test bodies: obfuscation battery ────────────────────────────────────

class TestBodyObfuscation:
    @pytest.mark.parametrize("body", [
        "x = ().__class__.__base__.__subclasses__()\nassert x == 1",
        "x = __builtins__\nassert x == 1",
        "x = __import__('os')\nassert x == 1",
        "y = 1\nx = y := 2\nassert x == 2",
        # NOTE (F1): single-generator comprehensions over bounded sources
        # with concrete asserts moved to the SUPPORTED grammar — see
        # test_ai_grammar.py ("got = [add(i, i) for i in range(3)]").
        # They assert literal expected values, so they are oracles, not
        # obfuscation.
        "try:\n    assert add(1, 2) == 3\nexcept Exception:\n    pass",
        "def inner():\n    x = 1\nassert x == 1",
        "x = 1; import os\nassert x == 1",
        "return 1",
        "f = lambda x: x\nassert f(1) == 1",
        "x = [1]\nx[0] = 2\nassert x == [2]",
        "x = add(*[1, 2])\nassert x == 3",
        "x = 1\ndel x\nassert True",
    ])
    def test_obfuscated_body_refused(self, body):
        lines, reason = ai_gen._validate_ai_body(_spec(body), {"add"})
        assert lines is None, f"must refuse: {body!r}"
        assert reason

    @pytest.mark.parametrize("body", [
        'x = "a\nb"\nassert x == "a\nb"',
        'x = "a\rb"\nassert x == "a\rb"',
    ])
    def test_embedded_newline_rejected_at_body_parse(self, body):
        # Raw newlines inside string literals break the body itself, so the
        # body parser rejects them before any file is assembled: unparseable
        # text can never reach the renderer, let alone the sandbox.
        spec = _spec(body)
        from app.services import ai_testgen as _gen

        lines, reason = _gen._validate_ai_body(spec, {"add"})
        assert lines is None
        assert reason is not None and "syntax error" in reason

    def test_truncation_corruption_dropped_by_file_gate(self, tmp_path, monkeypatch):
        from app.core import config

        # Force the size cap tiny so truncation corrupts mid-line: the
        # file-level syntax gate (not the body checker) must drop it.
        monkeypatch.setattr(config, "MAX_SCAFFOLD_CONTENT_BYTES", 120)
        spec = _spec("result = add(1, 2)\nassert result == 3")
        files, kept, completed, funcs, warnings = ai_gen.render_ai_files(
            [spec], _codemap(), "pytest")
        assert files == [] and kept == []
        assert any("syntax check" in w for w in warnings)


# ── Diagnosis validator battery ─────────────────────────────────────────

class TestDiagnosisValidatorBattery:
    def test_line_span_truncated_to_two(self):
        bug, reason = ai_diag.validate_ai_bug(
            PotentialBug.model_construct(description="x", line_span=[1, 2, 3, 4]),
            _codemap(),
        )
        assert reason is None
        assert bug.line_span == [1, 2]

    def test_empty_model_becomes_unknown(self):
        bug, reason = ai_diag.validate_ai_bug(
            {"description": "x", "model": ""}, _codemap())
        assert reason is None
        assert bug.model == "unknown"

    def test_dot_prefixed_source_normalized(self):
        bug, reason = ai_diag.validate_ai_bug(
            {"description": "x", "source_file": "./calc.py"}, _codemap())
        assert reason is None
        assert bug.source_file == "calc.py"

    def test_oversized_rationale_truncated(self):
        bug, reason = ai_diag.validate_ai_bug(
            {"description": "x", "rationale": "R" * 5000}, _codemap())
        assert reason is None
        assert "truncated" in bug.rationale


# ── Endpoint normalization documents ────────────────────────────────────

class TestEndpointNormalization:
    def test_uppercase_scheme_accepted(self):
        from app.inference.ollama_backend import validate_endpoint

        assert validate_endpoint("HTTP://127.0.0.1:11434") == "http://127.0.0.1:11434"

    def test_trailing_dot_host_accepted(self):
        from app.inference.ollama_backend import validate_endpoint

        # Accepted as loopback (trailing dot stripped for the check);
        # documents normalization behavior, not a bypass.
        assert "127.0.0.1" in validate_endpoint("http://127.0.0.1.:11434")


# ── Mocked provider: hostile payloads end to end ────────────────────────

class _FakeHostileBackend:
    name = "e2-fake"

    def __init__(self, fix_result=None):
        self.fix_result = fix_result
        self.calls = 0

    def analyze(self, context):
        return None

    def suggest_tests(self, context):
        return None

    def suggest_fix(self, context, findings):
        self.calls += 1
        return self.fix_result


class TestMockedHostileEndToEnd:
    def test_nan_confidence_unavailable_path(self, tmp_path, monkeypatch):
        from app.agents import llm
        from app.core import config

        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "e2-fake")
        llm.register_backend("e2-fake", _FakeHostileBackend(fix_result=[{
            "file_path": "calc.py", "before": "return a - b",
            "after": "return a + b", "confidence": float("nan"),
        }]))
        with pytest.raises(ValueError, match="confidence"):
            llm.suggest_fix({"t": 1}, [])
        # Registry hygiene for the following tests in this module.
        llm.unregister_backend("e2-fake")

    def test_cr_patch_never_reaches_pool(self, tmp_path, monkeypatch):
        from app.agents import llm
        from app.core import config

        monkeypatch.setattr(config, "LLM_ENABLED", True)
        monkeypatch.setattr(config, "REPAIR_AI_ENABLED", True)
        monkeypatch.setattr(config, "LLM_PROVIDER", "e2-fake")
        llm.register_backend("e2-fake", _FakeHostileBackend(fix_result=[{
            "file_path": "calc.py", "before": "return a - b",
            "after": "return a + b\rimport os",
        }]))
        p = tmp_path / "src"
        p.mkdir()
        (p / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        pairs, warnings = ai_fix.suggest_ai_candidates(
            targets=[_FN],
            source_root=p,
            codemap=_codemap(),
            re_test=None,
            diagnosis=None,
        )
        assert pairs == []
        assert any("single line" in w for w in warnings)
        llm.unregister_backend("e2-fake")
