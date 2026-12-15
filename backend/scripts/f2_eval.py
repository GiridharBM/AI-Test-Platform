"""F2 live evaluation harness (live only: needs Docker + Ollama).

Runs every FROZEN_FIXTURES entry (shared with
backend/tests/test_f2_accuracy.py — one ground truth) through the real
generate path with in-process AI flags, then:

  * static scoring: each accepted body is AST-matched against the frozen
    ground-truth cases (no model code ever runs on the host);
  * differential Docker runs: the same rendered AI files execute against
    the CORRECT variant (oracle-correctness / false positives) and, where
    present, the FAULTY variant (defect detection / false negatives).

Usage (from backend/):
  python scripts/f2_eval.py --out f2_baseline.json [--only f0_quad,f1_boundaries]

Workspaces live under a temp dir; nothing in the repo is modified.
Code defaults (AI off) are untouched — flags are set in-process.
"""

import argparse
import ast
import json
import sys
import tempfile
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(BACKEND_DIR / "tests"))

from test_f2_accuracy import FROZEN_FIXTURES, RAISES  # noqa: E402
from test_f3_robustness import FROZEN_FIXTURES_F3  # noqa: E402
from test_f4_generalisation import FROZEN_FIXTURES_F4  # noqa: E402

from app.core import config  # noqa: E402
from app.services import project_discovery as discovery  # noqa: E402
from app.services import project_ingestion as ingestion  # noqa: E402
from app.services import project_profiler as profiler  # noqa: E402
from app.services.ai_testgen import (  # noqa: E402
    _partition_bodies,
    render_ai_files,
    suggest_ai_specs,
)
from app.services.call_graph import build_call_graph  # noqa: E402
from app.services.test_generator import (  # noqa: E402
    _build_source_index,
    generate_test_scaffolds,
)
from app.services.test_planner import generate_test_plan  # noqa: E402

_MISSING = object()

# Exact at-threshold values whose appearance as a target-call argument
# counts as boundary coverage (harness-side measurement, not ground truth).
THRESHOLDS = {
    "f1_boundaries": [0, 10],
    "f2_branches": [90, 80, 70, 60],
    "g0_thresholds": [0, 10],
    "g6_empty_singleton": [],
    "h0_steps": [-10, 10],
}


def _called_numbers(body):
    """All numeric literal args of direct target-shaped calls in a body."""
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            for arg in node.args:
                value = _fold_const(arg)
                if value is not _MISSING and isinstance(value, (int, float)) \
                        and not isinstance(value, bool):
                    out.append(value)
    return out


def _fold_const(node):
    """Tiny literal folder (no literal_eval): constants, -, lists/tuples."""
    if isinstance(node, ast.Constant):
        return node.value
    if (isinstance(node, ast.UnaryOp)
            and isinstance(node.op, (ast.UAdd, ast.USub))):
        inner = _fold_const(node.operand)
        if inner is _MISSING or isinstance(inner, bool) \
                or not isinstance(inner, (int, float)):
            return _MISSING
        return inner if isinstance(node.op, ast.UAdd) else -inner
    if isinstance(node, (ast.List, ast.Tuple)):
        items = [_fold_const(e) for e in node.elts]
        if any(v is _MISSING for v in items):
            return _MISSING
        return items if isinstance(node, ast.List) else tuple(items)
    return _MISSING


def _score_body(body, cases):
    """Match ground-truth cases against one accepted body, statically.

    Handles: r = f(consts); assert r == expect | assert f(consts) == expect
    | with pytest.raises(E): f(consts). Returns list of
    (case_repr, asserted_repr, verdict) with verdict in
    {oracle-correct, oracle-wrong, uncovered-call, unscored-shape}.
    """
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return [("<parse>", "<parse>", "unscored-shape")]
    assigns = {}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)):
            args = tuple(_fold_const(a) for a in node.value.args)
            if all(a is not _MISSING for a in args):
                assigns[node.targets[0].id] = (
                    node.value.func.id, args, node.lineno)
    asserts = []  # (kind, func, args, expected, lineno)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare) \
                and len(node.test.ops) == 1 \
                and isinstance(node.test.ops[0], ast.Eq):
            left, comp = node.test.left, node.test.comparators[0]
            exp = _fold_const(comp)
            if exp is _MISSING:
                continue
            if (isinstance(left, ast.Call) and isinstance(left.func, ast.Name)):
                cargs = tuple(_fold_const(a) for a in left.args)
                if all(a is not _MISSING for a in cargs):
                    asserts.append(("eq", left.func.id, cargs, exp, node.lineno))
            elif isinstance(left, ast.Name) and left.id in assigns:
                fname, cargs, _ = assigns[left.id]
                asserts.append(("eq", fname, cargs, exp, node.lineno))
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            ctx = item.context_expr
            if not (isinstance(ctx, ast.Call)
                    and isinstance(ctx.func, ast.Attribute)
                    and ctx.func.attr == "raises" and ctx.args):
                continue
            excs = set()
            for a in ctx.args:
                if isinstance(a, ast.Name):
                    excs.add(a.id)
                elif isinstance(a, ast.Tuple):
                    excs.update(e.id for e in a.elts
                                if isinstance(e, ast.Name))
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Name)):
                    cargs = tuple(_fold_const(a) for a in sub.args)
                    if all(a is not _MISSING for a in cargs):
                        asserts.append(
                            ("raises", sub.func.id, cargs, excs, sub.lineno))
    out = []
    for func_name, args, expected in cases:
        match = [a for a in asserts
                 if a[1] == func_name and list(a[2]) == list(args)]
        if not match:
            calls = [a for a in asserts if a[1] == func_name] + [
                (n.value.func.id,) for n in ast.walk(tree)
                if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                and isinstance(n.value.func, ast.Name)
                and n.value.func.id == func_name]
            out.append((f"{func_name}{args}", "<no assert>",
                        "uncovered-call" if not calls else "unscored-shape"))
            continue
        kind, _, _, asserted, _ = match[0]
        if kind == "raises":
            ok = (isinstance(expected, tuple) and expected[0] == RAISES
                  and expected[1] in asserted)
        else:
            ok = (not (isinstance(expected, tuple) and expected
                       and expected[0] == RAISES)) and asserted == expected
        out.append((f"{func_name}{args}",
                    f"raises{sorted(asserted)}" if kind == "raises"
                    else repr(asserted),
                    "oracle-correct" if ok else "oracle-wrong"))
    return out


def _run_fixture(fixture, ws, evidence: bool):
    from app.execution.runner import execute_tests

    files = [("calc.py", fixture["source_correct"].encode())]
    pid = ingestion.save_upload(files, ws).project_id
    profile = profiler.profile_project(pid, ws)
    codemap = discovery.discover_project(pid, ws)
    source = (Path(ingestion.source_dir(ws, pid)) / "calc.py").read_text()
    plan = generate_test_plan(
        codemap, profile, build_call_graph([("calc.py", source)]))
    result = generate_test_scaffolds(plan, codemap, profile)

    t0 = time.time()
    if evidence:
        specs, suggest_warnings = suggest_ai_specs(
            plan, codemap,
            source_root=Path(ingestion.source_dir(ws, pid)))
    else:
        specs, suggest_warnings = suggest_ai_specs(plan, codemap)
    llm_seconds = round(time.time() - t0, 1)
    record = {
        "key": fixture["key"],
        "llm_seconds": llm_seconds,
        "suggest_warnings": suggest_warnings,
        # Deterministic baseline (Phase 3): scaffold files/functions the
        # pipeline would have without AI. Scaffolds raise
        # NotImplementedError by design — the fallback, not a defect.
        "deterministic_files": len(result.files),
        "deterministic_functions": result.summary.total_test_functions,
        "specs_requested": len(specs),
        "bodies_offered": sum(1 for s in specs if s.test_body),
        "bodies_abstained": sum(1 for s in specs if not s.test_body),
    }
    framework = "pytest"
    ai_files, kept, completed, nfuncs, render_warnings = render_ai_files(
        specs, codemap, framework)
    record["render_warnings"] = render_warnings
    record["completed"] = completed
    record["scaffold_fallback"] = len(specs) - completed
    # Per-spec outcome accounting (abstention vs silent vs refused).
    part_completed, _, _ = _partition_bodies(
        kept, _build_source_index(codemap), True)
    completed_names = {s.suggested_test_name for s, _ in part_completed}
    record["abstained"] = sum(
        1 for s in kept if not s.test_body and s.abstain_reason)
    record["silent_scaffolds"] = sum(
        1 for s in kept if not s.test_body and not s.abstain_reason)
    record["unevidenced_completed"] = sum(
        1 for s, _ in part_completed if not s.has_source_evidence)
    observed = set()
    for spec in kept:
        if spec.test_body:
            observed.update(_called_numbers(spec.test_body))
    record["threshold_coverage"] = {
        str(t): (t in observed) for t in THRESHOLDS.get(fixture["key"], [])
    }
    bodies = []
    for spec in kept:
        if spec.test_body:
            bodies.append({
                "test": spec.suggested_test_name,
                "target": spec.target_qualified_name,
                "body": spec.test_body,
            })
    record["bodies"] = [
        {"test": b["test"], "target": b["target"],
         "scores": _score_body(b["body"], fixture["cases"])} for b in bodies
    ]
    verdicts = {}
    for score_list in [r["scores"] for r in record["bodies"]]:
        for _, _, verdict in score_list:
            verdicts[verdict] = verdicts.get(verdict, 0) + 1
    record["static_verdicts"] = verdicts

    gen_dir = ws / f"gen_{fixture['key']}"
    gen_dir.mkdir(exist_ok=True)
    for f in ai_files:
        (gen_dir / Path(f.file_path).name).write_text(
            f.content, encoding="utf-8")

    def _docker(source_text):
        pid2 = ingestion.save_upload(
            [("calc.py", source_text.encode())], ws).project_id
        res = execute_tests(
            gen_dir, pid2,
            source_root=Path(ingestion.source_dir(ws, pid2)))
        return {
            "status": res.overall_status,
            "summary": (res.summary.model_dump()
                        if res.summary is not None else None),
            "warnings": res.warnings,
        }

    record["docker_correct"] = _docker(fixture["source_correct"])
    if fixture["source_faulty"]:
        record["docker_faulty"] = _docker(fixture["source_faulty"])
    else:
        record["docker_faulty"] = None
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--only", default="")
    parser.add_argument("--evidence", action="store_true",
                        help="attach bounded source snippets to the "
                             "provider context (needs Phase-4 code)")
    parser.add_argument("--set", choices=("f2", "f3", "f4", "both", "all"),
                        default="all",
                        help="which frozen fixture set to run")
    args = parser.parse_args()

    config.LLM_ENABLED = True
    config.GENERATE_AI_ENABLED = True
    config.LLM_PROVIDER = "ollama"
    config.LLM_TIMEOUT_SECONDS = 180
    from app.inference.registration import maybe_register_configured_provider

    registered = maybe_register_configured_provider()
    if registered is None:
        print("BLOCKED: local provider unavailable")
        return 2

    only = {k.strip() for k in args.only.split(",") if k.strip()}
    pool = {"f2": FROZEN_FIXTURES, "f3": FROZEN_FIXTURES_F3,
            "f4": FROZEN_FIXTURES_F4,
            "both": FROZEN_FIXTURES + FROZEN_FIXTURES_F3,
            "all": FROZEN_FIXTURES + FROZEN_FIXTURES_F3 + FROZEN_FIXTURES_F4,
            }[args.set]
    fixtures = [f for f in pool if not only or f["key"] in only]
    ws = Path(tempfile.mkdtemp(prefix="f2-eval-"))
    print(f"workspace: {ws}")
    report = {"provider": "ollama/qwen2.5-coder:7b",
              "evidence": bool(args.evidence),
              "fixture_set": args.set, "fixtures": []}
    for fixture in fixtures:
        print(f"--- {fixture['key']} ---", flush=True)
        try:
            record = _run_fixture(fixture, ws, args.evidence)
        except Exception as exc:  # harness must not die mid-matrix
            record = {"key": fixture["key"], "harness_error": str(exc)}
        report["fixtures"].append(record)
        print(f"    completed={record.get('completed')} "
              f"static={record.get('static_verdicts')} "
              f"docker_correct={record.get('docker_correct', {}).get('summary')} "
              f"docker_faulty={record.get('docker_faulty') or {}}"
              f"{'' if not record.get('docker_faulty') else record['docker_faulty'].get('summary')}")
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
