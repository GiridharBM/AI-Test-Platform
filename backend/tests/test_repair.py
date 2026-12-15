"""Tests for the bounded source-code repair service (Milestone 11)."""

import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from app.models.codemap import CodeMap, SourceFunction, SourceModule, TestMapping
from app.models.diagnosis import (
    DiagnosisFinding,
    DiagnosisResult,
    DiagnosisSummary,
    SourceLocation,
)
from app.models.execution import (
    ExecutionSummary,
    STATUS_FAILED,
    STATUS_PASSED,
    TestExecutionResult,
    TestFileResult,
)
from app.models.retest import (
    ReTestComparison,
    ReTestResult,
    ReTestSelection,
    ReTestSummary,
    VERDICT_STILL_FAILING,
)
from app.models.test_plan import TestPlan, TestSpec, TestPlanSummary
from app.models.repair import (
    REPAIR_BLOCKED,
    REPAIR_FAILED,
    REPAIR_UNAVAILABLE,
    REPAIR_VALIDATED_PENDING_APPROVAL,
)
from app.services import repair as repair_service
from app.services.repair import (
    _apply_candidate_to_text,
    _candidate_id,
    _largest_compatible_batch,
    _parse_line_no,
    _pool_order_key,
    _resolve_source_file,
    _detect_operand_family,
    repair_from_artifacts,
    approve_repair,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _codemap(project_id: str = "proj") -> CodeMap:
    mod = SourceModule(
        path="calc.py",
        language="python",
        functions=[
            SourceFunction(
                name="add",
                qualified_name="calc.add",
                file_path="calc.py",
                line_start=1,
                line_end=3,
                args=["a", "b"],
            ),
            SourceFunction(
                name="sub",
                qualified_name="calc.sub",
                file_path="calc.py",
                line_start=5,
                line_end=7,
                args=["a", "b"],
            ),
        ],
    )
    return CodeMap(project_id=project_id, created_at=_now(), source_modules=[mod])


def _retest(still_failing: list[str], project_id: str = "proj") -> ReTestResult:
    comparisons = [
        ReTestComparison(
            test_file="test_calc.py",
            test_function=tf,
            baseline_status="failed",
            retest_status="failed",
            verdict=VERDICT_STILL_FAILING,
        )
        for tf in still_failing
    ]
    summary = ReTestSummary()
    summary.still_failing = len(still_failing)
    summary.executed = len(still_failing)
    return ReTestResult(
        project_id=project_id,
        status="still_failing",
        diagnosis_id="diag1",
        selected_tests=[ReTestSelection(test_file="test_calc.py", test_function=tf) for tf in still_failing],
        comparisons=comparisons,
        summary=summary,
        created_at=_now(),
    )


def _diagnosis() -> DiagnosisResult:
    return DiagnosisResult(
        project_id="proj",
        created_at=_now(),
        overall_status="failures_diagnosed",
        summary=DiagnosisSummary(total_findings=1),
        findings=[
            DiagnosisFinding(
                finding_id="f1",
                test_file="test_add_basic.py",
                test_function="test_add_basic",
                status="failed",
                failure_signature="assertion",
                linked_locations=[
                    SourceLocation(
                        source_file="calc.py",
                        line_start=1,
                        line_end=3,
                        qualified_name="calc.add",
                    ),
                ],
            ),
        ],
        warnings=[],
    )


def _plan() -> TestPlan:
    return TestPlan(
        project_id="proj",
        created_at=_now(),
        specs=[
            TestSpec(
                target_qualified_name="calc.add",
                target_file="calc.py",
                target_type="function",
                priority=1,
                test_type="unit",
                suggested_test_name="test_add_basic",
                risk_score=0.5,
            ),
        ],
        summary=TestPlanSummary(total_specs=1, critical_count=1, high_count=0, medium_count=0, low_count=0),
    )


def _project(tmp_path: Path, source_text: str) -> dict:
    src = tmp_path / "proj" / "source"
    gt = tmp_path / "proj" / "generated_tests"
    src.mkdir(parents=True)
    gt.mkdir(parents=True)
    (src / "calc.py").write_text(source_text, encoding="utf-8")
    (gt / "test_calc.py").write_text("def test_add_basic():\n    assert True\n", encoding="utf-8")
    return {"source": src, "gt": gt, "pid": "proj"}


def _exec_result(overall: str, failed: int, errors: int = 0) -> TestExecutionResult:
    return TestExecutionResult(
        project_id="proj",
        overall_status=overall,
        exit_code=0 if overall == "passed" else 1,
        summary=ExecutionSummary(
            total_files=1,
            passed=1 if overall == "passed" else 0,
            failed=failed,
            errors=errors,
        ),
        file_results=[TestFileResult(file_path="test_calc.py", status=overall)],
    )


def _suite_result(statuses: dict[str, str], overall: str | None = None) -> TestExecutionResult:
    """A TestExecutionResult with pytest -v stdout carrying per-test statuses.

    Keys are bare test function names; values are "passed"/"failed"/"error".
    """
    lines = "\n".join(f"test_calc.py::{name} {status.upper()}" for name, status in statuses.items())
    failed = sum(1 for s in statuses.values() if s != STATUS_PASSED)
    passed = len(statuses) - failed
    overall = overall or (STATUS_PASSED if failed == 0 else STATUS_FAILED)
    return TestExecutionResult(
        project_id="proj",
        overall_status=overall,
        exit_code=0 if failed == 0 else 1,
        stdout=lines + "\n",
        summary=ExecutionSummary(
            total_files=1, total_test_functions=len(statuses),
            passed=passed, failed=failed,
        ),
        file_results=[TestFileResult(file_path="test_calc.py", status=overall)],
    )


class TestCandidateHelpers:
    def test_candidate_id_is_deterministic(self):
        assert _candidate_id("a.py", 3, "return a + b") == _candidate_id("a.py", 3, "return a + b")
        assert _candidate_id("a.py", 3, "return a + b") != _candidate_id("a.py", 4, "return a + b")

    def test_parse_line_no(self):
        assert _parse_line_no("L42") == 42
        assert _parse_line_no("l7") == 7
        assert _parse_line_no("7") == 7
        assert _parse_line_no("") is None
        assert _parse_line_no("abc") is None
        assert _parse_line_no("L0") is None

    def test_parse_line_no_rejects_negative(self):
        assert _parse_line_no("L-3") is None

    def test_detect_operand_family(self):
        assert _detect_operand_family("add", "") == "+"
        assert _detect_operand_family("subtract_then_mod", "") == "-"
        assert _detect_operand_family("multiply", "") == "*"
        assert _detect_operand_family("div", "") == "/"
        assert _detect_operand_family("helper", "") is None
        assert _detect_operand_family("foo", "test_add_basic") == "+"

    def test_resolve_source_file_rejects_traversal(self, tmp_path):
        root = tmp_path / "source"
        root.mkdir()
        (root / "calc.py").write_text("x", encoding="utf-8")
        assert _resolve_source_file(root, "calc.py") is not None
        assert _resolve_source_file(root, "../calc.py") is None
        assert _resolve_source_file(root, "sub/../../calc.py") is None
        assert _resolve_source_file(root, "missing.py") is None
        assert _resolve_source_file(root, "") is None
        assert _resolve_source_file(root, "/etc/passwd") is None

    def test_resolve_source_file_absolute_escape(self, tmp_path):
        root = tmp_path / "source"
        root.mkdir()
        outside = tmp_path / "outside.py"
        outside.write_text("x", encoding="utf-8")
        # Absolute path to an external file must not resolve inside the root.
        assert _resolve_source_file(root, str(outside).replace("\\", "/").lstrip("/")) is None

    def test_resolve_source_file_rejects_nul(self, tmp_path):
        root = tmp_path / "source"
        root.mkdir()
        assert _resolve_source_file(root, "bad\x00name.py") is None

    def test_resolve_source_file_rejects_drive_letter(self, tmp_path):
        root = tmp_path / "source"
        root.mkdir()
        assert _resolve_source_file(root, "C:/Windows/win.ini") is None

    def test_resolve_source_file_symlink_cannot_escape(self, tmp_path):
        root = tmp_path / "source"
        root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("x = 1", encoding="utf-8")
        try:
            (root / "escape").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError, PermissionError):
            pass  # environment lacks symlink/junction privileges; nothing to assert
        else:
            # realpath containment: a symlinked subdir pointing outside the root
            # must not resolve as a contained source file.
            assert _resolve_source_file(root, "escape/secret.py") is None

    def test_resolve_source_file_atomic_write_target_contained(self, tmp_path):
        root = tmp_path / "source"
        root.mkdir()
        (root / "calc.py").write_text("x = 1", encoding="utf-8")
        # The resolved absolute path must sit strictly inside the root, so an
        # atomic write at that exact path can never redirect outside the project.
        resolved = _resolve_source_file(root, "calc.py")
        assert resolved is not None
        assert Path(os.path.realpath(str(resolved))).is_relative_to(
            Path(os.path.realpath(str(root)))
        )

    def test_pool_order_key_numeric_line_tiebreak(self):
        def cand(cid, loc):
            return repair_service.RepairCandidate(
                candidate_id=cid, file_path="a.py", source_location=loc,
                operation="replace", before="x", after="y", confidence=0.8)

        # Phase 5A: "L2" must sort before "L10" (string compare would invert).
        assert _pool_order_key(cand("lo", "L2")) < _pool_order_key(cand("hi", "L10"))

    def test_pool_order_key_confidence_primary_and_stable_tie(self):
        def cand(cid, conf, file, loc):
            return repair_service.RepairCandidate(
                candidate_id=cid, file_path=file, source_location=loc,
                operation="replace", before="x", after="y", confidence=conf)

        high = cand("high", 0.9, "z.py", "L99")
        low = cand("low", 0.7, "a.py", "L1")
        assert _pool_order_key(high) < _pool_order_key(low)
        assert _pool_order_key(cand("s1", 0.75, "a.py", "L3")) == \
            _pool_order_key(cand("s2", 0.75, "a.py", "L3"))

    def test_pool_order_key_unparseable_line_sorts_first(self):
        def cand(cid, loc):
            return repair_service.RepairCandidate(
                candidate_id=cid, file_path="a.py", source_location=loc,
                operation="replace", before="x", after="y", confidence=0.8)

        assert _pool_order_key(cand("m", "")) < _pool_order_key(cand("n", "L1"))


class TestLargestCompatibleBatch:
    """Unit tests for the Phase 5A batch partition helper."""

    @staticmethod
    def _cand(cid, loc="L2", fn="add", file="calc.py"):
        return repair_service.RepairCandidate(
            candidate_id=cid, file_path=file, source_location=loc,
            operation="replace", before="return a - b",
            after=f"return a + b  # {cid}", target_function=fn)

    def test_empty_and_single_passers_yield_no_batch(self):
        assert _largest_compatible_batch([]) == []
        assert _largest_compatible_batch([self._cand("c1")]) == []

    def test_compatible_passers_combine_in_pool_order(self):
        batch = _largest_compatible_batch([
            self._cand("c1", "L2", "add"),
            self._cand("c2", "L5", "sub"),
            self._cand("c3", "L8", "mul"),
        ])
        assert [c.candidate_id for c in batch] == ["c1", "c2", "c3"]

    def test_conflict_does_not_discard_unrelated_passer(self):
        # Same function conflicts; the unrelated passer still joins the batch.
        batch = _largest_compatible_batch([
            self._cand("a1", "L2", "add"),
            self._cand("a2", "L2", "add"),
            self._cand("u", "L9", "util"),
        ])
        assert [c.candidate_id for c in batch] == ["a1", "u"]

    def test_overlapping_span_conflicts(self):
        batch = _largest_compatible_batch([
            self._cand("p", "L2", "add"),
            self._cand("q", "L2", "other"),
            self._cand("r", "L9", "util"),
        ])
        assert [c.candidate_id for c in batch] == ["p", "r"]

    def test_unparseable_span_conflicts_fail_closed(self):
        batch = _largest_compatible_batch([
            self._cand("n", "", "add"),
            self._cand("p", "L2", "add"),
            self._cand("q", "L9", "util"),
        ])
        assert [c.candidate_id for c in batch] == ["p", "q"]


class TestAttemptWindowAndBatchScope:
    """Phase 5A: the configured attempt window bounds the slice; a whole
    slice of independently passing candidates combines into one batch that
    is re-validated before approval."""

    _SRC = (
        "def add(a, b):\n    return a - b\n\n"
        "def plus(a, b):\n    return a - b\n\n"
        "def sub(a, b):\n    return a + b\n\n"
        "def subtract(a, b):\n    return a + b\n"
    )
    _TESTS = (
        "from calc import add, plus, sub, subtract\n\n"
        "def test_add_returns_sum():\n    assert add(2, 3) == 5\n\n"
        "def test_plus_returns_sum():\n    assert plus(2, 3) == 5\n\n"
        "def test_sub_returns_diff():\n    assert sub(5, 3) == 2\n\n"
        "def test_subtract_returns_diff():\n    assert subtract(7, 2) == 5\n"
    )
    _CASES = [
        ("test_add_returns_sum", "add", "return a + b", 1),
        ("test_plus_returns_sum", "plus", "return a + b", 4),
        ("test_sub_returns_diff", "sub", "return a - b", 7),
        ("test_subtract_returns_diff", "subtract", "return a - b", 10),
    ]

    @staticmethod
    def _returns(text):
        out, cur = {}, None
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("def "):
                cur = stripped[4:].split("(", 1)[0].strip()
            elif cur and stripped.startswith("return "):
                out[cur] = stripped
        return out

    def _setup(self, tmp_path):
        src = tmp_path / "proj" / "source"
        gt = tmp_path / "proj" / "generated_tests"
        src.mkdir(parents=True)
        gt.mkdir(parents=True)
        (src / "calc.py").write_text(self._SRC, encoding="utf-8")
        (gt / "test_calc.py").write_text(
            "def test_placeholder():\n    assert True\n", encoding="utf-8")
        functions = [
            SourceFunction(
                name=name, qualified_name=f"calc.{name}",
                file_path="calc.py", line_start=ls, line_end=ls + 1,
                args=["a", "b"])
            for _test, name, _want, ls in self._CASES
        ]
        cm = CodeMap(project_id="proj", created_at=_now(), source_modules=[
            SourceModule(path="calc.py", language="python",
                         functions=functions)])
        findings = [
            DiagnosisFinding(
                finding_id=f"f-{name}", test_file="test_calc.py",
                test_function=test_name, status="failed",
                failure_signature="assertion", category="assertion",
                linked_locations=[SourceLocation(
                    source_file="calc.py", line_start=ls, line_end=ls + 1,
                    qualified_name=f"calc.{name}", confidence=0.7)])
            for test_name, name, _want, ls in self._CASES
        ]
        diag = DiagnosisResult(
            project_id="proj", created_at=_now(),
            overall_status="failures_diagnosed",
            summary=DiagnosisSummary(total_findings=len(findings)),
            findings=findings)
        retest = ReTestResult(
            project_id="proj", status="still_failing", diagnosis_id="diag1",
            selected_tests=[
                ReTestSelection(test_file="test_calc.py", test_function=t)
                for t, _n, _w, _ls in self._CASES],
            comparisons=[
                ReTestComparison(
                    test_file="test_calc.py", test_function=t,
                    baseline_status="failed", retest_status="failed",
                    verdict=VERDICT_STILL_FAILING)
                for t, _n, _w, _ls in self._CASES],
            summary=ReTestSummary(executed=4, still_failing=4),
            created_at=_now())
        return src, gt, cm, diag, retest

    def _fake_exec(self):
        def fake(test_dir, project_id, *, source_root, container_tag=None):
            text = (Path(source_root) / "calc.py").read_text(encoding="utf-8")
            returns = self._returns(text)
            statuses = {
                test_name: ("passed" if returns.get(name) == want else "failed")
                for test_name, name, want, _ls in self._CASES
            }
            return _suite_result(statuses)
        return fake

    def test_default_window_bounds_slice_and_batches_it(self, tmp_path):
        src, gt, cm, diag, retest = self._setup(tmp_path)
        with patch("app.execution.runner.execute_tests",
                   side_effect=self._fake_exec()):
            result = repair_from_artifacts(
                diag, cm, None, retest,
                source_dir=src, generated_test_dir=gt, project_id="proj")
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        singles = [a for a in result.attempts
                   if not a.candidate_id.startswith("batch:")]
        batch = [a for a in result.attempts
                 if a.candidate_id.startswith("batch:")]
        assert len(singles) == 3  # default ATP_REPAIR_MAX_ATTEMPTS=3
        assert len(batch) == 1 and batch[0].validation_status == "passed"
        # Deterministic numeric pool order: L1 add, L4 plus, L7 sub (L10 out).
        assert [c.target_function for c in result.selected_batch] == \
            ["add", "plus", "sub"]
        assert (src / "calc.py").read_text(encoding="utf-8") == self._SRC

    def test_wider_configured_window_reaches_fourth_passer(
        self, tmp_path, monkeypatch,
    ):
        src, gt, cm, diag, retest = self._setup(tmp_path)
        monkeypatch.setattr(repair_service.config, "REPAIR_MAX_ATTEMPTS", 4)
        with patch("app.execution.runner.execute_tests",
                   side_effect=self._fake_exec()):
            result = repair_from_artifacts(
                diag, cm, None, retest,
                source_dir=src, generated_test_dir=gt, project_id="proj")
        singles = [a for a in result.attempts
                   if not a.candidate_id.startswith("batch:")]
        assert len(singles) == 4
        assert [c.target_function for c in result.selected_batch] == \
            ["add", "plus", "sub", "subtract"]
        assert all(a.validation_status == "passed" for a in singles)
        assert (src / "calc.py").read_text(encoding="utf-8") == self._SRC

    def test_mid_slice_unavailable_fails_closed(self, tmp_path, monkeypatch):
        """A later candidate losing the execution environment aborts the
        whole slice: earlier passers are never offered as an authorized
        repair, and the result is not a success."""
        src, gt, cm, diag, retest = self._setup(tmp_path)
        monkeypatch.setattr(repair_service.config, "REPAIR_MAX_WORKERS", 1)

        def fake_exec(test_dir, project_id, *, source_root, container_tag=None):
            returns = self._returns(
                (Path(source_root) / "calc.py").read_text(encoding="utf-8"))
            if returns.get("plus") == "return a + b":
                # Candidate 2's isolated sandbox is gone mid-slice.
                return _suite_result({}, overall="unavailable")
            statuses = {
                test_name: ("passed" if returns.get(name) == want else "failed")
                for test_name, name, want, _ls in self._CASES
            }
            return _suite_result(statuses)

        with patch("app.execution.runner.execute_tests",
                   side_effect=fake_exec):
            result = repair_from_artifacts(
                diag, cm, None, retest,
                source_dir=src, generated_test_dir=gt, project_id="proj")

        assert result.status == REPAIR_UNAVAILABLE
        assert [a.validation_status for a in result.attempts] == \
            ["passed", "unavailable"]
        assert not any(a.candidate_id.startswith("batch:")
                       for a in result.attempts)
        assert result.selected_candidate is None
        assert result.selected_batch == []
        assert result.application_state == "not_applied"
        assert result.final_validation.status == "not_run"
        assert (src / "calc.py").read_text(encoding="utf-8") == self._SRC


class TestGenerate:
    def test_generates_binop_candidate_when_evidence_contradicts(self, tmp_path):
        p = _project(tmp_path, "def add(a, b):\n    return a - b\n")
        cm = _codemap()
        fn = cm.source_modules[0].functions[0]
        src_file = p["source"] / "calc.py"
        content = src_file.read_text(encoding="utf-8")
        cands = repair_service._generate_candidates_for_function(fn, "test_add_basic", src_file, content)
        assert len(cands) == 1
        c = cands[0]
        assert c.before == "return a - b"
        assert c.after == "return a + b"
        assert c.operation == "replace_us_op_-_with_+"
        assert c.operation.startswith("replace")
        assert c.confidence == 0.8  # evidence from the function's own name

    def test_no_candidate_when_body_already_correct(self, tmp_path):
        p = _project(tmp_path, "def add(a, b):\n    return a + b\n")
        cm = _codemap()
        fn = cm.source_modules[0].functions[0]
        cands = repair_service._generate_candidates_for_function(fn, "test_add_basic", p["source"], "def add(a, b):\n    return a + b\n")
        assert cands == []

    def test_no_candidate_without_evidence(self, tmp_path):
        p = _project(tmp_path, "def helper(a, b):\n    return a - b\n")
        fn = SourceFunction(
            name="helper",
            qualified_name="calc.helper",
            file_path="calc.py",
            line_start=1,
            line_end=3,
            args=["a", "b"],
        )
        cands = repair_service._generate_candidates_for_function(
            fn, "test_helper_whatever", p["source"], "def helper(a, b):\n    return a - b\n"
        )
        # No word evidence in name or suggested test name -> no candidate.
        assert cands == []

    def test_evidence_from_suggested_test_name_lowers_confidence(self, tmp_path):
        p = _project(tmp_path, "def compute(a, b):\n    return a + b\n")
        cm = _codemap()
        fn = cm.source_modules[0].functions[0]
        fn.args = ["a", "b"]
        cands = repair_service._generate_candidates_for_function(fn, "test_add_basic", p["source"], "def compute(a, b):\n    return a + b\n")
        assert cands == []  # body matches implied op, so no candidate


class TestApply:
    def test_apply_candidate_to_text(self):
        cand = repair_service.RepairCandidate(
            candidate_id="c1",
            file_path="calc.py",
            source_location="L2",
            before="return a - b",
            after="return a + b",
        )
        updated, ok = _apply_candidate_to_text("def add(a, b):\n    return a - b\n", cand)
        assert ok
        assert updated == "def add(a, b):\n    return a + b\n"

    def test_apply_preserves_indentation(self):
        cand = repair_service.RepairCandidate(
            candidate_id="c1",
            file_path="calc.py",
            source_location="L2",
            before="return a + b",
            after="return a * b",
        )
        updated, ok = _apply_candidate_to_text("def add(a, b):\n    return a + b\n", cand)
        assert updated == "def add(a, b):\n    return a * b\n"

    def test_apply_rejects_when_before_mismatch(self):
        cand = repair_service.RepairCandidate(
            candidate_id="c1",
            file_path="calc.py",
            source_location="L2",
            before="return a + b",
            after="return a * b",
        )
        updated, ok = _apply_candidate_to_text("def add(a, b):\n    return a - b\n", cand)
        assert not ok
        assert updated == "def add(a, b):\n    return a - b\n"


class TestRepairLoop:
    def _run(self, tmp_path, execute_results, source_text="def add(a, b):\n    return a - b\n",
             pid="proj", still_failing=("test_add_basic",), gt_text=None):
        p = _project(tmp_path, source_text)
        if gt_text is not None:
            (p["gt"] / "test_calc.py").write_text(gt_text, encoding="utf-8")
        cm = _codemap(project_id=pid)
        diag = _diagnosis()
        plan = _plan()
        retest = _retest(list(still_failing), project_id=pid)
        results = execute_results if isinstance(execute_results, list) else [execute_results]
        kwargs = {"side_effect": results} if len(results) > 1 else {"return_value": results[0]}
        with patch("app.execution.runner.execute_tests", **kwargs) as mock:
            result = repair_from_artifacts(
                diag, cm, plan, retest,
                source_dir=p["source"],
                generated_test_dir=p["gt"],
                project_id=pid,
            )
        return result, mock, p

    def test_blocked_when_codemap_missing(self, tmp_path):
        p = _project(tmp_path, "def add(a, b):\n    return a - b\n")
        plan = _plan()
        retest = _retest(["test_add_basic"])
        with patch("app.execution.runner.execute_tests") as mock:
            result = repair_from_artifacts(
                _diagnosis(), None, plan, retest,
                source_dir=p["source"], generated_test_dir=p["gt"], project_id="proj",
            )
        assert result.status == REPAIR_BLOCKED
        assert not mock.called

    def test_blocked_when_no_still_failing(self, tmp_path):
        p = _project(tmp_path, "def add(a, b):\n    return a - b\n")
        cm = _codemap()
        diag = _diagnosis()
        retest = _retest([])
        with patch("app.execution.runner.execute_tests") as mock:
            result = repair_from_artifacts(
                diag, cm, _plan(), retest,
                source_dir=p["source"], generated_test_dir=p["gt"], project_id="proj",
            )
        assert result.status == REPAIR_BLOCKED
        assert not mock.called

    def test_validated_pending_approval_on_first_pass(self, tmp_path):
        baseline = _suite_result({"test_add_basic": "failed"})
        candidate = _suite_result({"test_add_basic": "passed"})
        result, mock, p = self._run(tmp_path, [baseline, candidate])
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.selected_candidate is not None
        assert result.selected_candidate.after == "return a + b"
        assert result.selected_candidate.target_function == "add"
        assert result.selected_candidate.attempt_number == 1
        assert len(result.attempts) == 1
        assert result.attempts[0].validation_status == "passed"
        # the candidate-validation acceptance baseline is persisted for reuse by
        # final validation (same justified boundary)
        assert result.baseline_statuses == {"test_add_basic": "failed"}
        assert result.target_test_functions == ["test_add_basic"]
        # baseline run + one candidate validation run
        assert mock.call_count == 2
        # Original source untouched.
        assert (p["source"] / "calc.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"

    def test_original_source_never_modified(self, tmp_path):
        source_text = "def add(a, b):\n    return a - b\n"
        baseline = _suite_result({"test_add_basic": "failed"})
        candidate = _suite_result({"test_add_basic": "failed"})
        result, _, p = self._run(tmp_path, [baseline, candidate], source_text=source_text)
        assert (p["source"] / "calc.py").read_text(encoding="utf-8") == source_text
        # Source file count unchanged (no mutation artifacts in original tree).
        assert len(list(p["source"].iterdir())) == 1

    def test_failed_then_second_candidate_passes(self, tmp_path):
        # Two distinct still-failing functions each yield a candidate.
        p = _project(tmp_path, "def add(a, b):\n    return a - b\n\ndef sub(a, b):\n    return a * b\n")
        cm = _codemap()
        # Baseline: both fail. First candidate (add) fails; second (sub) passes.
        plan = _plan()
        diag = _diagnosis()
        retest = _retest(["test_add_basic", "test_sub_basic"])
        with patch(
            "app.execution.runner.execute_tests",
            side_effect=[
                _suite_result({"test_add_basic": "failed", "test_sub_basic": "failed"}),
                _suite_result({"test_add_basic": "failed", "test_sub_basic": "failed"}),
                _suite_result({"test_add_basic": "failed", "test_sub_basic": "passed"}),
            ],
        ) as mock:
            result = repair_from_artifacts(
                diag, cm, plan, retest,
                source_dir=p["source"], generated_test_dir=p["gt"], project_id="proj",
            )
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert len(result.attempts) == 2
        assert result.attempts[0].validation_status == "failed"
        assert result.attempts[1].validation_status == "passed"
        assert mock.call_count == 3  # baseline + two candidate runs

    def test_all_failed_returns_failed(self, tmp_path):
        baseline = _suite_result({"test_add_basic": "failed"})
        candidate = _suite_result({"test_add_basic": "failed"})
        result, mock, _ = self._run(tmp_path, [baseline, candidate])
        assert result.status != REPAIR_BLOCKED
        assert mock.call_count >= 1

    def test_no_duplicate_candidate_execution(self, tmp_path):
        # All candidates fail -> 'failed'; verify the same candidate id never runs twice.
        baseline = _suite_result({"test_add_basic": "failed"})
        candidate = _suite_result({"test_add_basic": "failed"})
        result, mock, _ = self._run(tmp_path, [baseline, candidate])
        ids = {a.candidate_id for a in result.attempts}
        assert len(ids) == len(result.attempts)  # no repeat
        assert mock.call_count == len(ids) + 1  # +1 for the baseline run

    def test_unavailable_returns_unavailable(self, tmp_path):
        result, _, _ = self._run(tmp_path, TestExecutionResult(
            project_id="proj", overall_status="unavailable", exit_code=-1,
            summary=ExecutionSummary(total_files=0),
        ))
        assert result.status == REPAIR_UNAVAILABLE

    def test_bounded_loop_respects_config(self, tmp_path, monkeypatch):
        import app.core.config as config
        monkeypatch.setattr(config, "REPAIR_MAX_ATTEMPTS", 2)
        baseline = _suite_result({"test_add_basic": "failed"})
        candidate = _suite_result({"test_add_basic": "failed"})
        result, mock, _ = self._run(tmp_path, [baseline, candidate])
        assert mock.call_count <= 3

    def test_rejected_when_target_failure_remains(self, tmp_path):
        # B: the candidate fixes nothing the tests can observe -> rejected.
        baseline = _suite_result({"test_add_basic": "failed"})
        candidate = _suite_result({"test_add_basic": "failed"})
        result, mock, _ = self._run(tmp_path, [baseline, candidate])
        assert result.status == REPAIR_FAILED
        assert result.selected_candidate is None
        assert result.attempts[0].validation_status == "failed"
        assert "target" in result.attempts[0].failure_reason

    def test_rejected_when_regression(self, tmp_path):
        # C: target passes but a previously-passing unrelated test fails -> rejected.
        gt_text = "def test_add_basic():\n    assert True\n\ndef test_helper_passes():\n    assert True\n"
        baseline = _suite_result({"test_add_basic": "failed", "test_helper_passes": "passed"})
        candidate = _suite_result({"test_add_basic": "passed", "test_helper_passes": "failed"})
        result, _, _ = self._run(tmp_path, [baseline, candidate], gt_text=gt_text)
        assert result.status == REPAIR_FAILED
        assert result.selected_candidate is None
        assert "regression" in result.attempts[0].failure_reason
        assert "test_helper_passes" in result.attempts[0].failure_reason

    def test_pre_existing_scaffold_failure_allows(self, tmp_path):
        # D: an unrelated pre-existing NotImplementedError scaffold must not
        # invalidate a candidate whose target is safely resolved with no regressions.
        gt_text = (
            "def test_add_basic():\n    assert True\n\n"
            "def test_add_edge_a_none():\n    raise NotImplementedError('edge case: None')\n"
        )
        baseline = _suite_result({"test_add_basic": "failed", "test_add_edge_a_none": "failed"})
        candidate = _suite_result({"test_add_basic": "passed", "test_add_edge_a_none": "failed"})
        result, mock, _ = self._run(
            tmp_path, [baseline, candidate], gt_text=gt_text,
            still_failing=("test_add_basic", "test_add_edge_a_none"),
        )
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert len(result.attempts) == 1
        assert result.attempts[0].validation_status == "passed"

    def test_fail_closed_when_only_scaffold_targets(self, tmp_path):
        # E: the target's only linked test is a scaffold -> no behavioural
        # evidence the repair changes anything -> fail closed (reject).
        gt_text = (
            "def test_add_basic():\n    assert True\n\n"
            "def test_add_edge_a_none():\n    raise NotImplementedError('edge case: None')\n"
        )
        baseline = _suite_result({"test_add_basic": "passed", "test_add_edge_a_none": "failed"})
        candidate = _suite_result({"test_add_basic": "passed", "test_add_edge_a_none": "failed"})
        result, _, _ = self._run(
            tmp_path, [baseline, candidate], gt_text=gt_text,
            still_failing=("test_add_edge_a_none",),
        )
        assert result.status == REPAIR_FAILED
        assert result.selected_candidate is None
        assert "target" in result.attempts[0].failure_reason

    def test_early_stop_when_no_more_candidates(self, tmp_path):
        # G: after the only candidate fails, stop early with the exact reason.
        baseline = _suite_result({"test_add_basic": "failed"})
        candidate = _suite_result({"test_add_basic": "failed"})
        result, mock, _ = self._run(tmp_path, [baseline, candidate])
        assert result.status == REPAIR_FAILED
        assert "No additional evidence-supported candidate available; stopped early." in result.reasons
        assert mock.call_count == 2


class TestUserBehavioralTargetResolution:
    """Regression: user-written behavioral test names (`test_add_returns_sum`)
    are only resolvable through the CodeMap `test_mappings`, never through the
    M8 naming grammar; M11 must use those mappings for both target resolution
    and still-failing linkage or the candidate is silently rejected."""

    @staticmethod
    def _codemap_with_mapping() -> CodeMap:
        cm = _codemap()
        cm.test_mappings = [
            TestMapping(
                test_function="test_add_returns_sum",
                test_file="user_test_calc.py",
                source_target="calc.add",
                source_file="calc.py",
                confidence=0.9,
                method="import_analysis",
            ),
            TestMapping(
                test_function="test_sub_negative",
                test_file="user_test_calc.py",
                source_target="calc.sub",
                source_file="calc.py",
                confidence=0.8,
                method="import_analysis",
            ),
        ]
        return cm

    def test_resolve_repair_targets_uses_mappings(self):
        cm = self._codemap_with_mapping()
        retest = _retest(["test_add_returns_sum"])
        targets = repair_service._resolve_repair_targets(cm, retest, None, {})
        assert [t.qualified_name for t in targets] == ["calc.add"]

    def test_grammar_fallback_unchanged(self):
        cm = _codemap()
        retest = _retest(["test_add_basic"])
        targets = repair_service._resolve_repair_targets(cm, retest, None, {})
        assert [t.qualified_name for t in targets] == ["calc.add"]

    def test_ambiguous_mapping_fails_closed(self):
        cm = self._codemap_with_mapping()
        cm.test_mappings[0].source_target = "calc.missing_target"
        retest = _retest(["test_add_returns_sum"])
        targets = repair_service._resolve_repair_targets(cm, retest, None, {})
        assert targets == []

    def test_still_failing_linkage_via_mappings(self):
        cm = self._codemap_with_mapping()
        retest = _retest(["test_add_returns_sum", "test_sub_negative"])
        still = repair_service._still_failing_tests_for_target(
            retest.comparisons, codemap=cm
        )
        assert still["calc.add"] == {"test_add_returns_sum"}
        assert still["add"] == {"test_add_returns_sum"}
        assert still["calc.sub"] == {"test_sub_negative"}

    def test_validated_approval_through_user_behavioral_test(self, tmp_path):
        """End-to-end: a mapping-resolved user test drives the repair to
        validated_pending_approval. Regression: pre-fix, the still-failing
        linkage could not match `test_add_returns_sum` to `add`, so the
        candidate was always rejected for 'target failure not resolved'."""
        p = _project(tmp_path, "def add(a, b):\n    return a - b\n")
        (p["gt"] / "user_test_calc.py").write_text(
            "def test_add_returns_sum():\n    assert add(2, 3) == 5\n", encoding="utf-8"
        )
        cm = self._codemap_with_mapping()
        diag = _diagnosis()
        plan = _plan()
        retest = _retest(["test_add_returns_sum"])
        baseline = _suite_result({"test_add_returns_sum": "failed"})
        candidate = _suite_result({"test_add_returns_sum": "passed"})
        with patch("app.execution.runner.execute_tests", side_effect=[baseline, candidate]):
            result = repair_from_artifacts(
                diag, cm, plan, retest,
                source_dir=p["source"], generated_test_dir=p["gt"], project_id="proj",
            )
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.selected_candidate is not None
        assert result.selected_candidate.after == "return a + b"
        assert result.selected_candidate.target_function == "add"
        assert len(result.attempts) == 1
        assert result.attempts[0].validation_status == "passed"


class TestApproval:
    def _write_repair_result(self, workspace: Path, project_id: str, owner=None,
                             baseline_statuses=None, target_test_functions=None):
        from app.models.repair import RepairResult
        from app.services import project_ingestion as ingestion

        cand = repair_service.RepairCandidate(
            candidate_id="c1",
            file_path="calc.py",
            source_location="L2",
            before="return a - b",
            after="return a + b",
        )
        attempt = repair_service.RepairAttempt(
            attempt_number=1,
            candidate_id=cand.candidate_id,
            file_path="calc.py",
            source_location="L2",
            validation_status="passed",
            created_at=_now(),
        )
        result = RepairResult(
            project_id=project_id or "proj",
            status=repair_service.REPAIR_VALIDATED_PENDING_APPROVAL,
            attempts=[attempt],
            selected_candidate=cand,
            approval_state="pending",
            application_state="not_applied",
            baseline_statuses=dict(baseline_statuses or {}),
            target_test_functions=list(target_test_functions or []),
            created_at=_now(),
        )
        ingestion.save_repair(workspace, result.model_dump_json())
        return result

    def _source(self, workspace: Path, project_id: str) -> Path:
        from app.models.project import ProjectMeta

        meta = ProjectMeta(project_id=project_id, name="proj", origin="upload", created_at=_now())
        meta_path = workspace / project_id / ".meta" / "meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
        src = workspace / project_id / "source"
        src.mkdir(parents=True, exist_ok=True)
        f = src / "calc.py"
        f.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        return f

    def _gt(self, workspace: Path, project_id: str) -> Path:
        gt = workspace / project_id / "generated_tests"
        gt.mkdir(parents=True, exist_ok=True)
        (gt / "test_calc.py").write_text("def test_add_basic():\n    assert 1 + 1 == 2\n", encoding="utf-8")
        return gt

    def test_rejected_when_no_repair_result(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        from app.models.project import ProjectMeta
        meta = ProjectMeta(project_id="proj", name="proj", origin="upload", created_at=_now())
        meta_path = workspace / "proj" / ".meta" / "meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
        with patch("app.execution.runner.execute_tests") as mock:
            # No persisted result.
            try:
                approve_repair("proj", workspace=workspace)
                assert False, "expected FileNotFoundError"
            except FileNotFoundError:
                pass
            assert not mock.called

    def test_rejected_when_not_pending_approval(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._source(workspace, "proj")
        self._gt(workspace, "proj")
        from app.models.repair import RepairResult
        result = RepairResult(
            project_id="proj",
            status=repair_service.REPAIR_FAILED,
            created_at=_now(),
        )
        from app.services import project_ingestion as ingestion
        ingestion.save_repair(workspace, result.model_dump_json())
        with patch("app.execution.runner.execute_tests") as mock:
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "rejected"
        assert "No valid candidate" in approved.reasons[0]
        assert not mock.called
        # Source not modified.
        assert self._source(workspace, "proj").read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"

    def test_rejected_when_source_changed_since_validation(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src_f = workspace / "proj" / "source" / "calc.py"
        src_f.parent.mkdir(parents=True)
        src_f.write_text("def add(a, b):\n    return a + 1\n", encoding="utf-8")
        self._gt(workspace, "proj")
        # meta.json so approve_repair can resolve source_root (upload origin).
        from app.models.project import ProjectMeta
        meta = ProjectMeta(project_id="proj", name="proj", origin="upload", created_at=_now())
        meta_path = workspace / "proj" / ".meta" / "meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
        self._write_repair_result(workspace, "proj")
        with patch("app.execution.runner.execute_tests") as mock:
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "rejected"
        assert approved.reasons == ["Original source changed since candidate validation; approval invalidated."]
        assert not mock.called
        assert src_f.read_text(encoding="utf-8") == "def add(a, b):\n    return a + 1\n"

    def test_rejected_when_already_applied(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(workspace, "proj")
        from app.services import project_ingestion as ingestion
        raw = ingestion.read_repair(workspace, "proj")
        from app.models.repair import RepairResult
        repair = RepairResult.model_validate_json(raw)
        repair.application_state = "applied"
        # The duplicate-approval rejection boundary requires a RECORDED final-
        # validation outcome: an applied record without one is an interrupted
        # validation and legitimately retries validation only (Phase 5G P4).
        repair.final_validation = repair_service.FinalValidation(status="passed")
        ingestion.save_repair(workspace, repair.model_dump_json())
        with patch("app.execution.runner.execute_tests") as mock:
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "rejected"
        assert "already been applied" in approved.reasons[0]
        assert not mock.called

    def test_concurrent_standalone_approval_serializes_and_records_truthfully(self, tmp_path):
        """Two concurrent standalone approvals must serialize on the same
        per-project lock the pipeline uses: the validated patch lands exactly
        once and the persisted record never claims `not_applied` while the
        source contains the patch.

        Reproduces the standalone-path race: a second approval that loaded the
        pending evidence before the winner saved would overwrite the APPLIED
        record with a stale not-applied rejection."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(workspace, "proj")

        real_read = repair_service._read_latest_repair
        b_loaded = threading.Event()
        a_done = threading.Event()
        results: dict = {}

        def hooked_read(ws, pid):
            loaded = real_read(ws, pid)
            if threading.current_thread().name == "approve-b":
                b_loaded.set()
                # Bounded liveness guard, not an interleaving device: when the
                # serializing lock is already held by B, A cannot run at all
                # and this wait simply expires.
                a_done.wait(5.0)
            return loaded

        def approve(name):
            try:
                results[name] = approve_repair("proj", workspace=workspace)
            except Exception as exc:  # pragma: no cover - surfaced via assertion
                results[name] = exc

        with patch.object(repair_service, "_read_latest_repair", side_effect=hooked_read), \
             patch("app.execution.runner.execute_tests", return_value=_exec_result("passed", 0)):
            t_b = threading.Thread(target=approve, args=("b",), name="approve-b", daemon=True)
            t_b.start()
            assert b_loaded.wait(10.0), "second approval never read the repair evidence"
            t_a = threading.Thread(target=approve, args=("a",), name="approve-a", daemon=True)
            t_a.start()
            t_a.join(timeout=15.0)
            a_done.set()
            t_b.join(timeout=10.0)
            t_a.join(timeout=10.0)
        assert not t_a.is_alive() and not t_b.is_alive()
        assert not any(isinstance(r, Exception) for r in results.values()), results

        from app.models.repair import RepairResult
        from app.services import project_ingestion as ingestion
        final = RepairResult.model_validate_json(ingestion.read_repair(workspace, "proj"))
        source_text = (workspace / "proj" / "source" / "calc.py").read_text(encoding="utf-8")
        # Applied exactly once, and the persisted record matches the source.
        assert source_text == "def add(a, b):\n    return a + b\n"
        assert final.application_state == "applied"
        # Exactly one approval won; the other was safely rejected.
        assert sorted(r.status for r in results.values()) == ["applied", "rejected"]

    @pytest.mark.parametrize("payload", [
        "{not valid json",  # truncated/corrupt JSON
        "{}",               # schema-invalid (no project_id/created_at)
    ])
    def test_corrupt_repair_evidence_refused_never_touches_source(self, payload, tmp_path):
        """Corrupt persisted repair evidence must fail closed: no controlled
        execution, no source modification, and the corrupt file is never
        overwritten."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src_f = self._source(workspace, "proj")
        repair_p = workspace / "proj" / ".meta" / "repair.json"
        repair_p.parent.mkdir(parents=True, exist_ok=True)
        repair_p.write_text(payload, encoding="utf-8")
        with patch("app.execution.runner.execute_tests") as mock:
            with pytest.raises(repair_service.RepairEvidenceCorruptError):
                approve_repair("proj", workspace=workspace)
        assert not mock.called
        assert src_f.read_text(encoding="utf-8") == "def add(a, b):\n    return a - b\n"
        assert repair_p.read_text(encoding="utf-8") == payload

    def test_apply_and_final_validation_passes(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src_f = self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(workspace, "proj")
        with patch("app.execution.runner.execute_tests", return_value=_exec_result("passed", 0)) as mock:
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        assert approved.application_state == "applied"
        assert approved.final_validation.status == "passed"
        # Source now patched.
        assert src_f.read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"
        assert mock.call_count == 1

    def test_apply_preserves_unrelated_source(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src_f = self._source(workspace, "proj")
        src_f.write_text("def add(a, b):\n    return a - b\n\ndef other():\n    return 42\n", encoding="utf-8")
        self._gt(workspace, "proj")
        self._write_repair_result(workspace, "proj")
        with patch("app.execution.runner.execute_tests", return_value=_exec_result("passed", 0)):
            approve_repair("proj", workspace=workspace)
        assert src_f.read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n\ndef other():\n    return 42\n"

    def test_final_validation_after_apply(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(workspace, "proj")
        # Final validation reports failure -> applied status retained, final marked failed.
        with patch("app.execution.runner.execute_tests", return_value=_exec_result("failed", 1)):
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        assert approved.final_validation.status == "failed"

    # --- Final-validation acceptance boundary (frozen M11 regression tests) ---

    def test_final_validation_allows_pre_existing_scaffold_failures(self, tmp_path):
        """Requirement 12: baseline user behavioural test FAILS and generated
        scaffold tests FAIL; candidate resolves the behavioural test with no
        regressions; final validation must report SUCCESS even though the SAME
        pre-existing generated failures remain after apply."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src_f = self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(
            workspace, "proj",
            baseline_statuses={
                "test_add_returns_sum": "failed",
                "test_add_success": "failed",
                "test_add_edge_a_none": "failed",
                "test_add_edge_b_none": "failed",
            },
            target_test_functions=["test_add_returns_sum"],
        )
        final = _suite_result({
            "test_add_returns_sum": "passed",
            "test_add_success": "failed",
            "test_add_edge_a_none": "failed",
            "test_add_edge_b_none": "failed",
        })
        with patch("app.execution.runner.execute_tests", return_value=final):
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        assert approved.application_state == "applied"
        assert approved.final_validation.status == "passed"
        assert "pre-existing failure" in approved.final_validation.reason
        # the approved candidate was actually applied
        assert src_f.read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"

    def test_final_validation_rejects_regression(self, tmp_path):
        """Requirement 13: a previously-passing test that becomes failing after
        apply must fail final validation."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src_f = self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(
            workspace, "proj",
            baseline_statuses={
                "test_add_returns_sum": "failed",
                "test_helper_passes": "passed",
            },
            target_test_functions=["test_add_returns_sum"],
        )
        final = _suite_result({
            "test_add_returns_sum": "passed",
            "test_helper_passes": "failed",
        })
        with patch("app.execution.runner.execute_tests", return_value=final):
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        assert approved.final_validation.status == "failed"
        assert "regression" in approved.final_validation.reason
        assert "test_helper_passes" in approved.final_validation.reason
        # candidate applied (final failure does not roll back the explicit approval)
        assert src_f.read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"

    def test_final_validation_rejects_unresolved_target(self, tmp_path):
        """Requirement 14: if the target behavioural test is STILL failing after
        approval, final validation fails."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(
            workspace, "proj",
            baseline_statuses={"test_add_returns_sum": "failed"},
            target_test_functions=["test_add_returns_sum"],
        )
        final = _suite_result({"test_add_returns_sum": "failed"})
        with patch("app.execution.runner.execute_tests", return_value=final):
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        assert approved.final_validation.status == "failed"
        assert "transition" in approved.final_validation.reason

    def test_final_validation_fail_closed_when_unavailable(self, tmp_path):
        """Requirement 15: Docker unavailable stays a distinct fail-closed status."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(
            workspace, "proj",
            baseline_statuses={"test_add_returns_sum": "failed"},
            target_test_functions=["test_add_returns_sum"],
        )
        run = TestExecutionResult(
            project_id="proj", overall_status="unavailable", exit_code=-1,
            summary=ExecutionSummary(total_files=0),
        )
        with patch("app.execution.runner.execute_tests", return_value=run):
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        assert approved.final_validation.status == "unavailable"

    def test_final_validation_fail_closed_when_timeout(self, tmp_path):
        """Requirement 15: a timed-out/errored final run fails closed."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._source(workspace, "proj")
        self._gt(workspace, "proj")
        self._write_repair_result(
            workspace, "proj",
            baseline_statuses={"test_add_returns_sum": "failed"},
            target_test_functions=["test_add_returns_sum"],
        )
        run = TestExecutionResult(
            project_id="proj", overall_status="timeout", exit_code=-1,
            summary=ExecutionSummary(total_files=0),
        )
        with patch("app.execution.runner.execute_tests", return_value=run):
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        assert approved.final_validation.status == "failed"
        assert "closed" in approved.final_validation.reason
# -- Assertion-established candidates ------------------------

def _assert_finding(test_file, test_function, qualified_name):
    return DiagnosisFinding(
        finding_id="f-" + test_function,
        test_file=test_file,
        test_function=test_function,
        status="failed",
        failure_signature="assertion",
        category="assertion",
        linked_locations=[
            SourceLocation(
                source_file="shop.py",
                line_start=1,
                line_end=10,
                qualified_name=qualified_name,
                confidence=0.5,
            ),
        ],
    )


def _write_test_dir(root: Path, files: dict) -> Path:
    # Flat layout matches production finding names (merged user tests and
    # generated files both live at the executed directory root).
    for name, content in files.items():
        (root / name).write_text(content, encoding="utf-8")
    return root


class TestAssertionCandidates:
    def test_direct_binop_candidate_from_assertion(self, tmp_path):
        src = "def total_cost(price, qty):\n    return price + qty\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_total():\n    assert total_cost(10, 3) == 30\n",
        })
        findings = [_assert_finding("test_shop.py", "test_total", "total_cost")]
        fn = SourceFunction(
            name="total_cost", qualified_name="total_cost",
            file_path="shop.py", line_start=1, line_end=2, args=["price", "qty"])
        cands = repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return price + qty"
        assert cands[0].after == "return price * qty"

    def test_traced_temp_candidate_from_assertion(self, tmp_path):
        src = ("def apply_discount(subtotal, discount_rate):\n"
               "    discount_amount = subtotal * discount_rate\n"
               "    return subtotal + discount_amount\n")
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_disc():\n    assert apply_discount(100, 0.10) == 90\n",
        })
        findings = [_assert_finding("test_shop.py", "test_disc", "apply_discount")]
        fn = SourceFunction(
            name="apply_discount", qualified_name="apply_discount",
            file_path="shop.py", line_start=1, line_end=3,
            args=["subtotal", "discount_rate"])
        cands = repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return subtotal + discount_amount"
        assert cands[0].after == "return subtotal - discount_amount"

    def test_no_candidate_when_code_correct(self, tmp_path):
        src = "def calculate_tax(subtotal, tax_rate):\n    return subtotal * tax_rate\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_tax():\n    assert calculate_tax(100, 0.08) == 8\n",
        })
        findings = [_assert_finding("test_shop.py", "test_tax", "calculate_tax")]
        fn = SourceFunction(
            name="calculate_tax", qualified_name="calculate_tax",
            file_path="shop.py", line_start=1, line_end=2,
            args=["subtotal", "tax_rate"])
        assert repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_no_candidate_from_name_alone(self, tmp_path):
        src = "def add(a, b):\n    return a - b\n"
        tdir = _write_test_dir(tmp_path, {"test_shop.py": "x = 1\n"})
        fn = SourceFunction(
            name="add", qualified_name="add",
            file_path="shop.py", line_start=1, line_end=2, args=["a", "b"])
        assert repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, [], [tdir]) == []

    def test_no_candidate_when_ambiguous(self, tmp_path):
        src = "def f(a, b):\n    return a - b\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_f():\n    assert f(2, 2) == 4\n",
        })
        findings = [_assert_finding("test_shop.py", "test_f", "f")]
        fn = SourceFunction(
            name="f", qualified_name="f",
            file_path="shop.py", line_start=1, line_end=2, args=["a", "b"])
        assert repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_no_candidate_for_nonliteral_args(self, tmp_path):
        src = "def f(a, b):\n    return a - b\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_f():\n    x = 2\n    assert f(x, 2) == 5\n",
        })
        findings = [_assert_finding("test_shop.py", "test_f", "f")]
        fn = SourceFunction(
            name="f", qualified_name="f",
            file_path="shop.py", line_start=1, line_end=2, args=["a", "b"])
        assert repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_no_candidate_when_assertions_disagree(self, tmp_path):
        src = "def f(a, b):\n    return a - b\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": ("def test_f1():\n    assert f(10, 3) == 30\n"
                             "def test_f2():\n    assert f(10, 3) == 7\n"),
        })
        findings = [_assert_finding("test_shop.py", "test_f1", "f"),
                    _assert_finding("test_shop.py", "test_f2", "f")]
        fn = SourceFunction(
            name="f", qualified_name="f",
            file_path="shop.py", line_start=1, line_end=2, args=["a", "b"])
        assert repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_parametrized_rows_establish_pairs(self, tmp_path):
        src = ("def line_total(unit_price, quantity):\n"
               "    return unit_price + quantity\n")
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": (
                "import pytest\n"
                "@pytest.mark.parametrize(\n"
                '    ("unit_price", "quantity", "expected"),\n'
                "    [(10.0, 3, 30.0), (2.5, 4, 10.0)],\n"
                ")\n"
                "def test_total(unit_price, quantity, expected):\n"
                "    assert line_total(unit_price, quantity) == expected\n"
            ),
        })
        findings = [_assert_finding("test_shop.py", "test_total", "line_total")]
        fn = SourceFunction(
            name="line_total", qualified_name="line_total",
            file_path="shop.py", line_start=1, line_end=2,
            args=["unit_price", "quantity"])
        cands = repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return unit_price + quantity"
        assert cands[0].after == "return unit_price * quantity"

    def test_guarded_temp_candidate_from_assertion(self, tmp_path):
        src = ("def apply_discount(subtotal, discount_rate):\n"
               "    if not 0 <= discount_rate <= 1:\n"
               '        raise ValueError("bad rate")\n'
               "    discount_amount = subtotal * discount_rate\n"
               "    return subtotal + discount_amount\n")
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_disc():\n    assert apply_discount(100, 0.10) == 90\n",
        })
        findings = [_assert_finding("test_shop.py", "test_disc", "apply_discount")]
        fn = SourceFunction(
            name="apply_discount", qualified_name="apply_discount",
            file_path="shop.py", line_start=1, line_end=5,
            args=["subtotal", "discount_rate"])
        cands = repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return subtotal + discount_amount"
        assert cands[0].after == "return subtotal - discount_amount"

    def test_guard_with_return_stays_unsupported(self, tmp_path):
        src = ("def f(a, b):\n"
               "    if a == 0:\n"
               "        return 0\n"
               "    return a + b\n")
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_f():\n    assert f(10, 3) == 30\n",
        })
        findings = [_assert_finding("test_shop.py", "test_f", "f")]
        fn = SourceFunction(
            name="f", qualified_name="f",
            file_path="shop.py", line_start=1, line_end=4, args=["a", "b"])
        assert repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir]) == []

# -- Validation evidence alignment ------------------------

from app.models.diagnosis import CATEGORY_ASSERTION


def _shop_codemap():
    mod = SourceModule(
        path="shop.py",
        language="python",
        functions=[
            SourceFunction(
                name="total_cost", qualified_name="total_cost",
                file_path="shop.py", line_start=1, line_end=2,
                args=["price", "qty"]),
        ],
    )
    return CodeMap(project_id="proj", created_at=_now(), source_modules=[mod])


def _shop_project(tmp_path: Path) -> dict:
    src = tmp_path / "shop" / "source"
    gt = tmp_path / "shop" / "generated_tests"
    src.mkdir(parents=True)
    gt.mkdir(parents=True)
    (src / "shop.py").write_text(
        "def total_cost(price, qty):\n    return price + qty\n", encoding="utf-8")
    (gt / "user_test_shop.py").write_text(
        "def test_total():\n    assert total_cost(10, 3) == 30\n", encoding="utf-8")
    (gt / "test_shop.py").write_text(
        "def test_total_cost_edge_none():\n"
        "    raise NotImplementedError(\"Edge case: None value\")\n",
        encoding="utf-8")
    return {"source": src, "gt": gt, "pid": "proj"}


def _shop_finding():
    return DiagnosisFinding(
        finding_id="f-assert",
        test_file="user_test_shop.py",
        test_function="test_total",
        status="failed",
        failure_signature="assertion",
        category=CATEGORY_ASSERTION,
        linked_locations=[
            SourceLocation(
                source_file="shop.py", line_start=1, line_end=2,
                qualified_name="total_cost", confidence=0.5),
        ],
    )


def _shop_diagnosis(findings):
    return DiagnosisResult(
        project_id="proj", created_at=_now(), overall_status="failures_diagnosed",
        summary=DiagnosisSummary(total_findings=len(findings)), findings=findings,
        warnings=[])


def _shop_retest():
    comparisons = [ReTestComparison(
        test_file="test_shop.py", test_function="test_total_cost_edge_none",
        baseline_status="failed", retest_status="failed",
        verdict=VERDICT_STILL_FAILING)]
    summary = ReTestSummary()
    summary.still_failing = 1
    summary.executed = 1
    return ReTestResult(
        project_id="proj", status="still_failing", diagnosis_id="diag1",
        selected_tests=[ReTestSelection(
            test_file="test_shop.py", test_function="test_total_cost_edge_none")],
        comparisons=comparisons, summary=summary, created_at=_now())


def _status_suite(statuses: dict, filename: str) -> TestExecutionResult:
    lines = "\n".join(f"{filename}::{name} {status.upper()}"
                      for name, status in statuses.items())
    failed = sum(1 for s in statuses.values() if s != STATUS_PASSED)
    passed = len(statuses) - failed
    return TestExecutionResult(
        project_id="proj", overall_status="failed" if failed else "passed",
        exit_code=1 if failed else 0, stdout=lines, stderr="",
        summary=ExecutionSummary(
            total_files=1, passed=passed, failed=failed, errors=0),
        file_results=[TestFileResult(
            file_path=filename,
            status="failed" if failed else "passed")],
    )


class TestValidationEvidenceAlignment:
    def test_relevant_tests_union_assertion_and_retest(self):
        fn = SourceFunction(
            name="total_cost", qualified_name="total_cost",
            file_path="shop.py", line_start=1, line_end=2,
            args=["price", "qty"])
        diag = _shop_diagnosis([_shop_finding()])
        got = repair_service._relevant_tests_for_target(
            fn, {"total_cost": {"test_total_cost_edge_none"}},
            {"test_total_cost_edge_none"}, diag)
        assert got == {"test_total_cost_edge_none", "test_total"}

    def test_relevant_tests_excludes_unlinked_and_nonstrue(self):
        fn = SourceFunction(
            name="total_cost", qualified_name="total_cost",
            file_path="shop.py", line_start=1, line_end=2,
            args=["price", "qty"])
        other = _shop_finding()
        other = other.model_copy(update={
            "test_function": "test_other",
            "linked_locations": [
                SourceLocation(
                    source_file="shop.py", line_start=1, line_end=2,
                    qualified_name="other_fn", confidence=0.5)],
            "category": "exception",
        })
        diag = _shop_diagnosis([other])
        assert repair_service._relevant_tests_for_target(
            fn, {}, set(), diag) == set()
        assert repair_service._relevant_tests_for_target(
            fn, {}, set(), None) == set()

    def test_user_assertion_transition_accepts_candidate(self, tmp_path):
        p = _shop_project(tmp_path)
        baseline = _status_suite({
            "test_total": "failed",
            "test_total_cost_edge_none": "failed",
        }, "user_test_shop.py")
        candidate = _status_suite({
            "test_total": "passed",
            "test_total_cost_edge_none": "failed",
        }, "user_test_shop.py")
        with patch("app.execution.runner.execute_tests",
                   side_effect=[baseline, candidate]):
            result = repair_from_artifacts(
                _shop_diagnosis([_shop_finding()]), _shop_codemap(), None,
                _shop_retest(), source_dir=p["source"],
                generated_test_dir=p["gt"], project_id="proj")
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.selected_candidate is not None
        assert result.selected_candidate.after == "return price * qty"

    def test_fix_with_regression_rejected(self, tmp_path):
        p = _shop_project(tmp_path)
        baseline = _status_suite({
            "test_total": "failed",
            "test_control": "passed",
        }, "user_test_shop.py")
        candidate = _status_suite({
            "test_total": "passed",
            "test_control": "failed",
        }, "user_test_shop.py")
        with patch("app.execution.runner.execute_tests",
                   side_effect=[baseline, candidate]):
            result = repair_from_artifacts(
                _shop_diagnosis([_shop_finding()]), _shop_codemap(), None,
                _shop_retest(), source_dir=p["source"],
                generated_test_dir=p["gt"], project_id="proj")
        assert result.status != REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.selected_candidate is None

    def test_missing_candidate_evidence_rejected(self, tmp_path):
        p = _shop_project(tmp_path)
        baseline = _status_suite({
            "test_total": "failed",
            "test_total_cost_edge_none": "failed",
        }, "user_test_shop.py")
        candidate = _status_suite({
            "test_total_cost_edge_none": "failed",
        }, "user_test_shop.py")
        with patch("app.execution.runner.execute_tests",
                   side_effect=[baseline, candidate]):
            result = repair_from_artifacts(
                _shop_diagnosis([_shop_finding()]), _shop_codemap(), None,
                _shop_retest(), source_dir=p["source"],
                generated_test_dir=p["gt"], project_id="proj")
        assert result.status != REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.selected_candidate is None

    def test_unlinked_transition_not_counted(self, tmp_path):
        p = _shop_project(tmp_path)
        baseline = _status_suite({
            "test_other": "failed",
            "test_total_cost_edge_none": "failed",
        }, "user_test_shop.py")
        candidate = _status_suite({
            "test_other": "passed",
            "test_total_cost_edge_none": "failed",
        }, "user_test_shop.py")
        with patch("app.execution.runner.execute_tests",
                   side_effect=[baseline, candidate]):
            result = repair_from_artifacts(
                _shop_diagnosis([_shop_finding()]), _shop_codemap(), None,
                _shop_retest(), source_dir=p["source"],
                generated_test_dir=p["gt"], project_id="proj")
        assert result.status != REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.selected_candidate is None

# -- Repair targets from diagnosis assertions ------------------------

class TestTargetsFromDiagnosis:
    @staticmethod
    def _diag(findings):
        from app.models.diagnosis import DiagnosisResult

        return DiagnosisResult(
            project_id="proj", created_at=_now(), findings=findings)

    def test_assertion_finding_resolves_target_without_comparisons(self):
        from app.models.diagnosis import DiagnosisFinding, SourceLocation
        from app.models.codemap import CodeMap, SourceFunction, SourceModule
        from datetime import datetime, timezone as _tz

        mod = SourceModule(
            path="calc.py", language="python",
            functions=[SourceFunction(
                name="add", qualified_name="calc.add",
                file_path="calc.py", line_start=1, line_end=3,
                args=["a", "b"])])
        codemap = CodeMap(
            project_id="proj", created_at=datetime.now(_tz.utc),
            source_modules=[mod],
            test_mappings=[TestMapping(
                test_function="test_add_returns_sum",
                test_file="user_test_calc.py",
                source_target="calc.add",
                source_file="calc.py",
                confidence=0.9,
                method="import_analysis")])
        finding = DiagnosisFinding(
            finding_id="f1", test_file="user_test_calc.py",
            test_function="test_add_returns_sum[2-3-5]",
            status="failed", failure_signature="assertion",
            category="assertion",
            linked_locations=[SourceLocation(
                source_file="calc.py", line_start=1, line_end=3,
                qualified_name="calc.add", confidence=0.9)])
        targets = repair_service._resolve_repair_targets(
            codemap, None, self._diag([finding]), {})
        assert [t.qualified_name for t in targets] == ["calc.add"]

    def test_exception_finding_never_resolves_target(self):
        from app.models.diagnosis import DiagnosisFinding, SourceLocation

        finding = DiagnosisFinding(
            finding_id="f2", test_file="test_calc.py",
            test_function="test_add_basic",
            status="failed", failure_signature="TypeError",
            category="exception",
            linked_locations=[SourceLocation(
                source_file="calc.py", line_start=1, line_end=3,
                qualified_name="calc.add", confidence=0.9)])
        targets = repair_service._resolve_repair_targets(
            _codemap(), None, self._diag([finding]), {})
        assert targets == []

    def test_linked_location_resolves_target_without_name_mapping(self):
        from app.models.diagnosis import DiagnosisFinding, SourceLocation
        from app.models.codemap import CodeMap, SourceFunction, SourceModule
        from datetime import datetime, timezone as _tz

        mod = SourceModule(
            path="inventory.py", language="python",
            functions=[SourceFunction(
                name="can_fulfill", qualified_name="inventory.can_fulfill",
                file_path="inventory.py", line_start=4, line_end=8,
                args=["available", "requested"])])
        codemap = CodeMap(
            project_id="proj", created_at=datetime.now(_tz.utc),
            source_modules=[mod])
        finding = DiagnosisFinding(
            finding_id="f3", test_file="user_test_inventory_contract.py",
            test_function="test_fulfills_when_stock_exactly_matches_request",
            status="failed", failure_signature="assertion",
            category="assertion",
            linked_locations=[SourceLocation(
                source_file="inventory.py", line_start=4, line_end=8,
                qualified_name="inventory.can_fulfill", confidence=0.7)])
        targets = repair_service._resolve_repair_targets(
            codemap, None, self._diag([finding]), {})
        assert [t.qualified_name for t in targets] == ["inventory.can_fulfill"]

    def test_bare_linked_name_not_resolved_without_exact_qn(self):
        from app.models.diagnosis import DiagnosisFinding, SourceLocation
        from app.models.codemap import CodeMap, SourceFunction, SourceModule
        from datetime import datetime, timezone as _tz

        mod = SourceModule(
            path="inventory.py", language="python",
            functions=[SourceFunction(
                name="can_fulfill", qualified_name="inventory.can_fulfill",
                file_path="inventory.py", line_start=4, line_end=8,
                args=["available", "requested"])])
        codemap = CodeMap(
            project_id="proj", created_at=datetime.now(_tz.utc),
            source_modules=[mod])
        finding = DiagnosisFinding(
            finding_id="f4", test_file="user_test_inventory_contract.py",
            test_function="test_fulfills_when_stock_exactly_matches_request",
            status="failed", failure_signature="assertion",
            category="assertion",
            linked_locations=[SourceLocation(
                source_file="inventory.py", line_start=4, line_end=8,
                qualified_name="can_fulfill", confidence=0.7)])
        targets = repair_service._resolve_repair_targets(
            codemap, None, self._diag([finding]), {})
        assert targets == []


# -- Parallel validation and batch approval ------------------------

class TestParallelValidation:
    def _cand(self, cid, line=2, after="return a + b", func="add"):
        from app.services.repair import RepairCandidate

        return RepairCandidate(
            candidate_id=cid, file_path="calc.py",
            source_location=f"L{line}", operation="replace",
            before="return a - b", after=after,
            target_function=func)

    def _attempt(self, candidate, passed, attempt_no=1):
        from datetime import datetime, timezone

        from app.services.repair import RepairAttempt

        return (RepairAttempt(
            attempt_number=attempt_no, candidate_id=candidate.candidate_id,
            file_path="calc.py", source_location="L2",
            operation="replace", before="x", after="y",
            validation_status="passed" if passed else "failed",
            created_at=datetime.now(timezone.utc)), passed, False)

    def test_concurrent_validation_overlaps_workers(self):
        import threading
        import time

        from unittest.mock import patch

        from app.services import repair as rep

        peak = {"n": 0, "current": 0}
        lock = threading.Lock()

        def fake_validate(candidate, **kwargs):
            with lock:
                peak["current"] += 1
                peak["n"] = max(peak["n"], peak["current"])
            try:
                time.sleep(0.2)
                return self._attempt(
                    candidate, False, kwargs.get("attempt_no", 1))
            finally:
                with lock:
                    peak["current"] -= 1

        cands = [self._cand("c1"), self._cand("c2")]
        jobs = [(c, {"t"}) for c in cands]
        with patch.object(rep, "_validate_one_candidate",
                          side_effect=fake_validate):
            ordered = list(rep._validate_candidates(
                jobs, baseline_statuses={}, source_dir=None,
                generated_test_dir=None, project_id="p", start_no=1,
                workers=2))
        assert [c.candidate_id for c, _, _, _ in ordered] == ["c1", "c2"]
        assert peak["n"] == 2

    def test_executor_error_falls_back_to_sequential(self):
        from unittest.mock import patch

        from app.services import repair as rep

        calls = {"n": 0}

        def flaky(candidate, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("worker blew up")
            return self._attempt(
                candidate, False, kwargs.get("attempt_no", 1))

        cands = [self._cand("c1"), self._cand("c2")]
        jobs = [(c, {"t"}) for c in cands]
        with patch.object(rep, "_validate_one_candidate",
                          side_effect=flaky):
            ordered = list(rep._validate_candidates(
                jobs, baseline_statuses={}, source_dir=None,
                generated_test_dir=None, project_id="p", start_no=5,
                workers=2))
        assert len(ordered) == 2
        assert [a.attempt_number for _, a, _, _ in ordered] == [5, 6]
        assert calls["n"] >= 2

    def test_unique_container_tags_per_worker(self):
        from unittest.mock import patch

        from app.services import repair as rep

        seen = []

        def spy(candidate, **kwargs):
            seen.append(kwargs.get("container_tag"))
            return self._attempt(
                candidate, False, kwargs.get("attempt_no", 1))

        cands = [self._cand("c1"), self._cand("c2")]
        jobs = [(c, {"t"}) for c in cands]
        with patch.object(rep, "_validate_one_candidate",
                          side_effect=spy):
            list(rep._validate_candidates(
                jobs, baseline_statuses={}, source_dir=None,
                generated_test_dir=None, project_id="p", start_no=1,
                workers=2))
        assert len(set(seen)) == 2
        assert all(seen)

    def test_sequential_path_uses_no_tag(self):
        from unittest.mock import patch

        from app.services import repair as rep

        seen = []

        def spy(candidate, **kwargs):
            seen.append(kwargs.get("container_tag", "missing"))
            return self._attempt(candidate, False)

        jobs = [(self._cand("c1"), {"t"})]
        with patch.object(rep, "_validate_one_candidate",
                          side_effect=spy):
            list(rep._validate_candidates(
                jobs, baseline_statuses={}, source_dir=None,
                generated_test_dir=None, project_id="p", start_no=1,
                workers=1))
        assert seen == [None]


class TestBatchApproval:
    @staticmethod
    def _fn(name, start, end):
        from app.models.codemap import SourceFunction

        return SourceFunction(
            name=name, qualified_name=name, file_path="calc.py",
            line_start=start, line_end=end, args=["a", "b"])

    def test_batch_combined_pass_selects_batch(self, tmp_path):
        from app.services import repair as rep

        src = tmp_path / "source"
        src.mkdir()
        (src / "calc.py").write_text(
            "def add(a, b):\n    return a - b\n\n"
            "def sub(a, b):\n    return a + b\n", encoding="utf-8")
        gt = tmp_path / "gen"
        gt.mkdir()
        cands = [
            rep.RepairCandidate(
                candidate_id="ca", file_path="calc.py",
                source_location="L2", operation="replace",
                before="return a - b", after="return a + b",
                target_function="add"),
            rep.RepairCandidate(
                candidate_id="cb", file_path="calc.py",
                source_location="L5", operation="replace",
                before="return a + b", after="return a - b",
                target_function="sub"),
        ]
        target_tests = {"add": {"t_add"}, "sub": {"t_sub"}}
        cand_to_fn = {"ca": self._fn("add", 1, 2),
                      "cb": self._fn("sub", 4, 5)}
        baseline = {"t_add": "failed", "t_sub": "failed", "t_ok": "passed"}

        def fake_exec(*, test_dir, project_id, source_root,
                      container_tag=None):
            from app.models.execution import (
                ExecutionSummary, TestExecutionResult, TestFileResult)

            text = (Path(source_root) / "calc.py").read_text(
                encoding="utf-8")
            add_ok = "return a + b" in text.split("def sub")[0]
            sub_ok = "return a - b" in text.split("def sub")[1]
            statuses = {
                "t_add": "passed" if add_ok else "failed",
                "t_sub": "passed" if sub_ok else "failed",
                "t_ok": "passed",
            }
            lines = [f"t.py::{k} {v.upper()}" for k, v in statuses.items()]
            failed = sum(1 for v in statuses.values() if v != "passed")
            return TestExecutionResult(
                project_id=project_id,
                overall_status="failed" if failed else "passed",
                exit_code=1 if failed else 0,
                stdout="\n".join(lines), stderr="",
                summary=ExecutionSummary(
                    total_files=1, total_test_functions=len(statuses),
                    passed=len(statuses) - failed, failed=failed, errors=0),
                file_results=[TestFileResult(
                    file_path="t.py",
                    status="failed" if failed else "passed")])

        from unittest.mock import patch

        with patch.object(rep, "_validated_exec",
                          side_effect=lambda **k: fake_exec(**k)):
            ok, attempt, detail = rep.validate_repair_batch(
                cands, target_tests=target_tests, cand_to_fn=cand_to_fn,
                baseline_statuses=baseline,
                source_dir=src, generated_test_dir=gt, project_id="p",
                attempt_no=3)
        assert ok is True
        assert attempt.validation_status == "passed"
        assert "t_add" in detail or "no regressions" in detail

    def test_batch_conflict_refused_without_execution(self, tmp_path):
        from unittest.mock import patch

        from app.services import repair as rep

        src = tmp_path / "source"
        src.mkdir()
        (src / "calc.py").write_text(
            "def add(a, b):\n    return a - b\n", encoding="utf-8")
        gt = tmp_path / "gen"
        gt.mkdir()
        cands = [
            rep.RepairCandidate(
                candidate_id="ca", file_path="calc.py",
                source_location="L2", operation="replace",
                before="return a - b", after="return a + b",
                target_function="add"),
            rep.RepairCandidate(
                candidate_id="cb", file_path="calc.py",
                source_location="L2", operation="replace",
                before="return a - b", after="return a * b",
                target_function="add"),
        ]
        with patch.object(rep, "_validated_exec") as mocked:
            ok, attempt, detail = rep.validate_repair_batch(
                cands, target_tests={"add": {"t_add"}},
                cand_to_fn={"ca": self._fn("add", 1, 2),
                            "cb": self._fn("add", 1, 2)},
                baseline_statuses={"t_add": "failed"},
                source_dir=src, generated_test_dir=gt, project_id="p",
                attempt_no=1)
        assert ok is False
        assert attempt.validation_status == "failed"


# ---------------------------------------------------------------------------
# Comparator / guarded-constant / wrapped-arithmetic candidate generation
# ---------------------------------------------------------------------------


def _linked_fn(name, line_start, line_end, args, file_path="shop.py"):
    return SourceFunction(
        name=name, qualified_name=name, file_path=file_path,
        line_start=line_start, line_end=line_end, args=args)


class TestComparatorCandidates:
    def _golden(self, tmp_path):
        src = "def can_fulfill(available, requested):\n    return available > requested\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": (
                "def test_over_stock():\n    assert can_fulfill(10, 4) is True\n"
                "def test_exactly_matches():\n    assert can_fulfill(4, 4) is True\n"
                "def test_insufficient():\n    assert can_fulfill(4, 10) is False\n"
                "def test_zero_available():\n    assert can_fulfill(0, 5) is False\n"
                "def test_zero_requested():\n    assert can_fulfill(0, 0) is True\n"
            ),
        })
        findings = [_assert_finding("test_shop.py", "test_exactly_matches", "can_fulfill")]
        fn = _linked_fn("can_fulfill", 1, 2, ["available", "requested"])
        return src, tdir, findings, fn

    def test_unique_fit_from_passing_and_failing_evidence(self, tmp_path):
        src, tdir, findings, fn = self._golden(tmp_path)
        cands = repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return available > requested"
        assert cands[0].after == "return available >= requested"
        assert cands[0].source_location == "L2"
        assert cands[0].operation == "replace_cmp_>_with_>="

    def test_generation_is_deterministic(self, tmp_path):
        src, tdir, findings, fn = self._golden(tmp_path)
        first = repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir])
        second = repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir])
        assert [c.model_dump() for c in first] == [c.model_dump() for c in second]
        assert len(first) == 1

    def test_failing_only_ambiguity_refused(self, tmp_path):
        src = "def can_fulfill(available, requested):\n    return available > requested\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": (
                "def test_exactly_matches():\n    assert can_fulfill(4, 4) is True\n"
                "def test_zero_requested():\n    assert can_fulfill(0, 0) is True\n"
            ),
        })
        findings = [
            _assert_finding("test_shop.py", "test_exactly_matches", "can_fulfill"),
            _assert_finding("test_shop.py", "test_zero_requested", "can_fulfill"),
        ]
        fn = _linked_fn("can_fulfill", 1, 2, ["available", "requested"])
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_passing_evidence_rules_out_every_operator(self, tmp_path):
        src = "def check(a, b):\n    return a != b\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": (
                "def test_one():\n    assert check(4, 4) is True\n"
                "def test_two():\n    assert check(2, 5) is True\n"
                "def test_three():\n    assert check(5, 2) is True\n"
            ),
        })
        findings = [_assert_finding("test_shop.py", "test_one", "check")]
        fn = _linked_fn("check", 1, 2, ["a", "b"])
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_reverse_boundary_repair(self, tmp_path):
        src = "def can_fulfill(available, requested):\n    return available >= requested\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": (
                "def test_over():\n    assert can_fulfill(10, 4) is True\n"
                "def test_exact():\n    assert can_fulfill(4, 4) is False\n"
                "def test_short():\n    assert can_fulfill(4, 10) is False\n"
                "def test_more_needed():\n    assert can_fulfill(2, 3) is False\n"
            ),
        })
        findings = [_assert_finding("test_shop.py", "test_exact", "can_fulfill")]
        fn = _linked_fn("can_fulfill", 1, 2, ["available", "requested"])
        cands = repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return available >= requested"
        assert cands[0].after == "return available > requested"

    def test_is_false_and_negated_expectations_supported(self, tmp_path):
        src = "def check(a, b):\n    return a >= b\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": (
                "def test_short():\n    assert check(4, 10) is False\n"
                "def test_exact():\n    assert check(4, 4) is False\n"
                "def test_zero():\n    assert check(0, 1) is not True\n"
            ),
        })
        findings = [_assert_finding("test_shop.py", "test_exact", "check")]
        fn = _linked_fn("check", 1, 2, ["a", "b"])
        cands = repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].after == "return a > b"

    def test_chained_comparison_refused(self, tmp_path):
        src = "def check(a, b):\n    return 0 < a < b\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_x():\n    assert check(2, 3) is True\n",
        })
        findings = [_assert_finding("test_shop.py", "test_x", "check")]
        fn = _linked_fn("check", 1, 2, ["a", "b"])
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_non_argument_operand_refused(self, tmp_path):
        src = "def check(a, b):\n    return a > 0\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_x():\n    assert check(-1, 2) is True\n",
        })
        findings = [_assert_finding("test_shop.py", "test_x", "check")]
        fn = _linked_fn("check", 1, 2, ["a", "b"])
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir]) == []

    def test_no_link_fails_closed(self, tmp_path):
        src = "def can_fulfill(available, requested):\n    return available > requested\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_exact():\n    assert can_fulfill(4, 4) is True\n",
        })
        fn = _linked_fn("can_fulfill", 1, 2, ["available", "requested"])
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, [], [tdir]) == []
        unlinked = DiagnosisFinding(
            finding_id="f-u", test_file="test_shop.py", test_function="test_exact",
            status="failed", failure_signature="assertion", category="assertion",
            linked_locations=[])
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, [unlinked], [tdir]) == []
        other = _assert_finding("test_shop.py", "test_exact", "some_other_fn")
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, [other], [tdir]) == []


_SHIPPING_SRC = (
    "STANDARD_SHIPPING = 40.0\n"
    "FREE_SHIPPING_THRESHOLD = 200.0\n"
    "\n"
    "def shipping_cost(subtotal):\n"
    "    if subtotal < 0:\n"
    '        raise ValueError("negative")\n'
    "    if subtotal > FREE_SHIPPING_THRESHOLD:\n"
    "        return 0.0\n"
    "    return STANDARD_SHIPPING\n"
)


class TestGuardedConstantCandidates:
    def _fn(self):
        return _linked_fn("shipping_cost", 4, 9, ["subtotal"])

    def _tests(self, tmp_path):
        return _write_test_dir(tmp_path, {
            "test_shop.py": (
                "def test_below_threshold():\n    assert shipping_cost(150.0) == 40.0\n"
                "def test_at_threshold():\n    assert shipping_cost(200.0) == 0.0\n"
                "def test_above_threshold():\n    assert shipping_cost(300.0) == 0.0\n"
            ),
        })

    def test_threshold_golden(self, tmp_path):
        tdir = self._tests(tmp_path)
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        cands = repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), _SHIPPING_SRC, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].before == "if subtotal > FREE_SHIPPING_THRESHOLD:"
        assert cands[0].after == "if subtotal >= FREE_SHIPPING_THRESHOLD:"
        assert cands[0].source_location == "L7"

    def test_generation_is_deterministic(self, tmp_path):
        tdir = self._tests(tmp_path)
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        first = repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), _SHIPPING_SRC, findings, [tdir])
        second = repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), _SHIPPING_SRC, findings, [tdir])
        assert [c.model_dump() for c in first] == [c.model_dump() for c in second]

    def test_unresolved_constant_refused(self, tmp_path):
        src = _SHIPPING_SRC.replace("FREE_SHIPPING_THRESHOLD = 200.0\n", "")
        tdir = self._tests(tmp_path)
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), src, findings, [tdir]) == []

    def test_rebound_constant_refused(self, tmp_path):
        tdir = self._tests(tmp_path)
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        reassigned = _SHIPPING_SRC + "FREE_SHIPPING_THRESHOLD = 250.0\n"
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), reassigned, findings, [tdir]) == []
        augmented = _SHIPPING_SRC + "FREE_SHIPPING_THRESHOLD += 50.0\n"
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), augmented, findings, [tdir]) == []

    def test_local_shadow_does_not_disqualify(self, tmp_path):
        src = _SHIPPING_SRC + (
            "\n"
            "def helper():\n"
            "    FREE_SHIPPING_THRESHOLD = 999.0\n"
            "    return FREE_SHIPPING_THRESHOLD\n"
        )
        tdir = self._tests(tmp_path)
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        cands = repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), src, findings, [tdir])
        assert len(cands) == 1
        assert cands[0].after == "if subtotal >= FREE_SHIPPING_THRESHOLD:"

    def test_multi_branch_shape_refused(self, tmp_path):
        tdir = self._tests(tmp_path)
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        with_else = _SHIPPING_SRC.replace(
            "    return STANDARD_SHIPPING\n",
            "    else:\n        return STANDARD_SHIPPING\n")
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), with_else, findings, [tdir]) == []
        two_ifs = (
            "STANDARD_SHIPPING = 40.0\n"
            "FREE_SHIPPING_THRESHOLD = 200.0\n"
            "\n"
            "def shipping_cost(subtotal):\n"
            "    if subtotal > FREE_SHIPPING_THRESHOLD:\n"
            "        return 0.0\n"
            "    if subtotal < 0:\n"
            "        return 40.0\n"
            "    return STANDARD_SHIPPING\n"
        )
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), two_ifs, findings, [tdir]) == []

    def test_nonnumeric_return_refused(self, tmp_path):
        src = _SHIPPING_SRC.replace(
            "        return 0.0\n", '        return "free"\n')
        tdir = self._tests(tmp_path)
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), src, findings, [tdir]) == []

    def test_ambiguous_threshold_evidence_refused(self, tmp_path):
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": (
                "def test_at_threshold():\n    assert shipping_cost(200.0) == 0.0\n"
            ),
        })
        findings = [_assert_finding("test_shop.py", "test_at_threshold", "shipping_cost")]
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), _SHIPPING_SRC, findings, [tdir]) == []

    def test_no_link_fails_closed(self, tmp_path):
        tdir = self._tests(tmp_path)
        assert repair_service._candidates_guarded_constants(
            self._fn(), Path("shop.py"), _SHIPPING_SRC, [], [tdir]) == []


_WRAPPED_HELPER_SRC = (
    "def discount_amount(subtotal, rate):\n"
    "    return round(subtotal * rate, 2)\n"
    "\n"
    "def apply_discount(subtotal, rate):\n"
    "    amount = discount_amount(subtotal, rate)\n"
    "    return round(subtotal + amount, 2)\n"
)
_WRAPPED_TESTS = (
    "def test_no_discount():\n    assert apply_discount(100.0, 0.0) == 100.0\n"
    "def test_subtracted():\n    assert apply_discount(100.0, 0.10) == 90.0\n"
    "def test_full_discount():\n    assert apply_discount(100.0, 1.0) == 0.0\n"
)


class TestWrappedArithmeticCandidates:
    def _fn(self):
        return _linked_fn("apply_discount", 4, 6, ["subtotal", "rate"])

    def _findings(self):
        return [
            _assert_finding("test_shop.py", "test_subtracted", "apply_discount"),
            _assert_finding("test_shop.py", "test_full_discount", "apply_discount"),
        ]

    def test_helper_call_golden(self, tmp_path):
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        cands = repair_service._candidates_wrapped_arithmetic(
            self._fn(), Path("shop.py"), _WRAPPED_HELPER_SRC, self._findings(), [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return round(subtotal + amount, 2)"
        assert cands[0].after == "return round(subtotal - amount, 2)"
        assert cands[0].source_location == "L6"
        assert cands[0].operation == "replace_wrapped_op_+_with_-"
        assert cands[0].confidence == 0.70

    def test_guarded_helper_still_resolved(self, tmp_path):
        src = _WRAPPED_HELPER_SRC.replace(
            "def discount_amount(subtotal, rate):\n"
            "    return round(subtotal * rate, 2)\n",
            "def discount_amount(subtotal, rate):\n"
            "    if subtotal < 0:\n"
            "        raise ValueError(\"subtotal cannot be negative\")\n"
            "    if not 0 <= rate <= 1:\n"
            "        raise ValueError(\"rate must be between 0 and 1\")\n"
            "    return round(subtotal * rate, 2)\n")
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        fn = _linked_fn("apply_discount", 8, 10, ["subtotal", "rate"])
        cands = repair_service._candidates_wrapped_arithmetic(
            fn, Path("shop.py"), src, self._findings(), [tdir])
        assert len(cands) == 1
        assert cands[0].before == "return round(subtotal + amount, 2)"
        assert cands[0].after == "return round(subtotal - amount, 2)"
        assert cands[0].operation == "replace_wrapped_op_+_with_-"
        assert cands[0].confidence == 0.70

    def test_generation_is_deterministic(self, tmp_path):
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        first = repair_service._candidates_wrapped_arithmetic(
            self._fn(), Path("shop.py"), _WRAPPED_HELPER_SRC, self._findings(), [tdir])
        second = repair_service._candidates_wrapped_arithmetic(
            self._fn(), Path("shop.py"), _WRAPPED_HELPER_SRC, self._findings(), [tdir])
        assert [c.model_dump() for c in first] == [c.model_dump() for c in second]

    def test_local_arithmetic_wrapped_golden(self, tmp_path):
        src = ("def apply_discount(subtotal, rate):\n"
               "    amount = subtotal * rate\n"
               "    return round(subtotal + amount, 2)\n")
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        fn = _linked_fn("apply_discount", 1, 3, ["subtotal", "rate"])
        cands = repair_service._candidates_wrapped_arithmetic(
            fn, Path("shop.py"), src, self._findings(), [tdir])
        assert len(cands) == 1
        assert cands[0].after == "return round(subtotal - amount, 2)"
        assert cands[0].confidence == 0.75

    def test_ambiguous_helper_refused(self, tmp_path):
        src = _WRAPPED_HELPER_SRC + (
            "\ndef discount_amount(subtotal, rate):\n"
            "    return subtotal * rate\n"
        )
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        assert repair_service._candidates_wrapped_arithmetic(
            self._fn(), Path("shop.py"), src, self._findings(), [tdir]) == []

    def test_unsupported_helper_body_refused(self, tmp_path):
        src = _WRAPPED_HELPER_SRC.replace(
            "def discount_amount(subtotal, rate):\n"
            "    return round(subtotal * rate, 2)\n",
            "def discount_amount(subtotal, rate):\n"
            "    if rate > 1:\n"
            "        return subtotal\n"
            "    return subtotal * rate\n")
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        fn = _linked_fn("apply_discount", 6, 8, ["subtotal", "rate"])
        assert repair_service._candidates_wrapped_arithmetic(
            fn, Path("shop.py"), src, self._findings(), [tdir]) == []

    def test_helper_with_deeper_call_refused(self, tmp_path):
        src = _WRAPPED_HELPER_SRC.replace(
            "    return round(subtotal * rate, 2)\n",
            "    return round(scale(subtotal) * rate, 2)\n") + (
            "\ndef scale(value):\n"
            "    return value * 1\n"
        )
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        assert repair_service._candidates_wrapped_arithmetic(
            self._fn(), Path("shop.py"), src, self._findings(), [tdir]) == []

    def test_helper_unresolvable_argument_refused(self, tmp_path):
        src = _WRAPPED_HELPER_SRC.replace(
            "    amount = discount_amount(subtotal, rate)\n",
            "    amount = discount_amount(subtotal, BASE_RATE)\n") + (
            "\nBASE_RATE = 0.1\n"
        )
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        assert repair_service._candidates_wrapped_arithmetic(
            self._fn(), Path("shop.py"), src, self._findings(), [tdir]) == []

    def test_non_round_wrapper_refused(self, tmp_path):
        src = ("def apply_discount(subtotal, rate):\n"
               "    amount = subtotal * rate\n"
               "    return abs(subtotal + amount)\n")
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        fn = _linked_fn("apply_discount", 1, 3, ["subtotal", "rate"])
        assert repair_service._candidates_wrapped_arithmetic(
            fn, Path("shop.py"), src, self._findings(), [tdir]) == []

    def test_no_link_fails_closed(self, tmp_path):
        tdir = _write_test_dir(tmp_path, {"test_shop.py": _WRAPPED_TESTS})
        assert repair_service._candidates_wrapped_arithmetic(
            self._fn(), Path("shop.py"), _WRAPPED_HELPER_SRC, [], [tdir]) == []


class TestExistingGeneratorCompatibility:
    def test_plain_binop_body_not_claimed_by_new_generators(self, tmp_path):
        src = "def total_cost(price, qty):\n    return price + qty\n"
        tdir = _write_test_dir(tmp_path, {
            "test_shop.py": "def test_total():\n    assert total_cost(10, 3) == 30\n",
        })
        findings = [_assert_finding("test_shop.py", "test_total", "total_cost")]
        fn = _linked_fn("total_cost", 1, 2, ["price", "qty"])
        assert repair_service._candidates_comparator(
            fn, Path("shop.py"), src, findings, [tdir]) == []
        assert repair_service._candidates_guarded_constants(
            fn, Path("shop.py"), src, findings, [tdir]) == []
        assert repair_service._candidates_wrapped_arithmetic(
            fn, Path("shop.py"), src, findings, [tdir]) == []
        legacy = repair_service._candidates_from_test_assertions(
            fn, Path("shop.py"), src, findings, [tdir])
        assert len(legacy) == 1
        assert legacy[0].after == "return price * qty"


class TestMultiDefectBatchIntegration:
    """Synthetic three-defect run through the real machinery end to end.

    One comparator boundary, one threshold guard, and one call-wrapped
    arithmetic defect are generated from linked assertions, validated
    individually in isolated workspaces, combined into the existing batch
    gate, approved, and applied atomically — all against a temporary
    workspace, never the real MarketFlow project.
    """

    @staticmethod
    def _fn(name, start, end):
        from app.models.codemap import SourceFunction

        return SourceFunction(
            name=name, qualified_name=name, file_path="calc.py",
            line_start=start, line_end=end, args=["a", "b"])

    _STORE = (
        "def can_fulfill(available, requested):\n"
        "    return available > requested\n"
        "\n"
        "def shipping_cost(subtotal):\n"
        "    if subtotal > 200.0:\n"
        "        return 0.0\n"
        "    return 40.0\n"
        "\n"
        "def discount_amount(subtotal, rate):\n"
        "    return round(subtotal * rate, 2)\n"
        "\n"
        "def apply_discount(subtotal, rate):\n"
        "    amount = discount_amount(subtotal, rate)\n"
        "    return round(subtotal + amount, 2)\n"
    )
    _TESTS = (
        "def test_stock_over_is_true():\n    assert can_fulfill(10, 4) is True\n"
        "\n"
        "def test_stock_exactly_matches():\n    assert can_fulfill(4, 4) is True\n"
        "\n"
        "def test_stock_short_is_false():\n    assert can_fulfill(4, 10) is False\n"
        "\n"
        "def test_shipping_below_threshold_standard():\n"
        "    assert shipping_cost(100.0) == 40.0\n"
        "\n"
        "def test_shipping_at_threshold_free():\n"
        "    assert shipping_cost(200.0) == 0.0\n"
        "\n"
        "def test_shipping_above_threshold_free():\n"
        "    assert shipping_cost(300.0) == 0.0\n"
        "\n"
        "def test_no_discount_preserved():\n"
        "    assert apply_discount(100.0, 0.0) == 100.0\n"
        "\n"
        "def test_discount_is_subtracted():\n"
        "    assert apply_discount(100.0, 0.1) == 90.0\n"
    )

    def _artifacts(self):
        functions = [
            SourceFunction(
                name="can_fulfill", qualified_name="store.can_fulfill",
                file_path="store.py", line_start=1, line_end=2,
                args=["available", "requested"]),
            SourceFunction(
                name="shipping_cost", qualified_name="store.shipping_cost",
                file_path="store.py", line_start=4, line_end=7,
                args=["subtotal"]),
            SourceFunction(
                name="discount_amount", qualified_name="store.discount_amount",
                file_path="store.py", line_start=9, line_end=10,
                args=["subtotal", "rate"]),
            SourceFunction(
                name="apply_discount", qualified_name="store.apply_discount",
                file_path="store.py", line_start=12, line_end=14,
                args=["subtotal", "rate"]),
        ]
        cm = CodeMap(
            project_id="proj", created_at=_now(),
            source_modules=[SourceModule(
                path="store.py", language="python", functions=functions)])
        failures = [
            ("test_stock_exactly_matches", "store.can_fulfill", 1, 2),
            ("test_shipping_at_threshold_free", "store.shipping_cost", 4, 7),
            ("test_discount_is_subtracted", "store.apply_discount", 12, 14),
        ]
        findings = [
            DiagnosisFinding(
                finding_id="f-" + name,
                test_file="user_store_contract.py",
                test_function=name,
                status="failed",
                failure_signature="assertion",
                category="assertion",
                linked_locations=[SourceLocation(
                    source_file="store.py", line_start=ls, line_end=le,
                    qualified_name=qn, confidence=0.7)],
            )
            for name, qn, ls, le in failures
        ]
        diag = DiagnosisResult(
            project_id="proj", created_at=_now(),
            overall_status="failures_diagnosed",
            summary=DiagnosisSummary(total_findings=len(findings)),
            findings=findings,
        )
        retest = ReTestResult(
            project_id="proj", status="still_failing", diagnosis_id="diag1",
            selected_tests=[
                ReTestSelection(test_file="user_store_contract.py",
                                test_function=name)
                for name, _, _, _ in failures
            ],
            comparisons=[
                ReTestComparison(
                    test_file="user_store_contract.py", test_function=name,
                    baseline_status="failed", retest_status="failed",
                    verdict=VERDICT_STILL_FAILING)
                for name, _, _, _ in failures
            ],
            summary=ReTestSummary(executed=3, still_failing=3),
            created_at=_now(),
        )
        return cm, diag, retest

    def test_three_defect_batch_validated_and_applied(self, tmp_path, monkeypatch):
        from app.models.project import ProjectMeta
        from app.services import project_ingestion as ingestion

        ws = tmp_path / "ws"
        pid = "proj"
        src = ws / pid / "source"
        gt = ws / pid / "generated_tests"
        src.mkdir(parents=True)
        gt.mkdir(parents=True)
        (src / "store.py").write_text(self._STORE, encoding="utf-8")
        (gt / "user_store_contract.py").write_text(self._TESTS, encoding="utf-8")
        cm, diag, retest = self._artifacts()
        monkeypatch.setattr(repair_service.config, "REPAIR_MAX_WORKERS", 3)

        def fake_exec(test_dir, project_id, *, source_root, container_tag=None):
            text = (Path(source_root) / "store.py").read_text(encoding="utf-8")
            can_ok = "return available >= requested" in text
            ship_ok = "if subtotal >= 200.0:" in text
            disc_ok = "return round(subtotal - amount, 2)" in text
            statuses = {
                "test_stock_over_is_true": "passed",
                "test_stock_exactly_matches": "passed" if can_ok else "failed",
                "test_stock_short_is_false": "passed",
                "test_shipping_below_threshold_standard": "passed",
                "test_shipping_at_threshold_free": "passed" if ship_ok else "failed",
                "test_shipping_above_threshold_free": "passed",
                "test_no_discount_preserved": "passed",
                "test_discount_is_subtracted": "passed" if disc_ok else "failed",
            }
            overall = ("passed" if all(v == "passed" for v in statuses.values())
                       else "failed")
            return _suite_result(statuses, overall=overall)

        with patch("app.execution.runner.execute_tests", side_effect=fake_exec):
            result = repair_from_artifacts(
                diag, cm, None, retest,
                source_dir=src, generated_test_dir=gt, project_id=pid,
            )

            assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
            assert len(result.selected_batch) == 3
            assert {c.after for c in result.selected_batch} == {
                "return available >= requested",
                "if subtotal >= 200.0:",
                "return round(subtotal - amount, 2)",
            }
            assert (src / "store.py").read_text(encoding="utf-8") == self._STORE

            single = [a for a in result.attempts
                      if not a.candidate_id.startswith("batch:")]
            batch = [a for a in result.attempts
                     if a.candidate_id.startswith("batch:")]
            assert len(single) == 3
            assert all(a.validation_status == "passed" for a in single)
            assert len(batch) == 1
            assert batch[0].validation_status == "passed"
            for member in result.selected_batch:
                assert member.candidate_id in batch[0].candidate_id

            meta = ProjectMeta(
                project_id=pid, name=pid, origin="upload", created_at=_now())
            meta_path = ws / pid / ".meta" / "meta.json"
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
            ingestion.save_repair(ws, result.model_dump_json())

            approved = approve_repair(pid, workspace=ws)

        assert approved.status == "applied"
        text = (src / "store.py").read_text(encoding="utf-8")
        assert "return available >= requested" in text
        assert "if subtotal >= 200.0:" in text
        assert "return round(subtotal - amount, 2)" in text
        assert approved.final_validation.status == "passed"

    def test_batch_dead_member_refused(self, tmp_path):
        from app.services import repair as rep

        src = tmp_path / "source"
        src.mkdir()
        (src / "calc.py").write_text(
            "def add(a, b):\n    return a - b\n\n"
            "def sub(a, b):\n    return a - b\n", encoding="utf-8")
        gt = tmp_path / "gen"
        gt.mkdir()
        cands = [
            rep.RepairCandidate(
                candidate_id="ca", file_path="calc.py",
                source_location="L2", operation="replace",
                before="return a - b", after="return a + b",
                target_function="add"),
            rep.RepairCandidate(
                candidate_id="cb", file_path="calc.py",
                source_location="L5", operation="replace",
                before="return a - b", after="return a - b ",
                target_function="sub"),
        ]

        def fake_exec(*, test_dir, project_id, source_root,
                      container_tag=None):
            from app.models.execution import (
                ExecutionSummary, TestExecutionResult, TestFileResult)

            text = (Path(source_root) / "calc.py").read_text(
                encoding="utf-8")
            add_ok = "return a + b" in text
            # t_sub stays failing: the no-op member fixes nothing.
            statuses = {"t_add": "passed" if add_ok else "failed",
                        "t_sub": "failed",
                        "t_ok": "passed"}
            lines = [f"t.py::{k} {v.upper()}" for k, v in statuses.items()]
            failed = sum(1 for v in statuses.values() if v != "passed")
            return TestExecutionResult(
                project_id=project_id,
                overall_status="failed" if failed else "passed",
                exit_code=1 if failed else 0,
                stdout="\n".join(lines), stderr="",
                summary=ExecutionSummary(
                    total_files=1, total_test_functions=3,
                    passed=3 - failed, failed=failed, errors=0),
                file_results=[TestFileResult(
                    file_path="t.py",
                    status="failed" if failed else "passed")])

        from unittest.mock import patch

        with patch.object(rep, "_validated_exec",
                          side_effect=fake_exec):
            ok, attempt, detail = rep.validate_repair_batch(
                cands, target_tests={"add": {"t_add"}, "sub": {"t_sub"}},
                cand_to_fn={"ca": self._fn("add", 1, 2),
                            "cb": self._fn("sub", 4, 5)},
                baseline_statuses={"t_add": "failed", "t_sub": "failed",
                                   "t_ok": "passed"},
                source_dir=src, generated_test_dir=gt, project_id="p",
                attempt_no=1)
        assert ok is False
        assert "cb" in detail

class TestCombinedBatchInteraction:
    """Phase 9 scenario: members pass individually but fail when combined.

    The fake Docker boundary simulates an interaction test that regresses
    ONLY when both fixes are applied together. The combined gate must catch
    it and fall back to the validated single-candidate flow (never applying
    the unsafe combination), and the discovered repair targets must be
    exposed on the result."""

    @staticmethod
    def _artifacts():
        cm = _codemap()
        cm.test_mappings = [
            TestMapping(
                test_function="test_add_returns_sum",
                test_file="user_test_calc.py",
                source_target="calc.add",
                source_file="calc.py",
                confidence=0.9,
                method="import_analysis",
            ),
            TestMapping(
                test_function="test_sub_returns_diff",
                test_file="user_test_calc.py",
                source_target="calc.sub",
                source_file="calc.py",
                confidence=0.9,
                method="import_analysis",
            ),
        ]
        findings = [
            DiagnosisFinding(
                finding_id="f-add",
                test_file="user_test_calc.py",
                test_function="test_add_returns_sum",
                status="failed",
                failure_signature="assertion",
                category="assertion",
                linked_locations=[SourceLocation(
                    source_file="calc.py", line_start=1, line_end=3,
                    qualified_name="calc.add", confidence=0.9)],
            ),
            DiagnosisFinding(
                finding_id="f-sub",
                test_file="user_test_calc.py",
                test_function="test_sub_returns_diff",
                status="failed",
                failure_signature="assertion",
                category="assertion",
                linked_locations=[SourceLocation(
                    source_file="calc.py", line_start=5, line_end=7,
                    qualified_name="calc.sub", confidence=0.8)],
            ),
        ]
        diag = DiagnosisResult(
            project_id="proj",
            created_at=_now(),
            overall_status="failures_diagnosed",
            summary=DiagnosisSummary(total_findings=2),
            findings=findings,
        )
        retest = ReTestResult(
            project_id="proj",
            status="still_failing",
            diagnosis_id="diag1",
            selected_tests=[
                ReTestSelection(test_file="user_test_calc.py",
                                test_function=name)
                for name in ("test_add_returns_sum", "test_sub_returns_diff")
            ],
            comparisons=[
                ReTestComparison(
                    test_file="user_test_calc.py", test_function=name,
                    baseline_status="failed", retest_status="failed",
                    verdict=VERDICT_STILL_FAILING)
                for name in ("test_add_returns_sum", "test_sub_returns_diff")
            ],
            summary=ReTestSummary(executed=2, still_failing=2),
            created_at=_now(),
        )
        return cm, diag, retest

    @pytest.mark.parametrize("workers", [1, 2])
    def test_combined_failure_falls_back_to_single_candidate(
        self, tmp_path, monkeypatch, workers,
    ):
        p = _project(
            tmp_path,
            "def add(a, b):\n    return a - b\n\n"
            "def sub(a, b):\n    return a + b\n",
        )
        (p["gt"] / "user_test_calc.py").write_text(
            "from calc import add, sub\n\n"
            "def test_add_returns_sum():\n    assert add(2, 3) == 5\n\n"
            "def test_sub_returns_diff():\n    assert sub(5, 3) == 2\n\n"
            "def test_integration_guard():\n    assert True\n",
            encoding="utf-8",
        )
        cm, diag, retest = self._artifacts()
        monkeypatch.setattr(repair_service.config, "REPAIR_MAX_WORKERS", workers)

        def fake_exec(test_dir, project_id, *, source_root, container_tag=None):
            text = (Path(source_root) / "calc.py").read_text(encoding="utf-8")
            add_ok = "return a + b" in text.split("def sub")[0]
            sub_ok = "return a - b" in text.split("def sub")[1]
            statuses = {
                "test_add_returns_sum": "passed" if add_ok else "failed",
                "test_sub_returns_diff": "passed" if sub_ok else "failed",
                # Interaction: red only when BOTH fixes are present.
                "test_integration_guard": (
                    "failed" if (add_ok and sub_ok) else "passed"),
            }
            overall = ("passed" if all(v == "passed" for v in statuses.values())
                       else "failed")
            return _suite_result(statuses, overall=overall)

        with patch("app.execution.runner.execute_tests",
                   side_effect=fake_exec):
            result = repair_from_artifacts(
                diag, cm, None, retest,
                source_dir=p["source"], generated_test_dir=p["gt"],
                project_id="proj",
            )

        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.selected_batch == []
        assert result.selected_candidate is not None
        assert result.selected_candidate.target_function == "add"
        batch_attempts = [a for a in result.attempts
                          if a.candidate_id.startswith("batch:")]
        assert len(batch_attempts) == 1
        assert batch_attempts[0].validation_status == "failed"
        assert "regression" in batch_attempts[0].failure_reason
        assert any("falling back to single-candidate flow" in w
                   for w in result.warnings)
        # The original source is never modified by the fallback.
        assert (p["source"] / "calc.py").read_text(encoding="utf-8") == (
            "def add(a, b):\n    return a - b\n\n"
            "def sub(a, b):\n    return a + b\n")
        # Phase 8: discovered repair targets are exposed on the result.
        by_name = {t.qualified_name: t for t in result.targets}
        assert set(by_name) == {"calc.add", "calc.sub"}
        assert by_name["calc.add"].test_functions == ["test_add_returns_sum"]
        assert by_name["calc.add"].categories == ["assertion"]
        assert by_name["calc.add"].confidence == 0.9
        assert by_name["calc.sub"].confidence == 0.8


class TestBatchApprovalFlow:
    def _batch_result(self, workspace, pid, stale_second=False):
        from app.models.repair import RepairResult

        from app.services import project_ingestion as ingestion
        from app.services.repair import RepairCandidate

        src = workspace / pid / "source"
        src.mkdir(parents=True, exist_ok=True)
        (src / "calc.py").write_text(
            "def add(a, b):\n    return a - b\n\n"
            "def sub(a, b):\n    return a + b\n", encoding="utf-8")
        gt = workspace / pid / "generated_tests"
        gt.mkdir(parents=True, exist_ok=True)
        (gt / "test_calc.py").write_text(
            "def test_x():\n    assert True\n", encoding="utf-8")
        from app.models.project import ProjectMeta
        from datetime import datetime, timezone

        meta = ProjectMeta(
            project_id=pid, name=pid, origin="upload",
            created_at=datetime.now(timezone.utc))
        meta_path = workspace / pid / ".meta" / "meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
        c1 = RepairCandidate(
            candidate_id="c1", file_path="calc.py",
            source_location="L2", operation="replace",
            before="return a - b", after="return a + b",
            target_function="add")
        before2 = "return a + b"
        c2 = RepairCandidate(
            candidate_id="c2", file_path="calc.py",
            source_location="L5", operation="replace",
            before=before2, after="return a - b",
            target_function="sub")
        result = RepairResult(
            project_id=pid,
            status=repair_service.REPAIR_VALIDATED_PENDING_APPROVAL,
            selected_candidate=c1,
            selected_batch=[c1, c2],
            approval_state="pending",
            application_state="not_applied",
            baseline_statuses={"t_add": "failed", "t_sub": "failed"},
            target_test_functions=["t_add", "t_sub"],
            created_at=datetime.now(timezone.utc),
        )
        ingestion.save_repair(workspace, result.model_dump_json())
        if stale_second:
            (src / "calc.py").write_text(
                "def add(a, b):\n    return a - b\n\n"
                "def sub(a, b):\n    return a + b  # touched\n",
                encoding="utf-8")

    def _passing_exec(self):
        from app.models.execution import (
            ExecutionSummary, TestExecutionResult, TestFileResult)

        lines = "t.py::t_add PASSED\nt.py::t_sub PASSED"
        return TestExecutionResult(
            project_id="p", overall_status="passed", exit_code=0,
            stdout=lines, stderr="",
            summary=ExecutionSummary(
                total_files=1, total_test_functions=2, passed=2,
                failed=0, errors=0),
            file_results=[TestFileResult(
                file_path="t.py", status="passed")])

    def test_batch_approval_applies_all_atomically(self, tmp_path):
        from unittest.mock import patch

        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._batch_result(workspace, "proj")
        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()):
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "applied"
        text = (workspace / "proj" / "source" / "calc.py").read_text(
            encoding="utf-8")
        assert "return a + b" in text.split("def sub")[0]
        assert "return a - b" in text.split("def sub")[1]

    def test_batch_approval_rejects_when_member_stale(self, tmp_path):
        from unittest.mock import patch

        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._batch_result(workspace, "proj", stale_second=True)
        with patch("app.execution.runner.execute_tests") as mock:
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "rejected"
        assert not mock.called
        text = (workspace / "proj" / "source" / "calc.py").read_text(
            encoding="utf-8")
        assert "return a - b" in text.split("def sub")[0]
        assert "touched" in text

    def test_batch_double_apply_rejected(self, tmp_path):
        from unittest.mock import patch

        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._batch_result(workspace, "proj")
        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()):
            first = approve_repair("proj", workspace=workspace)
        assert first.status == "applied"
        with patch("app.execution.runner.execute_tests") as mock:
            second = approve_repair("proj", workspace=workspace)
        assert second.status == "rejected"
        assert not mock.called

    def _two_file_batch_result(self, workspace, pid):
        """Persist a validated batch whose two members patch two DIFFERENT
        files, so batch application needs two separate file writes."""
        from app.models.project import ProjectMeta
        from app.models.repair import RepairResult
        from app.services import project_ingestion as ingestion
        from app.services.repair import RepairCandidate

        src = workspace / pid / "source"
        src.mkdir(parents=True, exist_ok=True)
        (src / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        (src / "util.py").write_text("def sub(a, b):\n    return a + b\n", encoding="utf-8")
        gt = workspace / pid / "generated_tests"
        gt.mkdir(parents=True, exist_ok=True)
        (gt / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
        meta = ProjectMeta(project_id=pid, name=pid, origin="upload",
                           created_at=_now())
        meta_path = workspace / pid / ".meta" / "meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
        c1 = RepairCandidate(
            candidate_id="c1", file_path="calc.py", source_location="L2",
            operation="replace", before="return a - b", after="return a + b",
            target_function="add")
        c2 = RepairCandidate(
            candidate_id="c2", file_path="util.py", source_location="L2",
            operation="replace", before="return a + b", after="return a - b",
            target_function="sub")
        result = RepairResult(
            project_id=pid,
            status=repair_service.REPAIR_VALIDATED_PENDING_APPROVAL,
            selected_candidate=c1,
            selected_batch=[c1, c2],
            approval_state="pending",
            application_state="not_applied",
            baseline_statuses={"t_add": "failed", "t_sub": "failed"},
            target_test_functions=["t_add", "t_sub"],
            created_at=_now(),
        )
        ingestion.save_repair(workspace, result.model_dump_json())

    def test_batch_staging_failure_leaves_every_source_file_untouched(self, tmp_path):
        from unittest.mock import patch

        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._two_file_batch_result(workspace, "proj")
        real_write_text = Path.write_text

        def flaky_write_text(self, *args, **kwargs):
            if self.name == "util.py.tmp":
                raise OSError("simulated staging write failure")
            return real_write_text(self, *args, **kwargs)

        with patch.object(Path, "write_text", flaky_write_text), \
             patch("app.execution.runner.execute_tests") as mock:
            approved = approve_repair("proj", workspace=workspace)
        # A write failure while preparing any patch must leave ALL source
        # files untouched (the failure happens before the first replace).
        assert approved.status == "failed"
        assert approved.application_state == "not_applied"
        assert not mock.called
        assert (workspace / "proj" / "source" / "calc.py").read_text(encoding="utf-8") == \
            "def add(a, b):\n    return a - b\n"
        assert (workspace / "proj" / "source" / "util.py").read_text(encoding="utf-8") == \
            "def sub(a, b):\n    return a + b\n"
        assert list((workspace / "proj" / "source").glob("*.tmp")) == []

    def test_batch_replace_failure_reports_partial_application_explicitly(self, tmp_path):
        from unittest.mock import patch

        from app.services import repair as rep

        workspace = tmp_path / "ws"
        workspace.mkdir()
        self._two_file_batch_result(workspace, "proj")
        real_replace = rep.os.replace

        def flaky_replace(src, dst):
            if Path(dst).name == "util.py":
                raise OSError("simulated replace failure")
            return real_replace(src, dst)

        with patch("app.services.repair.os.replace", flaky_replace), \
             patch("app.execution.runner.execute_tests") as mock:
            approved = approve_repair("proj", workspace=workspace)
        assert approved.status == "failed"
        assert approved.application_state == "not_applied"
        assert not mock.called
        # File one was replaced, file two was not: the failure must say so
        # explicitly (never silently claim a full application) and clean up
        # any staged leftovers.
        assert (workspace / "proj" / "source" / "calc.py").read_text(encoding="utf-8") == \
            "def add(a, b):\n    return a + b\n"
        assert (workspace / "proj" / "source" / "util.py").read_text(encoding="utf-8") == \
            "def sub(a, b):\n    return a + b\n"
        assert any("PARTIALLY" in r and "calc.py" in r for r in approved.reasons)
        assert list((workspace / "proj" / "source").glob("*.tmp")) == []

class TestBatchTimeout:
    def test_batch_timeout_refused(self, tmp_path):
        from app.models.execution import (
            ExecutionSummary, TestExecutionResult, TestFileResult)
        from unittest.mock import patch

        from app.services import repair as rep

        src = tmp_path / "source"
        src.mkdir()
        (src / "calc.py").write_text(
            "def add(a, b):\n    return a - b\n", encoding="utf-8")
        gt = tmp_path / "gen"
        gt.mkdir()
        cand = rep.RepairCandidate(
            candidate_id="c1", file_path="calc.py",
            source_location="L2", operation="replace",
            before="return a - b", after="return a + b",
            target_function="add")

        def fake_timeout(*, test_dir, project_id, source_root,
                         container_tag=None):
            return TestExecutionResult(
                project_id=project_id, overall_status="timeout", exit_code=-1,
                stdout="", stderr="", duration_seconds=0.0,
                summary=ExecutionSummary(
                    total_files=0, total_test_functions=0, passed=0,
                    failed=0, errors=0),
                file_results=[])

        with patch.object(rep, "_validated_exec", side_effect=fake_timeout):
            ok, attempt, detail = rep.validate_repair_batch(
                [cand], target_tests={"add": {"t_add"}},
                cand_to_fn={"c1": TestBatchApproval._fn("add", 1, 2)},
                baseline_statuses={"t_add": "failed"},
                source_dir=src, generated_test_dir=gt, project_id="p",
                attempt_no=1)
        assert ok is False
        assert attempt.validation_status == "failed"


class TestRepairTransactionRecovery:
    """Phase 5G: durable transaction journal + crash reconciliation.

    Crash states are simulated deterministically: either by raising
    ``SystemExit`` (a BaseException, i.e. a hard kill the service's
    ``except Exception`` never swallows) from a controlled ``os.replace``
    wrapper during the real apply flow, or by constructing the exact on-disk
    state an interrupted run leaves behind. No timing sleeps anywhere.
    """

    SRC_CALC = "def add(a, b):\n    return a - b\n"
    SRC_UTIL = "def sub(a, b):\n    return a + b\n"
    NEW_CALC = "def add(a, b):\n    return a + b\n"
    NEW_UTIL = "def sub(a, b):\n    return a - b\n"
    TOUCHED_UTIL = "def sub(a, b):\n    return a + b  # touched\n"

    def _project(self, workspace: Path, pid: str = "proj") -> Path:
        from app.models.project import ProjectMeta
        from app.models.repair import RepairResult
        from app.services import project_ingestion as ingestion
        from app.services.repair import RepairCandidate

        src = workspace / pid / "source"
        src.mkdir(parents=True, exist_ok=True)
        (src / "calc.py").write_text(self.SRC_CALC, encoding="utf-8")
        (src / "util.py").write_text(self.SRC_UTIL, encoding="utf-8")
        gt = workspace / pid / "generated_tests"
        gt.mkdir(parents=True, exist_ok=True)
        (gt / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
        meta = ProjectMeta(project_id=pid, name=pid, origin="upload", created_at=_now())
        meta_path = workspace / pid / ".meta" / "meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
        c1 = RepairCandidate(
            candidate_id="c1", file_path="calc.py", source_location="L2",
            operation="replace", before="return a - b", after="return a + b",
            target_function="add")
        c2 = RepairCandidate(
            candidate_id="c2", file_path="util.py", source_location="L2",
            operation="replace", before="return a + b", after="return a - b",
            target_function="sub")
        result = RepairResult(
            project_id=pid,
            status=repair_service.REPAIR_VALIDATED_PENDING_APPROVAL,
            selected_candidate=c1,
            selected_batch=[c1, c2],
            approval_state="pending",
            application_state="not_applied",
            baseline_statuses={"t_add": "failed", "t_sub": "failed"},
            target_test_functions=["t_add", "t_sub"],
            created_at=_now(),
        )
        ingestion.save_repair(workspace, result.model_dump_json())
        return src

    def _journal(self, workspace: Path, pid: str = "proj", *,
                 candidate_ids=None, files=None, schema_version=None):
        from app.models.repair import (
            REPAIR_TRANSACTION_SCHEMA_VERSION,
            RepairTransaction,
            RepairTransactionFile,
        )
        from app.services import project_ingestion as ingestion

        tx = RepairTransaction(
            schema_version=(
                schema_version if schema_version is not None
                else REPAIR_TRANSACTION_SCHEMA_VERSION),
            project_id=pid,
            candidate_ids=list(candidate_ids or ["c1", "c2"]),
            files=list(files) if files is not None else [
                RepairTransactionFile(
                    rel_path="calc.py", original_content=self.SRC_CALC,
                    replacement_content=self.NEW_CALC, candidate_ids=["c1"]),
                RepairTransactionFile(
                    rel_path="util.py", original_content=self.SRC_UTIL,
                    replacement_content=self.NEW_UTIL, candidate_ids=["c2"]),
            ],
            created_at=_now(),
        )
        ingestion.save_repair_transaction(workspace, tx.model_dump_json())
        return tx

    def _journal_path(self, workspace: Path, pid: str = "proj") -> Path:
        return workspace / pid / ".meta" / "repair_transaction.json"

    def _read_repair(self, workspace: Path, pid: str = "proj"):
        from app.models.repair import RepairResult
        from app.services import project_ingestion as ingestion

        return RepairResult.model_validate_json(ingestion.read_repair(workspace, pid))

    def _passing_exec(self):
        lines = "t.py::t_add PASSED\nt.py::t_sub PASSED"
        return TestExecutionResult(
            project_id="p", overall_status="passed", exit_code=0,
            stdout=lines, stderr="",
            summary=ExecutionSummary(
                total_files=1, total_test_functions=2, passed=2,
                failed=0, errors=0),
            file_results=[TestFileResult(file_path="t.py", status="passed")])

    # --- 1. Crash before the first replacement -----------------------------

    def test_crash_before_first_replacement_recovers_and_completes(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        real_replace = os.replace

        def crash_first_source_replace(s, d):
            if Path(d).name in ("calc.py", "util.py"):
                raise SystemExit("simulated hard kill during replace pass")
            return real_replace(s, d)

        with patch("app.services.repair.os.replace", crash_first_source_replace), \
             patch("app.execution.runner.execute_tests") as mock:
            with pytest.raises(SystemExit):
                approve_repair("proj", workspace=workspace)
        assert not mock.called
        # Journal written before the first replace; no source file touched.
        assert self._journal_path(workspace).is_file()
        assert (src / "calc.py").read_text(encoding="utf-8") == self.SRC_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.SRC_UTIL
        assert self._read_repair(workspace).application_state == "not_applied"

        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock2:
            recovered = approve_repair("proj", workspace=workspace)
        assert recovered.status == "applied"
        assert recovered.application_state == "applied"
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.NEW_UTIL
        assert not self._journal_path(workspace).exists()
        assert mock2.call_count == 1
        assert any("Recovered an interrupted repair application" in r
                   for r in recovered.reasons)

    # --- 2. Crash after the first of multiple replacements -----------------

    def test_crash_after_first_replacement_completes_only_remainder(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        real_replace = os.replace
        source_replaces = {"n": 0}

        def crash_second_source_replace(s, d):
            if Path(d).name in ("calc.py", "util.py"):
                source_replaces["n"] += 1
                if source_replaces["n"] == 2:
                    raise SystemExit("simulated hard kill mid replace pass")
            return real_replace(s, d)

        with patch("app.services.repair.os.replace", crash_second_source_replace), \
             patch("app.execution.runner.execute_tests") as mock:
            with pytest.raises(SystemExit):
                approve_repair("proj", workspace=workspace)
        assert not mock.called
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.SRC_UTIL
        assert self._journal_path(workspace).is_file()

        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock2:
            recovered = approve_repair("proj", workspace=workspace)
        assert recovered.status == "applied"
        # The already-replaced file is never re-applied (a re-apply of c1
        # would fail its 'before' check), the remainder is completed.
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.NEW_UTIL
        assert not self._journal_path(workspace).exists()
        assert mock2.call_count == 1
        assert any("1 file(s) already replaced, 1 file(s) completed now" in r
                   for r in recovered.reasons)

    # --- 3. Crash after all replacements, before the record is saved -------

    def test_crash_after_all_replacements_completes_without_rewriting_source(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        (src / "calc.py").write_text(self.NEW_CALC, encoding="utf-8")
        (src / "util.py").write_text(self.NEW_UTIL, encoding="utf-8")
        self._journal(workspace)
        real_replace = os.replace

        def no_source_rewrites(s, d):
            assert Path(d).name not in ("calc.py", "util.py"), \
                "recovery must not rewrite already-replaced files"
            return real_replace(s, d)

        with patch("app.services.repair.os.replace", no_source_rewrites), \
             patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock:
            recovered = approve_repair("proj", workspace=workspace)
        assert recovered.status == "applied"
        assert recovered.application_state == "applied"
        assert recovered.final_validation.status == "passed"
        assert mock.call_count == 1
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.NEW_UTIL
        assert not self._journal_path(workspace).exists()

    # --- 4. Interrupted final validation (no journal) -----------------------

    @pytest.mark.parametrize("fv_status", ["unavailable", "not_run"])
    def test_interrupted_final_validation_retries_without_reapplying(
        self, fv_status, tmp_path
    ):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        (src / "calc.py").write_text(self.NEW_CALC, encoding="utf-8")
        (src / "util.py").write_text(self.NEW_UTIL, encoding="utf-8")
        from app.services import project_ingestion as ingestion

        repair = self._read_repair(workspace)
        repair.application_state = "applied"
        repair.status = "applied"
        repair.approval_state = "approved"
        repair.final_validation = repair_service.FinalValidation(status=fv_status)
        ingestion.save_repair(workspace, repair.model_dump_json())

        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock:
            retried = approve_repair("proj", workspace=workspace)
        assert retried.status == "applied"
        assert retried.application_state == "applied"
        assert retried.final_validation.status == "passed"
        assert mock.call_count == 1
        # Source untouched by the retry, journal never needed.
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.NEW_UTIL
        assert any("without re-applying" in r for r in retried.reasons)

    def test_applied_with_recorded_outcome_still_rejects_duplicate(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        (src / "calc.py").write_text(self.NEW_CALC, encoding="utf-8")
        (src / "util.py").write_text(self.NEW_UTIL, encoding="utf-8")
        from app.services import project_ingestion as ingestion

        repair = self._read_repair(workspace)
        repair.application_state = "applied"
        repair.status = "applied"
        repair.final_validation = repair_service.FinalValidation(status="passed")
        ingestion.save_repair(workspace, repair.model_dump_json())

        with patch("app.execution.runner.execute_tests") as mock:
            second = approve_repair("proj", workspace=workspace)
        assert second.status == "rejected"
        assert not mock.called
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC

    # --- 6. Third-party edit conflicting with a journal entry ---------------

    def test_conflicting_third_party_edit_fails_closed(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        (src / "calc.py").write_text(self.NEW_CALC, encoding="utf-8")
        (src / "util.py").write_text(self.TOUCHED_UTIL, encoding="utf-8")
        self._journal(workspace)

        with patch("app.execution.runner.execute_tests") as mock:
            refused = approve_repair("proj", workspace=workspace)
        assert refused.status == "failed"
        assert refused.approval_state == "rejected"
        assert not mock.called
        assert any(
            "match neither" in r and "util.py" in r for r in refused.reasons
        )
        # Nothing overwritten: the conflicting edit and the replaced file stand.
        assert (src / "util.py").read_text(encoding="utf-8") == self.TOUCHED_UTIL
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        # The outcome is durably recorded, so the journal is removed.
        assert not self._journal_path(workspace).exists()
        assert self._read_repair(workspace).status == "failed"

    # --- 7. Corrupt or incomplete journal -----------------------------------

    @pytest.mark.parametrize("payload", [
        "{not valid json",
        "{}",
        '{"project_id": "proj", "candidate_ids": ["c1"], "files": [], '
        '"created_at": "2026-01-01T00:00:00+00:00"}',
    ])
    def test_corrupt_or_incomplete_journal_refused_never_touches_source(
        self, payload, tmp_path
    ):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        jp = self._journal_path(workspace)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(payload, encoding="utf-8")

        with patch("app.execution.runner.execute_tests") as mock:
            with pytest.raises(repair_service.RepairEvidenceCorruptError):
                approve_repair("proj", workspace=workspace)
        assert not mock.called
        assert (src / "calc.py").read_text(encoding="utf-8") == self.SRC_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.SRC_UTIL
        # Corrupt evidence is never overwritten or deleted.
        assert jp.read_text(encoding="utf-8") == payload

    # --- 7b. Unsupported journal schema version ------------------------------

    @pytest.mark.parametrize("bad_version", [0, 2])
    def test_unsupported_journal_schema_version_rejected(
        self, bad_version, tmp_path
    ):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        jp = self._journal_path(workspace)
        self._journal(workspace, schema_version=bad_version)

        with patch("app.execution.runner.execute_tests") as mock:
            with pytest.raises(repair_service.RepairEvidenceCorruptError) as exc:
                approve_repair("proj", workspace=workspace)
        assert "schema version" in str(exc.value)
        assert str(bad_version) in str(exc.value)
        assert not mock.called
        assert (src / "calc.py").read_text(encoding="utf-8") == self.SRC_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.SRC_UTIL
        # An unsupported-version journal is preserved for inspection.
        assert jp.is_file()

    # --- 8. Journal path traversal rejection --------------------------------

    def test_journal_path_traversal_rejected(self, tmp_path):
        from app.models.repair import RepairTransactionFile

        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        self._journal(workspace, files=[
            RepairTransactionFile(
                rel_path="../escape.py", original_content=self.SRC_CALC,
                replacement_content=self.NEW_CALC, candidate_ids=["c1"]),
        ])

        with patch("app.execution.runner.execute_tests") as mock:
            with pytest.raises(repair_service.RepairEvidenceCorruptError) as exc:
                approve_repair("proj", workspace=workspace)
        assert "unsafe source path" in str(exc.value)
        assert not mock.called
        assert (src / "calc.py").read_text(encoding="utf-8") == self.SRC_CALC
        # Nothing was written outside (or inside) the source root.
        assert not (workspace / "escape.py").exists()
        assert not (workspace / "proj" / "escape.py").exists()
        assert self._journal_path(workspace).is_file()

    # --- 9. Candidate / transaction identity mismatch -----------------------

    def test_transaction_identity_mismatch_rejected(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        self._journal(workspace, candidate_ids=["someone-else"])

        with patch("app.execution.runner.execute_tests") as mock:
            refused = approve_repair("proj", workspace=workspace)
        assert refused.status == "rejected"
        assert refused.approval_state == "rejected"
        assert any("refusing to reconcile" in r for r in refused.reasons)
        assert not mock.called
        assert (src / "calc.py").read_text(encoding="utf-8") == self.SRC_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.SRC_UTIL
        # Outcome recorded first, journal removed only after persistence.
        assert not self._journal_path(workspace).exists()
        assert self._read_repair(workspace).status == "rejected"

    # --- 10. Journal preserved when outcome persistence fails ----------------

    def test_journal_preserved_when_outcome_persistence_fails(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        (src / "calc.py").write_text(self.NEW_CALC, encoding="utf-8")
        (src / "util.py").write_text(self.NEW_UTIL, encoding="utf-8")
        self._journal(workspace)

        with patch("app.services.project_ingestion.save_repair",
                   side_effect=OSError("simulated disk failure")), \
             patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock:
            with pytest.raises(OSError):
                approve_repair("proj", workspace=workspace)
        assert mock.call_count == 1
        # The outcome could not be persisted: the journal must survive so a
        # later attempt can still reconcile.
        assert self._journal_path(workspace).is_file()
        assert self._read_repair(workspace).application_state == "not_applied"

        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock2:
            recovered = approve_repair("proj", workspace=workspace)
        assert recovered.status == "applied"
        assert not self._journal_path(workspace).exists()
        assert mock2.call_count == 1

    # --- 11 + 14. Recovery failure, retry, and idempotency -------------------

    def test_recovery_completion_failure_reports_partially_and_retries(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        self._journal(workspace)  # crash before first replacement
        real_replace = os.replace

        def fail_util_replace(s, d):
            if Path(d).name == "util.py":
                raise OSError("simulated replace failure during recovery")
            return real_replace(s, d)

        with patch("app.services.repair.os.replace", fail_util_replace), \
             patch("app.execution.runner.execute_tests") as mock:
            failed = approve_repair("proj", workspace=workspace)
        assert failed.status == "failed"
        assert failed.application_state == "not_applied"
        assert not mock.called
        assert any("PARTIALLY" in r and "calc.py" in r for r in failed.reasons)
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.SRC_UTIL
        assert list(src.glob("*.tmp")) == []
        # Recovery is still possible: the journal survived the failure.
        assert self._journal_path(workspace).is_file()

        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock2:
            recovered = approve_repair("proj", workspace=workspace)
        assert recovered.status == "applied"
        assert (src / "util.py").read_text(encoding="utf-8") == self.NEW_UTIL
        assert not self._journal_path(workspace).exists()
        assert mock2.call_count == 1

        # Idempotency: a further retry after success neither re-applies nor
        # re-validates; it is the ordinary duplicate-approval rejection.
        with patch("app.execution.runner.execute_tests") as mock3:
            again = approve_repair("proj", workspace=workspace)
        assert again.status == "rejected"
        assert not mock3.called
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.NEW_UTIL

    # --- 12 + 13. Normal-flow guarantees preserved ---------------------------

    def test_successful_approval_removes_journal_and_blocks_duplicates(self, tmp_path):
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()) as mock:
            first = approve_repair("proj", workspace=workspace)
        assert first.status == "applied"
        assert mock.call_count == 1
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
        assert (src / "util.py").read_text(encoding="utf-8") == self.NEW_UTIL
        assert not self._journal_path(workspace).exists()

        with patch("app.execution.runner.execute_tests") as mock2:
            second = approve_repair("proj", workspace=workspace)
        assert second.status == "rejected"
        assert not mock2.called

    def test_stale_journal_after_committed_success_is_cleaned_idempotently(self, tmp_path):
        """Crash between the final save and journal cleanup: the next approval
        removes the stale journal without re-validating or re-applying."""
        workspace = tmp_path / "ws"
        workspace.mkdir()
        src = self._project(workspace)
        with patch("app.execution.runner.execute_tests",
                   return_value=self._passing_exec()):
            approve_repair("proj", workspace=workspace)
        # Recreate the journal of the (now completed) transaction as if the
        # cleanup after the final save had crashed.
        self._journal(workspace)
        with patch("app.execution.runner.execute_tests") as mock:
            result = approve_repair("proj", workspace=workspace)
        assert not mock.called  # already applied + validated: no re-run
        assert result.status == "applied"
        assert not self._journal_path(workspace).exists()
        assert (src / "calc.py").read_text(encoding="utf-8") == self.NEW_CALC
