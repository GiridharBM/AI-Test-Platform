"""Offline F2 effectiveness regression: fake provider -> validated specs ->
rendered AI tests -> real pytest on the host (no Docker, no Ollama).

Closes the F2 harness coverage gap: the differential effectiveness question
("rendered AI tests pass on correct source, fail on faulty source") was
otherwise only measured by backend/scripts/f2_eval.py, which needs a live
model and Docker. Ground truth is the frozen fixture set in
test_f2_accuracy.py — the same single truth the live harness imports.

Scope: no model-quality measurement here (that stays the live harness's
job). This locks that accepted bodies turn into discriminating tests,
deterministically, through the real validation/render path.
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_f2_accuracy import FROZEN_FIXTURES, RAISES

BACKEND_DIR = Path(__file__).resolve().parents[1]

# Hand-frozen fake-provider bodies (v1 grammar: assign + concrete assert).
# DIFFERENTIAL: fixture key -> (test that must FAIL on faulty source,
# control test that must still PASS on faulty source or None).
DIFFERENTIAL = {
    "f1_boundaries": ("first", "clamp"),
    "f2_branches": ("grade", None),
}
FAKE_BODIES = {
    "f1_boundaries": {
        "first": "result = first([10, 20])\nassert result == 10",
        "clamp": "result = clamp(-3, 0, 10)\nassert result == 0",
    },
    "f2_branches": {
        "grade": 'result = grade(90)\nassert result == "A"',
    },
}


class _FakeProvider:
    """Deterministic InferenceBackend double returning the frozen bodies."""

    name = "f2-offline-fake"

    def __init__(self, bodies):
        self.bodies = bodies
        self.contexts = []

    def analyze(self, context):
        return None

    def suggest_tests(self, context):
        self.contexts.append(context)
        specs = []
        for target in context["targets"]:
            short = target["qualified_name"].rsplit(".", 1)[-1]
            body = self.bodies.get(short)
            if body is None:
                continue
            specs.append({
                "target_qualified_name": target["qualified_name"],
                "target_file": target["file"],
                "target_type": target["type"],
                "priority": target["priority"],
                "test_type": "unit",
                "suggested_test_name": f"test_{short}",
                "risk_score": 0.5,
                "test_body": body,
            })
        return specs

    def suggest_fix(self, context, findings):
        return None


@pytest.fixture
def fake_provider(monkeypatch):
    from app.agents import llm
    from app.core import config as app_config

    monkeypatch.setattr(app_config, "LLM_ENABLED", True)
    monkeypatch.setattr(app_config, "GENERATE_AI_ENABLED", True)
    monkeypatch.setattr(app_config, "LLM_PROVIDER", "f2-offline")

    def _install(bodies):
        backend = _FakeProvider(bodies)
        monkeypatch.setitem(llm._BACKENDS, "f2-offline", backend)
        return backend

    return _install


def _fixture(key):
    return next(f for f in FROZEN_FIXTURES if f["key"] == key)


def _generate(ws, source):
    """Mirror f2_eval._run_fixture ingestion + generation, offline.

    Returns (codemap, specs, files, completed, warnings).
    """
    from app.services import ai_testgen as ai_gen
    from app.services import project_discovery as discovery
    from app.services import project_ingestion as ingestion
    from app.services import project_profiler as profiler
    from app.services.call_graph import build_call_graph
    from app.services.test_planner import generate_test_plan

    pid = ingestion.save_upload([("calc.py", source.encode())], ws).project_id
    profile = profiler.profile_project(pid, ws)
    codemap = discovery.discover_project(pid, ws)
    source_root = Path(ingestion.source_dir(ws, pid))
    text = (source_root / "calc.py").read_text(encoding="utf-8")
    plan = generate_test_plan(
        codemap, profile, build_call_graph([("calc.py", text)]))
    specs, warnings = ai_gen.suggest_ai_specs(
        plan, codemap, source_root=source_root)
    files, _, completed, _, render_warnings = ai_gen.render_ai_files(
        specs, codemap, "pytest", evidence_requested=True)
    return codemap, specs, files, completed, warnings + render_warnings


def _run_rendered(root, source, files):
    """Host pytest run of the rendered files against a source copy."""
    tdir = root / "tests"
    tdir.mkdir(parents=True)
    (root / "calc.py").write_text(source, encoding="utf-8")
    for f in files:
        (tdir / Path(f.file_path).name).write_text(f.content, encoding="utf-8")
    res = subprocess.run(
        [sys.executable, "-m", "pytest", str(tdir), "-v", "--no-header",
         "-p", "no:cacheprovider", "-p", "no:randomly"],
        capture_output=True, cwd=str(root), timeout=120,
        env={**os.environ, "PYTHONPATH": str(root),
             "NO_COLOR": "1", "FORCE_COLOR": "0"},
    )
    return res.returncode, (res.stdout + res.stderr).decode(errors="replace")


@pytest.mark.parametrize("key", sorted(DIFFERENTIAL), ids=str)
def test_rendered_tests_discriminate_correct_and_faulty(
        tmp_path, fake_provider, key):
    from app.services import ai_testgen as ai_gen

    fixture = _fixture(key)
    detect, control = DIFFERENTIAL[key]
    assert fixture["source_faulty"], "differential needs a faulty variant"
    fake_provider(FAKE_BODIES[key])

    codemap, specs, files, completed, warnings = _generate(
        tmp_path / "ws", fixture["source_correct"])
    assert specs, warnings
    assert completed == len(FAKE_BODIES[key]), warnings
    assert files, warnings

    # Determinism: re-rendering the same specs yields identical bytes.
    files2, *_ = ai_gen.render_ai_files(
        specs, codemap, "pytest", evidence_requested=True)
    assert [f.content for f in files] == [f.content for f in files2]

    # Correct source: the whole rendered suite passes (no false positives).
    rc_ok, out_ok = _run_rendered(
        tmp_path / "correct", fixture["source_correct"], files)
    assert rc_ok == 0, out_ok

    # Faulty source: the detection test fails, the control still passes.
    rc_bad, out_bad = _run_rendered(
        tmp_path / "faulty", fixture["source_faulty"], files)
    assert rc_bad != 0, out_bad
    assert f"test_{detect} FAILED" in out_bad, out_bad
    if control:
        assert f"test_{control} PASSED" in out_bad, out_bad


def test_refused_body_renders_scaffold(tmp_path, fake_provider):
    fixture = _fixture("f2_branches")
    fake_provider({
        "grade": ("try:\n    assert grade(90) == 'A'\n"
                  "except Exception:\n    pass")})

    _, specs, files, completed, warnings = _generate(
        tmp_path, fixture["source_correct"])
    assert specs, warnings
    assert completed == 0
    assert any("refused" in w for w in warnings), warnings
    content = "\n".join(f.content for f in files)
    assert (
        'raise NotImplementedError("Scaffold generated by AI Test Platform")'
        in content
    )


_F2_EVAL = None


def _f2_eval_module():
    """Import scripts/f2_eval.py by path (not a package) for scorer units."""
    global _F2_EVAL
    if _F2_EVAL is None:
        path = BACKEND_DIR / "scripts" / "f2_eval.py"
        spec = importlib.util.spec_from_file_location(
            "f2_eval_offline_probe", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _F2_EVAL = module
    return _F2_EVAL


def test_static_scorer_verdicts():
    """Lock the harness's own scoring logic (verdict taxonomy + folding)."""
    mod = _f2_eval_module()
    cases = [("add", (1, 2), 3)]
    assert mod._score_body(
        "result = add(1, 2)\nassert result == 3", cases)[0][2] \
        == "oracle-correct"
    assert mod._score_body(
        "result = add(1, 2)\nassert result == 4", cases)[0][2] \
        == "oracle-wrong"
    assert mod._score_body("x = 1", cases)[0][2] == "uncovered-call"
    assert mod._score_body(
        "add(5, 5)\nassert True", cases)[0][2] == "unscored-shape"

    raises = [("f", (0,), (RAISES, "ValueError"))]
    assert mod._score_body(
        "with pytest.raises(ValueError):\n    f(0)", raises)[0][2] \
        == "oracle-correct"
    assert mod._score_body(
        "with pytest.raises(TypeError):\n    f(0)", raises)[0][2] \
        == "oracle-wrong"

    assert mod._called_numbers(
        "result = clamp(-3, 0, 10)\nassert result == 0") == [-3, 0, 10]
