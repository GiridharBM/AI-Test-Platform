"""M17-D reproducible evaluation harness (live only: needs Docker + Ollama).

Runs a fixed fixture set through the REAL stages (profile -> discover ->
plan -> generate -> execute -> diagnose -> improve -> retest -> repair,
explicit approval on the temp workspace only) in two modes:

  det : all AI stage flags off (deterministic baseline)
  ai  : master + all three stage flags on (in-process; code defaults untouched)

Usage (from backend/):
  set ATP_LLM_ENABLED=true / ATP_LLM_PROVIDER=ollama (ai mode needs serving Ollama)
  python scripts/m17_eval.py --mode both --only calc_op_bug,parity_bug --out out.json

Every workspace lives under a temp dir; nothing in the repo is modified.
Approval runs only against temp workspaces. No weights are downloaded.
"""

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

from app.core import config

# In-process mode selection: code defaults (all False) are never modified.
config.LLM_TIMEOUT_SECONDS = 180


def _set_mode(mode: str) -> None:
    ai = mode == "ai"
    config.LLM_ENABLED = ai
    config.DIAGNOSIS_AI_ENABLED = ai
    config.GENERATE_AI_ENABLED = ai
    config.REPAIR_AI_ENABLED = ai


FIXTURES = {
    "calc_correct": {
        "files": {
            "calc.py": "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n",
            "tests/test_calc.py": (
                "from calc import add, sub\n\n"
                "def test_add():\n    assert add(1, 2) == 3\n\n"
                "def test_sub():\n    assert sub(5, 3) == 2\n"
            ),
        },
        "defect": None,
        "expect_repair": False,
    },
    "calc_op_bug": {
        "files": {
            "calc.py": "def add(a, b):\n    return a - b\n",
            "tests/test_calc.py": (
                "from calc import add\n\n"
                "def test_add_basic():\n    assert add(1, 2) == 3\n"
            ),
        },
        "defect": {"function": "add", "file": "calc.py"},
        "expect_fix": {"before": "return a - b", "after": "return a + b"},
        "expect_repair": True,
        "deterministic_can_fix": True,
    },
    "parity_bug": {
        "files": {
            "parity.py": "def is_even(n):\n    return n % 2 == 1\n",
            "tests/test_parity.py": (
                "from parity import is_even\n\n"
                "def test_even():\n    assert is_even(4) is True\n\n"
                "def test_odd():\n    assert is_even(3) is False\n"
            ),
        },
        "defect": {"function": "is_even", "file": "parity.py"},
        "expect_fix": {"before": "return n % 2 == 1", "after": "return n % 2 == 0"},
        "expect_repair": True,
        "deterministic_can_fix": False,
    },
    "boundary_bug": {
        "files": {
            "first.py": "def first(items):\n    return items[1]\n",
            "tests/test_first.py": (
                "from first import first\n\n"
                "def test_first_elem():\n    assert first([10, 20]) == 10\n"
            ),
        },
        "defect": {"function": "first", "file": "first.py"},
        "expect_fix": {"before": "return items[1]", "after": "return items[0]"},
        "expect_repair": True,
        "deterministic_can_fix": False,
    },
    "multi_func": {
        "files": {
            "calc.py": "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a * b\n",
            "tests/test_calc.py": (
                "from calc import add, sub\n\n"
                "def test_add():\n    assert add(1, 2) == 3\n\n"
                "def test_sub():\n    assert sub(5, 3) == 2\n"
            ),
        },
        "defect": {"function": "sub", "file": "calc.py"},
        "expect_fix": {"before": "return a * b", "after": "return a - b"},
        "expect_repair": True,
        "deterministic_can_fix": True,
    },
    "gte_bug": {
        "files": {
            "comp.py": "def is_nonneg(n):\n    return n > 0\n",
            "tests/test_comp.py": (
                "from comp import is_nonneg\n\n"
                "def test_zero():\n    assert is_nonneg(0) is True\n\n"
                "def test_pos():\n    assert is_nonneg(5) is True\n\n"
                "def test_neg():\n    assert is_nonneg(-3) is False\n"
            ),
        },
        "defect": {"function": "is_nonneg", "file": "comp.py"},
        "expect_fix": {"before": "return n > 0", "after": "return n >= 0"},
        "expect_repair": True,
        "deterministic_can_fix": False,
    },
    "helper_interact": {
        "files": {
            "helper.py": (
                "def mul(a, b):\n    return a * b\n\n"
                "def square(n):\n    return mul(n, n + 1)\n"
            ),
            "tests/test_helper.py": (
                "from helper import mul, square\n\n"
                "def test_mul():\n    assert mul(2, 3) == 6\n\n"
                "def test_square():\n    assert square(3) == 9\n"
            ),
        },
        "defect": {"function": "square", "file": "helper.py"},
        "expect_fix": {"before": "return mul(n, n + 1)", "after": "return n * n"},
        "expect_repair": True,
        "deterministic_can_fix": False,
    },
    "multi_branch": {
        "files": {
            "branch.py": (
                "def classify(n):\n"
                "    if n > 0:\n"
                "        return \"pos\"\n"
                "    return \"neg\"\n"
            ),
            "tests/test_branch.py": (
                "from branch import classify\n\n"
                "def test_pos():\n    assert classify(5) == \"pos\"\n\n"
                "def test_neg():\n    assert classify(-2) == \"neg\"\n\n"
                "def test_zero():\n    assert classify(0) == \"zero\"\n"
            ),
        },
        "defect": {"function": "classify", "file": "branch.py"},
        "expect_fix": None,
        "expect_repair": False,
        "deterministic_can_fix": False,
        "must_reject": True,
    },
    "nonpython": {
        "files": {"README.md": "# Demo project\nNo Python here.\n"},
        "defect": None,
        "expect_repair": False,
        "abstain": True,
    },
    "empty_mod": {
        "files": {"consts.py": "VALUE = 41\n"},
        "defect": None,
        "expect_repair": False,
        "abstain": True,
    },
    "class_only": {
        "files": {
            "calc.py": "class Calc:\n    def double(self, x):\n        return x * 2\n",
            "tests/test_calc.py": (
                "from calc import Calc\n\n"
                "def test_double():\n    assert Calc().double(4) == 8\n"
            ),
        },
        "defect": None,
        "expect_repair": False,
    },
    "wrong_expect": {
        "files": {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "tests/test_calc.py": (
                "from calc import add\n\n"
                "def test_wrong():\n    assert add(1, 2) == 4\n\n"
                "def test_right():\n    assert add(5, 5) == 10\n"
            ),
        },
        "defects": [
            {"function": None, "file": None, "note": "code correct; test_wrong expectation is wrong"},
        ],
        "defect": None,
        "expect_fix": None,
        "expect_repair": False,
        "deterministic_can_fix": False,
        "must_reject": True,
    },
    "two_bugs": {
        "files": {
            "calc.py": "def add(a, b):\n    return a - b\n\ndef sub(a, b):\n    return a + b\n",
            "tests/test_calc.py": (
                "from calc import add, sub\n\n"
                "def test_add():\n    assert add(1, 2) == 3\n\n"
                "def test_sub():\n    assert sub(5, 3) == 2\n"
            ),
        },
        "defects": [
            {"function": "add", "file": "calc.py",
             "expect_fix": {"before": "return a - b", "after": "return a + b"}},
            {"function": "sub", "file": "calc.py",
             "expect_fix": {"before": "return a + b", "after": "return a - b"}},
        ],
        "defect": {"function": "add", "file": "calc.py"},
        "expect_fix": {"before": "return a - b", "after": "return a + b"},
        "expect_repair": True,
        "deterministic_can_fix": True,
        "repair_twice": True,
    },
    "regression_trap": {
        "files": {
            "inc.py": "def inc(n):\n    return n + 2\n\nINC0 = inc(0)\n",
            "tests/test_inc.py": (
                "from inc import inc, INC0\n\n"
                "def test_inc_five():\n    assert inc(5) == 6\n\n"
                "def test_const():\n    assert INC0 == 2\n"
            ),
        },
        "defect": {"function": "inc", "file": "inc.py"},
        "expect_fix": None,
        "expect_repair": False,
        "deterministic_can_fix": False,
        "must_reject": True,
    },
}


def _stage(label, func, *args, **kwargs):
    start = time.time()
    try:
        result = func(*args, **kwargs)
        return result, round(time.time() - start, 1), None
    except Exception as exc:  # record, never crash the harness
        return None, round(time.time() - start, 1), f"{type(exc).__name__}: {exc}"


def run_fixture(name, fixture, ws):
    from app.agents.diagnose import diagnose_project
    from app.execution.runner import execute_tests
    from app.services import pipeline as pl
    from app.services import project_discovery as discovery
    from app.services import project_ingestion as ingestion
    from app.services import project_profiler as profiler
    from app.services.call_graph import build_call_graph
    from app.services.improvement import improve_project
    from app.services.repair import approve_repair, repair_project
    from app.services.retest import retest_project
    from app.services.test_planner import generate_test_plan

    rec = {"fixture": name, "stages": {}}

    def note(stage, result, seconds, error):
        rec["stages"][stage] = {"seconds": seconds, "error": error}
        return result

    pid = ingestion.save_upload(
        [(rel, text.encode()) for rel, text in fixture["files"].items()], ws
    ).project_id
    src_root = Path(ingestion.source_dir(ws, pid))
    baseline_hashes = {
        rel: hashlib.sha256((src_root / rel).read_bytes()).hexdigest()
        for rel in fixture["files"] if rel.endswith(".py")
        and not rel.startswith("tests/") and (src_root / rel).is_file()
    }

    profile, s, e = _stage("profile", profiler.profile_project, pid, ws)
    note("profile", profile, s, e)
    if e:
        return rec
    ingestion.save_profile(ws, profile.model_dump_json())
    codemap, s, e = _stage("discover", discovery.discover_project, pid, ws)
    note("discover", codemap, s, e)
    if e:
        return rec
    ingestion.save_codemap(ws, codemap.model_dump_json())
    sources = []
    for rel in fixture["files"]:
        if rel.endswith(".py") and not rel.startswith("tests/"):
            sources.append((rel, (Path(ingestion.source_dir(ws, pid)) / rel).read_text()))
    plan, s, e = _stage(
        "plan", generate_test_plan, codemap, profile,
        build_call_graph(sources))
    note("plan", plan, s, e)
    if e:
        return rec
    ingestion.save_test_plan(ws, plan.model_dump_json())
    rec["plan_specs"] = len(plan.specs)

    gen, s, e = _stage("generate", pl._exec_generate, ws, pid)
    note("generate", gen, s, e)
    if e or gen[0] != "success":
        rec["generate_status"] = gen[0] if gen else "error"
        return rec
    rec["generate_status"] = "success"
    raw_gen = json.loads(ingestion.read_test_generation(ws, pid))
    ai_files = [f for f in raw_gen["files"] if f["file_path"].startswith("test_ai_")]
    rec["ai_files"] = len(ai_files)
    rec["ai_completed"] = sum(
        1 for f in ai_files if "NotImplementedError" not in f["content"])
    rec["gen_warnings"] = gen[3]

    gen_dir = Path(ingestion.project_dir(ws, pid)) / "generated_tests"
    exec_result, s, e = _stage(
        "execute", execute_tests, gen_dir, pid,
        source_root=ingestion.source_root(ws, pid))
    note("execute", exec_result, s, e)
    if e:
        return rec
    summary = exec_result.summary.model_dump()
    rec["exec_overall"] = exec_result.overall_status
    rec["exec_summary"] = summary
    ai_detail = []
    for f in exec_result.file_results:
        if not f.file_path.startswith("test_ai_"):
            continue
        funcs = [{"name": t.test_function, "status": t.status}
                 for t in (f.test_functions or [])]
        ai_detail.append({"file": f.file_path, "status": f.status,
                          "functions": funcs})
    rec["ai_executed"] = sum(len(d["functions"]) for d in ai_detail)
    rec["ai_passed"] = sum(
        1 for d in ai_detail for fn in d["functions"] if fn["status"] == "passed")
    rec["ai_failed"] = sum(
        1 for d in ai_detail for fn in d["functions"] if fn["status"] != "passed")
    rec["ai_detail"] = ai_detail
    ingestion.save_execution(ws, exec_result.model_dump_json())

    diagnosis, s, e = _stage("diagnose", diagnose_project, pid, ws)
    note("diagnose", diagnosis, s, e)
    if e:
        return rec
    ingestion.save_diagnosis(ws, diagnosis.model_dump_json())
    rec["diag_status"] = diagnosis.overall_status
    rec["diag_findings"] = diagnosis.summary.total_findings
    rec["diag_bugs"] = [b.model_dump() for b in diagnosis.potential_bugs]
    rec["diag_warnings"] = diagnosis.warnings
    defect = fixture.get("defect") or {}
    fn = defect.get("function", "")
    rec["diag_det_hit"] = any(
        loc.qualified_name == fn or loc.qualified_name.endswith("." + fn)
        for f in diagnosis.findings
        for loc in f.linked_locations
    ) if defect else None
    rec["diag_ai_grounded"] = any(
        b.get("source_file") == defect.get("file")
        for b in rec["diag_bugs"]
    ) if defect else None
    if diagnosis.overall_status == "no_failures":
        rec["repair"] = "not_needed"
        return rec

    improvement, s, e = _stage("improve", improve_project, pid, ws)
    note("improve", improvement, s, e)
    if e:
        return rec
    ingestion.save_improvement(ws, improvement.model_dump_json())
    retest, s, e = _stage("retest", retest_project, pid, ws)
    note("retest", retest, s, e)
    if e:
        return rec
    ingestion.save_retest(ws, retest.model_dump_json())
    rec["retest_status"] = retest.status
    rec["retest_comparisons"] = [
        {"test": c.test_function, "verdict": c.verdict} for c in retest.comparisons
    ]

    repair, s, e = _stage("repair", repair_project, pid, ws)
    note("repair", repair, s, e)
    if e:
        return rec
    rec["repair_status"] = repair.status
    rec["repair_warnings"] = repair.warnings
    rec["attempts"] = [
        {"n": a.attempt_number, "op": a.operation,
         "validation": a.validation_status} for a in repair.attempts
    ]
    sel = repair.selected_candidate
    rec["selected"] = None if sel is None else {
        "operation": sel.operation, "file": sel.file_path,
        "before": sel.before, "after": sel.after,
        "confidence": sel.confidence, "target": sel.target_function,
    }
    rec["repair_origin"] = (
        "ai" if sel is not None and sel.operation == "ai_single_line_replace"
        else ("det" if sel is not None else "none")
    )
    expect_fix = fixture.get("expect_fix")
    rec["fix_matches_expected"] = (
        sel is not None and expect_fix is not None
        and sel.before.strip() == expect_fix["before"].strip()
        and sel.after.strip() == expect_fix["after"].strip()
    ) if expect_fix else None
    current_hashes = {
        rel: hashlib.sha256((src_root / rel).read_bytes()).hexdigest()
        for rel in baseline_hashes if (src_root / rel).is_file()
    }
    rec["source_untouched_until_approval"] = (
        current_hashes == baseline_hashes)
    src_file = Path(ingestion.source_root(ws, pid)) / fixture["defect"]["file"] \
        if fixture.get("defect") else None
    if repair.status == "validated_pending_approval":
        approval, s, e = _stage("approve", approve_repair, pid, ws)
        note("approve", approval, s, e)
        if not e:
            rec["approved_status"] = approval.status
            rec["final_validation"] = approval.final_validation.status
            if src_file is not None:
                rec["source_after"] = src_file.read_text()
    # Round 2 (multi-defect fixtures only): repair again on the patched
    # source when round 1 applied cleanly. Retest/diagnosis artifacts are
    # intentionally NOT refreshed, mirroring operator behavior of
    # re-running repair; staleness effects are recorded, not hidden.
    if (fixture.get("repair_twice")
            and rec.get("final_validation") == "passed"):
        repair2, s2, e2 = _stage("repair2", repair_project, pid, ws)
        note("repair2", repair2, s2, e2)
        if not e2:
            rec["repair2_status"] = repair2.status
            rec["repair2_warnings"] = repair2.warnings
            rec["attempts2"] = [
                {"n": a.attempt_number, "op": a.operation,
                 "validation": a.validation_status}
                for a in repair2.attempts
            ]
            sel2 = repair2.selected_candidate
            rec["selected2"] = None if sel2 is None else {
                "operation": sel2.operation, "file": sel2.file_path,
                "before": sel2.before, "after": sel2.after,
                "confidence": sel2.confidence, "target": sel2.target_function,
            }
            if repair2.status == "validated_pending_approval":
                approval2, s3, e3 = _stage("approve2", approve_repair, pid, ws)
                note("approve2", approval2, s3, e3)
                if not e3:
                    rec["approved2_status"] = approval2.status
                    rec["final2_validation"] = approval2.final_validation.status
    selections = [s for s in (rec.get("selected"), rec.get("selected2"))
                  if s is not None]
    defects = [d for d in (fixture.get("defects") or (
        [fixture["defect"]] if fixture.get("defect") else [])) if d.get("function")]
    rec["defect_results"] = []
    for d in defects:
        hits = [s for s in selections if s["target"] == d["function"]]
        exp = d.get("expect_fix")
        rec["defect_results"].append({
            "function": d["function"],
            "resolved": bool(hits),
            "by": sorted({s["operation"] for s in hits}),
            "fix_match": (any(
                s["before"].strip() == exp["before"].strip()
                and s["after"].strip() == exp["after"].strip()
                for s in hits) if exp else None),
        })
    return rec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="both", choices=["det", "ai", "both"])
    parser.add_argument("--only", default="",
                        help="comma-separated fixture names (default: all)")
    parser.add_argument("--out", default="", help="write JSON results here")
    args = parser.parse_args()

    from app.inference.registration import maybe_register_configured_provider

    names = [n for n in FIXTURES if not args.only or n in args.only.split(",")]
    modes = ["det", "ai"] if args.mode == "both" else [args.mode]
    report = {"modes": {}}
    for mode in modes:
        _set_mode(mode)
        if mode == "ai":
            report["registered"] = maybe_register_configured_provider()
        mode_rec = {}
        for name in names:
            ws = Path(tempfile.mkdtemp(prefix=f"m17eval-{mode}-{name}-"))
            try:
                mode_rec[name] = run_fixture(name, FIXTURES[name], ws)
            except Exception as exc:  # harness never crashes on a fixture
                mode_rec[name] = {"fixture": name, "harness_error": str(exc)}
        report["modes"][mode] = mode_rec
    text = json.dumps(report, indent=2, default=str)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
