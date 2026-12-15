"""P8 feature-enablement gate tests (Design 02).

Covers the ``ATP_REPAIR_TRUSTED_POLICY`` gate: Strategy A remains the
byte-identical default when the flag is off (no provenance reads, no policy
metadata), Strategy C can only ever accept strictly more candidates when
explicitly enabled, recorded generated-test diagnostics require an explicit
acknowledgement, and every approval path (standalone + pipeline) refuses
with a 409 until the acknowledgement is recorded.
"""

import hashlib
import inspect
import json
import sys
from datetime import datetime, timezone

import pytest

from app.core import config
from app.models.codemap import CodeMap, SourceFunction, SourceModule
from app.models.diagnosis import (
    DiagnosisFinding,
    DiagnosisResult,
    DiagnosisSummary,
    SourceLocation,
)
from app.models.execution import (
    ExecutionSummary,
    ExecutedTestFile,
    STATUS_FAILED,
    STATUS_PASSED,
    TestExecutionResult,
    TestFileResult,
    TestFunctionResult,
)
from app.models.project import ProjectMeta
from app.models.pipeline import (
    GATE_APPROVAL,
    GATE_REPAIR,
    PIPELINE_WAITING_APPROVAL,
    PIPELINE_WAITING_USER,
    PipelineState,
    StageRecord,
)
from app.models.repair import (
    ACK_ACKNOWLEDGED,
    ACK_NOT_REQUIRED,
    ACK_REQUIRED,
    APPLICATION_APPLIED,
    APPROVAL_REJECTED,
    FINAL_VALIDATION_FAILED,
    FINAL_VALIDATION_PASSED,
    REPAIR_APPLIED,
    REPAIR_FAILED,
    REPAIR_REJECTED,
    REPAIR_VALIDATED_PENDING_APPROVAL,
    TRUSTED_DECISION_ACCEPT,
    TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS,
    TRUSTED_POLICY_VERSION,
    RepairResult,
)
from app.models.retest import (
    ReTestComparison,
    ReTestResult,
    ReTestSelection,
    ReTestSummary,
    VERDICT_STILL_FAILING,
)
from app.models.test_generation import (
    ASSET_ORIGIN_USER,
    PLATFORM_ORIGIN_DETERMINISTIC,
    compute_asset_id,
)
from app.services import pipeline as pl
from app.services import project_ingestion as ingestion
from app.services import repair as repair_service
from app.services.repair import (
    ACK_REASON_NO_PENDING,
    ACK_REASON_REQUIRED,
    RepairAcknowledgementError,
    acknowledge_repair,
    approve_repair,
    ensure_approval_acknowledgement,
    repair_from_artifacts,
)

PID = "proj"
USER_FILE = "user_test_calc.py"
AI_FILE = "test_ai_calc.py"
USER_SOURCE = "test_user_calc.py"
BROKEN_LINE = "    return a - b"
FIXED_LINE = "    return a + b"
SRC_TEXT = f"def add(a, b):\n{BROKEN_LINE}\n"
AI_TEXT = "def test_log():\n    assert True\n"


def _now():
    return datetime.now(timezone.utc)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _user_text(keepalive: bool = False) -> str:
    text = (
        "from calc import add\n\n\n"
        "def test_add():\n"
        "    assert add(2, 3) == 5\n"
    )
    if keepalive:
        text += "\n\ndef test_keepalive():\n    assert add(1, 1) == 2\n"
    return text


def _diag(pid: str = PID) -> DiagnosisResult:
    return DiagnosisResult(
        project_id=pid,
        created_at=_now(),
        overall_status="failures_diagnosed",
        summary=DiagnosisSummary(total_findings=1),
        findings=[
            DiagnosisFinding(
                finding_id="f-add",
                test_file=USER_FILE,
                test_function="test_add",
                status="failed",
                failure_signature="assertion",
                category="assertion",
                linked_locations=[
                    SourceLocation(
                        source_file="calc.py",
                        line_start=2,
                        line_end=2,
                        qualified_name="calc.add",
                        confidence=0.7,
                    )
                ],
            )
        ],
    )


def _codemap(pid: str = PID) -> CodeMap:
    return CodeMap(
        project_id=pid,
        created_at=_now(),
        source_modules=[
            SourceModule(
                path="calc.py",
                language="python",
                functions=[
                    SourceFunction(
                        name="add",
                        qualified_name="calc.add",
                        file_path="calc.py",
                        line_start=1,
                        line_end=2,
                        args=["a", "b"],
                    )
                ],
            )
        ],
    )


def _retest(pid: str = PID) -> ReTestResult:
    summary = ReTestSummary()
    summary.executed = 1
    summary.still_failing = 1
    return ReTestResult(
        project_id=pid,
        status="still_failing",
        diagnosis_id="diag1",
        selected_tests=[ReTestSelection(test_file=USER_FILE, test_function="test_add")],
        comparisons=[
            ReTestComparison(
                test_file=USER_FILE,
                test_function="test_add",
                baseline_status="failed",
                retest_status="failed",
                verdict=VERDICT_STILL_FAILING,
            )
        ],
        summary=summary,
        created_at=_now(),
    )


def _exec_from(rows: dict[tuple[str, str], str], hashes: dict[str, str],
               project_id: str = PID) -> TestExecutionResult:
    file_results = []
    for path in sorted({p for p, _ in rows}):
        funcs = [
            TestFunctionResult(test_function=f, status=s)
            for (p, f), s in rows.items()
            if p == path
        ]
        status = STATUS_PASSED if all(f.status == STATUS_PASSED for f in funcs) else STATUS_FAILED
        file_results.append(
            TestFileResult(file_path=path, status=status, test_functions=funcs)
        )
    passed = sum(1 for s in rows.values() if s == STATUS_PASSED)
    failed = len(rows) - passed
    stdout = "\n".join(
        f"test_suite.py::{func} {status.upper()}"
        for (_path, func), status in rows.items()
    ) + "\n"
    return TestExecutionResult(
        project_id=project_id,
        overall_status=STATUS_PASSED if failed == 0 else STATUS_FAILED,
        exit_code=0 if failed == 0 else 1,
        run_id="run-1",
        stdout=stdout,
        summary=ExecutionSummary(
            total_files=len(file_results),
            total_test_functions=len(rows),
            passed=passed,
            failed=failed,
        ),
        file_results=file_results,
        executed_files=[
            ExecutedTestFile(tests_rel_path=p, content_sha256=h)
            for p, h in sorted(hashes.items())
        ],
    )


def _fake_exec(scenario: str, hashes: dict[str, str]):
    """Deterministic pytest replacement keyed off the candidate source text.

    generated_regression: the platform-generated test passes at baseline and
    regressess once the candidate fix is applied (row-30 diagnostics).
    trusted_regression: a *user* test regresses (must reject outright).
    clean: only the target test transitions failed -> passed.
    """

    def fake(test_dir, project_id, *, source_root=None, container_tag=None):
        fixed = FIXED_LINE in (source_root / "calc.py").read_text(encoding="utf-8")
        if scenario == "generated_regression":
            rows = {
                (USER_FILE, "test_add"): STATUS_PASSED if fixed else STATUS_FAILED,
                (AI_FILE, "test_log"): STATUS_FAILED if fixed else STATUS_PASSED,
            }
        elif scenario == "trusted_regression":
            rows = {
                (USER_FILE, "test_add"): STATUS_PASSED if fixed else STATUS_FAILED,
                (USER_FILE, "test_keepalive"): STATUS_FAILED if fixed else STATUS_PASSED,
            }
        else:
            rows = {(USER_FILE, "test_add"): STATUS_PASSED if fixed else STATUS_FAILED}
        return _exec_from(rows, hashes, project_id)

    return fake


def _generation_payload(pid: str, user_text: str, scenarios: str) -> dict:
    files = []
    ledger = []
    if scenarios != "clean":
        files.append(
            {
                "file_path": AI_FILE,
                "content": AI_TEXT,
                "origin": PLATFORM_ORIGIN_DETERMINISTIC,
            }
        )
        ledger.append(
            {
                "tests_rel_path": AI_FILE,
                "content_sha256": _sha(AI_TEXT),
                "origin": PLATFORM_ORIGIN_DETERMINISTIC,
            }
        )
    return {
        "schema_version": 1,
        "project_id": pid,
        "created_at": _now().isoformat(),
        "files": files,
        "summary": {},
        "warnings": [],
        "merged_user_files": [USER_FILE],
        "merge_map": [
            {
                "merged_name": USER_FILE,
                "source_rel_path": USER_SOURCE,
                "asset_id": compute_asset_id(pid, ASSET_ORIGIN_USER, USER_SOURCE),
                "content_sha256": _sha(user_text),
            }
        ],
        "generation_ledger": ledger,
    }


def _ensure_meta(ws, pid: str) -> None:
    meta_dir = ingestion.project_dir(ws, pid) / ".meta"
    meta_path = meta_dir / "meta.json"
    if meta_path.is_file():
        return
    meta_dir.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(
        ProjectMeta(
            project_id=pid,
            name=pid,
            origin="upload",
            file_count=1,
            created_at=_now(),
        ).model_dump_json(),
        encoding="utf-8",
    )


def _scenario_hashes(user_text: str, scenario: str) -> dict[str, str]:
    hashes = {USER_FILE: _sha(user_text)}
    if scenario != "clean":
        hashes[AI_FILE] = _sha(AI_TEXT)
    return hashes


def _run_repair(monkeypatch, ws, pid, *, scenario="generated_regression",
                provenance=True, flag=False, keepalive=False):
    root = ws / pid
    src = root / "source"
    gt = root / "generated_tests"
    src.mkdir(parents=True, exist_ok=True)
    gt.mkdir(parents=True, exist_ok=True)
    _ensure_meta(ws, pid)
    (src / "calc.py").write_text(SRC_TEXT, encoding="utf-8")
    user_text = _user_text(keepalive=keepalive)
    (gt / USER_FILE).write_text(user_text, encoding="utf-8")
    if scenario != "clean":
        (gt / AI_FILE).write_text(AI_TEXT, encoding="utf-8")
    if provenance:
        ingestion.save_test_generation(
            ws, json.dumps(_generation_payload(pid, user_text, scenario))
        )
    monkeypatch.setattr(config, "REPAIR_TRUSTED_POLICY", flag)
    monkeypatch.setattr(
        "app.execution.runner.execute_tests",
        _fake_exec(scenario, _scenario_hashes(user_text, scenario)),
    )
    result = repair_from_artifacts(
        _diag(pid),
        _codemap(pid),
        None,
        _retest(pid),
        source_dir=src,
        generated_test_dir=gt,
        project_id=pid,
        workspace=ws,
    )
    ingestion.save_repair(ws, result.model_dump_json())
    return result, src


def _read_result(ws, pid) -> RepairResult:
    return RepairResult.model_validate_json(ingestion.read_repair(ws, pid))


def _seed_pipeline(ws, pid, stage=GATE_APPROVAL):
    if stage == GATE_APPROVAL:
        overall = PIPELINE_WAITING_APPROVAL
        actions = ["approve", "reject"]
    else:
        overall = PIPELINE_WAITING_USER
        actions = ["repair", "skip_repair"]
    state = PipelineState(
        project_id=pid,
        pipeline_id="pl-1",
        current_stage=stage,
        overall_status=overall,
        completed_stages=[
            "upload", "profile", "discover", "plan", "generate", "execute",
            "diagnose", "improve", "execute", "diagnose", "retest", "repair",
        ],
        stage_history=[
            StageRecord(
                stage="repair", status="success", result_id="r1",
                start_time=_now(), end_time=_now(),
            ),
        ],
        available_actions=actions,
    )
    ingestion.save_pipeline(ws, state.model_dump_json())
    return state


class TestFlagOffEquivalence:
    def test_flag_off_rejects_generated_regression_without_policy_metadata(
        self, monkeypatch, _workspace
    ):
        result, _src = _run_repair(monkeypatch, _workspace, PID, flag=False)
        assert result.status == REPAIR_FAILED
        assert result.policy_version == ""
        assert result.trusted_decision == ""
        assert result.ack_state == ACK_NOT_REQUIRED
        assert result.required_digest == ""
        assert result.diagnostics == []
        assert any(
            "test_log" in a.failure_reason for a in result.attempts
        ), [a.failure_reason for a in result.attempts]

    def test_flag_off_never_reads_provenance(self, monkeypatch, _workspace):
        def boom(*_args, **_kwargs):
            raise AssertionError("flag-off must not read provenance")

        monkeypatch.setattr(repair_service, "load_file_scoped_provenance", boom)
        result, _src = _run_repair(monkeypatch, _workspace, PID, flag=False)
        assert result.status == REPAIR_FAILED
        assert result.policy_version == ""

    def test_missing_provenance_matches_flag_off_byte_for_byte(
        self, monkeypatch, _workspace
    ):
        result_off, _src = _run_repair(
            monkeypatch, _workspace, PID, provenance=False, flag=False
        )
        result_on, _src = _run_repair(
            monkeypatch, _workspace, PID, provenance=False, flag=True
        )
        fields = ("status", "policy_version", "trusted_decision", "ack_state",
                  "required_digest")
        assert tuple(getattr(result_off, f) for f in fields) == tuple(
            getattr(result_on, f) for f in fields
        )
        assert result_on.status == REPAIR_FAILED
        assert result_on.policy_version == ""


class TestFlagOnAcceptance:
    def test_accept_with_diagnostics_metadata_and_ack_required(
        self, monkeypatch, _workspace
    ):
        result, _src = _run_repair(monkeypatch, _workspace, PID, flag=True)
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.policy_version == TRUSTED_POLICY_VERSION
        assert result.trusted_decision == TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS
        assert result.ack_state == ACK_REQUIRED
        assert len(result.required_digest) == 64
        assert int(result.required_digest, 16) >= 0
        assert [(d.tests_rel_path, d.test_function) for d in result.diagnostics] == [
            (AI_FILE, "test_log")
        ]
        assert (AI_FILE, "test_log") not in {
            (r.tests_rel_path, r.test_function) for r in result.file_scoped_targets
        }
        assert any(
            r.tests_rel_path == USER_FILE for r in result.file_scoped_baseline
        )

    def test_clean_accept_has_no_ack_requirement(self, monkeypatch, _workspace):
        result, _src = _run_repair(
            monkeypatch, _workspace, PID, scenario="clean", flag=True
        )
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.policy_version == TRUSTED_POLICY_VERSION
        assert result.trusted_decision == TRUSTED_DECISION_ACCEPT
        assert result.ack_state == ACK_NOT_REQUIRED
        assert result.required_digest == ""
        state = approve_repair(PID, workspace=_workspace)
        assert state.application_state == APPLICATION_APPLIED
        assert state.final_validation.status == FINAL_VALIDATION_PASSED

    def test_missing_provenance_clean_accept_has_no_policy_metadata(
        self, monkeypatch, _workspace
    ):
        result, _src = _run_repair(
            monkeypatch, _workspace, PID, scenario="clean",
            provenance=False, flag=True,
        )
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert result.policy_version == ""
        assert result.trusted_decision == ""
        assert result.ack_state == ACK_NOT_REQUIRED
        assert result.required_digest == ""

    def test_trusted_regression_rejects_under_flag_on(self, monkeypatch, _workspace):
        result, _src = _run_repair(
            monkeypatch, _workspace, PID, scenario="trusted_regression",
            flag=True, keepalive=True,
        )
        assert result.status == REPAIR_FAILED
        assert result.policy_version == ""
        assert any(
            "trusted_regression" in a.failure_reason
            and "test_keepalive" in a.failure_reason
            for a in result.attempts
        ), [a.failure_reason for a in result.attempts]

    def test_approve_refused_until_acknowledged_then_applies_with_tolerance(
        self, monkeypatch, _workspace
    ):
        result, src = _run_repair(monkeypatch, _workspace, PID, flag=True)
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert BROKEN_LINE in (src / "calc.py").read_text(encoding="utf-8")

        with pytest.raises(RepairAcknowledgementError) as excinfo:
            approve_repair(PID, workspace=_workspace)
        assert excinfo.value.reason == ACK_REASON_REQUIRED
        persisted = _read_result(_workspace, PID)
        assert persisted.status == REPAIR_VALIDATED_PENDING_APPROVAL
        assert persisted.ack_state == ACK_REQUIRED
        assert BROKEN_LINE in (src / "calc.py").read_text(encoding="utf-8")

        acknowledged = acknowledge_repair(
            PID, result.required_digest, workspace=_workspace
        )
        assert acknowledged.ack_state == ACK_ACKNOWLEDGED
        assert acknowledged.required_digest == result.required_digest

        applied = approve_repair(PID, workspace=_workspace)
        assert applied.application_state == APPLICATION_APPLIED
        assert FIXED_LINE in (src / "calc.py").read_text(encoding="utf-8")
        assert applied.final_validation.status == FINAL_VALIDATION_PASSED
        final_exec = TestExecutionResult.model_validate(
            applied.final_validation.execution_result
        )
        assert final_exec.overall_status == STATUS_FAILED
        assert "trusted policy" in applied.final_validation.reason


class TestEnsureApprovalAckPrecedence:
    def test_journal_present_steps_aside(self, monkeypatch, _workspace):
        _run_repair(monkeypatch, _workspace, PID, flag=True)
        ingestion.save_repair_transaction(
            _workspace, json.dumps({"project_id": PID, "recovery": True})
        )
        ensure_approval_acknowledgement(PID, _workspace)

    def test_missing_repair_result_raises_file_not_found(self, _workspace):
        with pytest.raises(FileNotFoundError):
            ensure_approval_acknowledgement(PID, _workspace)


class TestAcknowledgementEndpoints:
    def _accepted_project(self, monkeypatch, _workspace, scenario="generated_regression"):
        pid = ingestion.save_upload(
            [("calc.py", SRC_TEXT.encode("utf-8"))], _workspace
        ).project_id
        result, src = _run_repair(
            monkeypatch, _workspace, pid, scenario=scenario, flag=True
        )
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        return pid, result, src

    def test_ack_requires_explicit_confirmation(self, client, monkeypatch, _workspace):
        pid, result, _src = self._accepted_project(monkeypatch, _workspace)
        resp = client.post(
            f"/api/projects/{pid}/repair/acknowledge",
            json={"digest": result.required_digest, "confirm": False},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"].startswith("acknowledgement_not_confirmed")
        resp = client.post(
            f"/api/projects/{pid}/repair/acknowledge", json={}
        )
        assert resp.status_code == 409

    def test_ack_wrong_digest_409_and_state_unchanged(
        self, client, monkeypatch, _workspace
    ):
        pid, result, _src = self._accepted_project(monkeypatch, _workspace)
        resp = client.post(
            f"/api/projects/{pid}/repair/acknowledge",
            json={"digest": "0" * 64, "confirm": True},
        )
        assert resp.status_code == 409
        assert "ack_digest_mismatch" in resp.json()["detail"]
        assert _read_result(_workspace, pid).ack_state == ACK_REQUIRED

    def test_ack_success_then_approve(self, client, monkeypatch, _workspace):
        pid, result, src = self._accepted_project(monkeypatch, _workspace)
        resp = client.post(
            f"/api/projects/{pid}/repair/approve", json={}
        )
        assert resp.status_code == 409
        assert "acknowledgement_required" in resp.json()["detail"]
        assert BROKEN_LINE in (src / "calc.py").read_text(encoding="utf-8")

        body = {"digest": result.required_digest, "confirm": True}
        ok = client.post(f"/api/projects/{pid}/repair/acknowledge", json=body)
        assert ok.status_code == 200
        assert ok.json()["ack_state"] == ACK_ACKNOWLEDGED
        again = client.post(f"/api/projects/{pid}/repair/acknowledge", json=body)
        assert again.status_code == 200

        applied = client.post(f"/api/projects/{pid}/repair/approve", json={})
        assert applied.status_code == 200
        assert applied.json()["application_state"] == APPLICATION_APPLIED
        assert FIXED_LINE in (src / "calc.py").read_text(encoding="utf-8")

    def test_ack_not_required_409(self, client, monkeypatch, _workspace):
        pid, _result, _src = self._accepted_project(
            monkeypatch, _workspace, scenario="clean"
        )
        resp = client.post(
            f"/api/projects/{pid}/repair/acknowledge",
            json={"digest": "a" * 64, "confirm": True},
        )
        assert resp.status_code == 409
        assert "acknowledgement_not_required" in resp.json()["detail"]

    def test_corrupt_ack_record_409_on_ack_and_approve(
        self, client, monkeypatch, _workspace
    ):
        pid, _result, _src = self._accepted_project(monkeypatch, _workspace)
        record = _read_result(_workspace, pid)
        corrupted = record.model_copy(update={"ack_state": ACK_NOT_REQUIRED})
        ingestion.save_repair(_workspace, corrupted.model_dump_json())

        ack = client.post(
            f"/api/projects/{pid}/repair/acknowledge",
            json={"digest": record.required_digest, "confirm": True},
        )
        assert ack.status_code == 409
        approve = client.post(f"/api/projects/{pid}/repair/approve", json={})
        assert approve.status_code == 409


class TestPipelineAckIntegration:
    def _accepted_pipeline_project(self, monkeypatch, _workspace):
        pid = ingestion.save_upload(
            [("calc.py", SRC_TEXT.encode("utf-8"))], _workspace
        ).project_id
        result, src = _run_repair(monkeypatch, _workspace, pid, flag=True)
        _seed_pipeline(_workspace, pid, GATE_APPROVAL)
        return pid, result, src

    def test_pipeline_approve_before_ack_409_state_unchanged(
        self, client, monkeypatch, _workspace
    ):
        pid, _result, src = self._accepted_pipeline_project(monkeypatch, _workspace)
        before = ingestion.read_pipeline(_workspace, pid)
        resp = client.post(f"/api/projects/{pid}/pipeline/approve")
        assert resp.status_code == 409
        assert "acknowledgement_required" in resp.json()["detail"]
        assert ingestion.read_pipeline(_workspace, pid) == before
        assert BROKEN_LINE in (src / "calc.py").read_text(encoding="utf-8")

    def test_pipeline_ack_wrong_gate_409(self, client, monkeypatch, _workspace):
        pid, result, _src = self._accepted_pipeline_project(monkeypatch, _workspace)
        _seed_pipeline(_workspace, pid, GATE_REPAIR)
        resp = client.post(
            f"/api/projects/{pid}/pipeline/acknowledge",
            json={"digest": result.required_digest, "confirm": True},
        )
        assert resp.status_code == 409

    def test_pipeline_ack_then_approve_applies(
        self, client, monkeypatch, _workspace
    ):
        pid, result, src = self._accepted_pipeline_project(monkeypatch, _workspace)
        monkeypatch.setitem(
            pl._EXEC, "execute",
            lambda ws, project_id: (pl.STAGE_SUCCESS, "exec-2", "stub", []),
        )
        monkeypatch.setitem(
            pl._EXEC, "diagnose",
            lambda ws, project_id: (pl.STAGE_SUCCESS, "diag-2", "stub", []),
        )
        ingestion.save_diagnosis(
            _workspace,
            json.dumps(
                {
                    "project_id": pid,
                    "created_at": _now().isoformat(),
                    "overall_status": pl.DIAGNOSIS_NO_FAILURES,
                }
            ),
        )

        acked = client.post(
            f"/api/projects/{pid}/pipeline/acknowledge",
            json={"digest": result.required_digest, "confirm": True},
        )
        assert acked.status_code == 200
        body = acked.json()
        assert body["current_stage"] == GATE_APPROVAL
        assert body["overall_status"] == PIPELINE_WAITING_APPROVAL

        approved = client.post(f"/api/projects/{pid}/pipeline/approve")
        assert approved.status_code == 200
        state = approved.json()
        assert state["current_stage"] == "completed"
        assert state["stopping_reason"] == "acknowledged_generated_diagnostics"
        assert [h["stage"] for h in state["stage_history"]] == ["repair", "approve"]
        applied = _read_result(_workspace, pid)
        assert applied.application_state == APPLICATION_APPLIED
        assert applied.final_validation.status == FINAL_VALIDATION_PASSED
        assert FIXED_LINE in (src / "calc.py").read_text(encoding="utf-8")


class TestPostApprovalRouting:
    """Recorded, acknowledged diagnostics must not open a repair round.

    Settlement is decided from validated file-scoped provenance + execution
    binding (never bare ids), and any missing/stale/corrupt/colliding evidence
    keeps the failure actionable.
    """

    def _applied(self, monkeypatch, ws, *, scenario="generated_regression", flag=True):
        pid = ingestion.save_upload(
            [("calc.py", SRC_TEXT.encode("utf-8"))], ws
        ).project_id
        result, src = _run_repair(
            monkeypatch, ws, pid, scenario=scenario, flag=flag
        )
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        if result.required_digest:
            acknowledge_repair(pid, result.required_digest, workspace=ws)
        applied = approve_repair(pid, workspace=ws)
        assert applied.application_state == APPLICATION_APPLIED
        assert applied.final_validation.status == FINAL_VALIDATION_PASSED
        return pid, applied, src

    def _routing_state(self, pid: str) -> PipelineState:
        return PipelineState(
            project_id=pid,
            pipeline_id="pl-route",
            current_stage=pl.STAGE_APPROVED,
            overall_status=pl.PIPELINE_RUNNING,
            stage_history=[
                StageRecord(
                    stage="approve", status=pl.STAGE_APPROVED,
                    start_time=_now(), end_time=_now(),
                ),
            ],
        )

    def _artifact(self, ws, pid) -> dict:
        return json.loads(ingestion.read_repair(ws, pid))

    def _rewrite_final_exec(self, ws, pid, mutate) -> RepairResult:
        record = _read_result(ws, pid)
        exec_dict = json.loads(json.dumps(record.final_validation.execution_result))
        mutate(exec_dict)
        updated = record.model_copy(
            update={
                "final_validation": record.final_validation.model_copy(
                    update={"execution_result": exec_dict}
                )
            }
        )
        ingestion.save_repair(ws, updated.model_dump_json())
        return updated

    def test_acknowledged_generated_diagnostic_completes_without_new_round(
        self, monkeypatch, _workspace
    ):
        pid, applied, _src = self._applied(monkeypatch, _workspace)
        artifact = self._artifact(_workspace, pid)

        actionable, tolerated = pl._split_final_validation_failures(artifact)
        assert actionable == ["test_log"], actionable
        assert tolerated == []

        state = self._routing_state(pid)
        nxt = pl._next_action(state, _workspace)
        assert nxt[0] == "complete", nxt
        assert state.current_repair_round == 1
        assert state.stopping_reason == "acknowledged_generated_diagnostics"
        assert state.all_tests_passed is False
        assert state.tolerated_test_failures == ["test_log"]
        assert state.repair_round_history[-1].remaining_failures == []
        assert state.repair_round_history[-1].tolerated_failures == ["test_log"]

    def test_decide_approve_completes_without_extra_round_and_cannot_repeat(
        self, monkeypatch, _workspace
    ):
        pid = ingestion.save_upload(
            [("calc.py", SRC_TEXT.encode("utf-8"))], _workspace
        ).project_id
        result, src = _run_repair(monkeypatch, _workspace, pid, flag=True)
        _seed_pipeline(_workspace, pid, GATE_APPROVAL)
        acknowledge_repair(pid, result.required_digest, workspace=_workspace)

        state = pl.decide_approve(pid, _workspace)
        assert state.current_stage == "completed"
        assert state.overall_status == pl.PIPELINE_COMPLETED
        assert state.stopping_reason == "acknowledged_generated_diagnostics"
        assert [h.stage for h in state.stage_history] == ["repair", "approve"]
        assert FIXED_LINE in (src / "calc.py").read_text(encoding="utf-8")

        with pytest.raises(pl.PipelineGateError):
            pl.decide_approve(pid, _workspace)
        assert FIXED_LINE in (src / "calc.py").read_text(encoding="utf-8")
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, self._artifact(_workspace, pid)
        ) == {"test_log"}

    def test_user_authored_collision_is_never_suppressed(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(monkeypatch, _workspace)

        def add_collision(exec_dict):
            for file_result in exec_dict["file_results"]:
                if file_result["file_path"] == USER_FILE:
                    file_result["status"] = STATUS_FAILED
                    file_result["test_functions"].append(
                        {"test_function": "test_log", "status": STATUS_FAILED}
                    )

        record = self._rewrite_final_exec(_workspace, pid, add_collision)
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == set()

        state = self._routing_state(pid)
        assert pl._next_action(state, _workspace)[0] == "stage"

    def test_missing_provenance_cannot_settle(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(monkeypatch, _workspace)
        (ingestion.project_dir(_workspace, pid) / ".meta" / "test_generation.json").unlink()
        record = _read_result(_workspace, pid)
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == set()
        state = self._routing_state(pid)
        assert pl._next_action(state, _workspace)[0] == "stage"

    def test_tampered_execution_binding_cannot_settle(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(monkeypatch, _workspace)

        def tamper_hash(exec_dict):
            for row in exec_dict["executed_files"]:
                if row["tests_rel_path"] == AI_FILE:
                    row["content_sha256"] = "0" * 64

        record = self._rewrite_final_exec(_workspace, pid, tamper_hash)
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == set()
        state = self._routing_state(pid)
        assert pl._next_action(state, _workspace)[0] == "stage"

    def test_invalidated_acknowledgement_cannot_settle(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(monkeypatch, _workspace)
        record = _read_result(_workspace, pid)

        stale = record.model_copy(update={"acknowledged_digest": "0" * 64})
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, stale.model_dump()
        ) == set()

        invalidated = record.model_copy(update={"ack_state": ACK_REQUIRED})
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, invalidated.model_dump()
        ) == set()

        missing_ack = record.model_copy(
            update={"acknowledged_digest": "", "acknowledged_at": None}
        )
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, missing_ack.model_dump()
        ) == set()

    def test_final_validation_failure_is_never_settled(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(monkeypatch, _workspace)
        record = _read_result(_workspace, pid).model_copy(
            update={
                "final_validation": _read_result(
                    _workspace, pid
                ).final_validation.model_copy(
                    update={"status": FINAL_VALIDATION_FAILED}
                )
            }
        )
        ingestion.save_repair(_workspace, record.model_dump_json())
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, self._artifact(_workspace, pid)
        ) == set()
        state = self._routing_state(pid)
        nxt = pl._next_action(state, _workspace)
        assert nxt[0] == "stop"
        assert "final validation failed" in nxt[2]

    def test_flag_off_artifacts_never_settle(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(
            monkeypatch, _workspace, scenario="clean", flag=False
        )
        record = _read_result(_workspace, pid)
        assert record.policy_version == ""
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == set()

        state = self._routing_state(pid)
        nxt = pl._next_action(state, _workspace)
        assert nxt[0] == "complete"
        assert state.stopping_reason == ""
        assert state.all_tests_passed is True

    def test_flag_off_never_reads_provenance_during_routing(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(
            monkeypatch, _workspace, scenario="clean", flag=False
        )

        def boom(*_args, **_kwargs):
            raise AssertionError("routing must not read provenance for A artifacts")

        monkeypatch.setattr(
            repair_service, "load_bound_file_scoped_provenance", boom
        )
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, self._artifact(_workspace, pid)
        ) == set()

    # --- settlement identity normalization (audit remediation Phase B) ---

    def _applied_custom(self, monkeypatch, ws, rows, *, flag=True):
        """Apply a custom execution-row scenario through the real workflow.

        ``rows(fixed) -> {(tests_rel_path, test_function): status}`` drives
        baseline, candidate, and final validation runs identically; paths may
        carry a pytest class-nodeid suffix (``file.py::Class``).
        """
        pid = ingestion.save_upload(
            [("calc.py", SRC_TEXT.encode("utf-8"))], ws
        ).project_id
        hashes = _scenario_hashes(_user_text(), "generated_regression")

        def make_fake(scenario, _hashes):
            def fake(test_dir, project_id, *, source_root=None, container_tag=None):
                fixed = FIXED_LINE in (
                    source_root / "calc.py"
                ).read_text(encoding="utf-8")
                return _exec_from(dict(rows(fixed)), hashes, project_id)

            return fake

        monkeypatch.setattr(sys.modules[__name__], "_fake_exec", make_fake)
        result, src_dir = _run_repair(monkeypatch, ws, pid, flag=flag)
        assert result.status == REPAIR_VALIDATED_PENDING_APPROVAL
        if result.required_digest:
            acknowledge_repair(pid, result.required_digest, workspace=ws)
        applied = approve_repair(pid, workspace=ws)
        assert applied.application_state == APPLICATION_APPLIED
        assert applied.final_validation.status == FINAL_VALIDATION_PASSED
        return pid, applied, src_dir

    @staticmethod
    def _class_rows(fixed):
        return {
            (USER_FILE, "test_add"): STATUS_PASSED if fixed else STATUS_FAILED,
            (AI_FILE + "::TestPlatform", "test_log"):
                STATUS_FAILED if fixed else STATUS_PASSED,
        }

    def test_class_scoped_diagnostic_settles_without_new_round(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied_custom(
            monkeypatch, _workspace, self._class_rows
        )
        record = _read_result(_workspace, pid)
        assert [
            (d.tests_rel_path, d.test_function) for d in record.diagnostics
        ] == [(AI_FILE, "TestPlatform::test_log")]
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == {"test_log"}

        state = self._routing_state(pid)
        nxt = pl._next_action(state, _workspace)
        assert nxt[0] == "complete", nxt
        assert state.stopping_reason == "acknowledged_generated_diagnostics"
        assert state.tolerated_test_failures == ["test_log"]
        assert state.all_tests_passed is False

    def test_parametrized_diagnostics_settle_each_identity(
        self, monkeypatch, _workspace
    ):
        def rows(fixed):
            return {
                (USER_FILE, "test_add"): STATUS_PASSED if fixed else STATUS_FAILED,
                (AI_FILE, "test_log[case_a]"):
                    STATUS_FAILED if fixed else STATUS_PASSED,
                (AI_FILE, "test_log[case_b]"):
                    STATUS_FAILED if fixed else STATUS_PASSED,
            }

        pid, _applied, _src = self._applied_custom(monkeypatch, _workspace, rows)
        record = _read_result(_workspace, pid)
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == {"test_log[case_a]", "test_log[case_b]"}

        state = self._routing_state(pid)
        nxt = pl._next_action(state, _workspace)
        assert nxt[0] == "complete", nxt
        assert state.tolerated_test_failures == [
            "test_log[case_a]", "test_log[case_b]",
        ]

    def test_unrecorded_parametrized_outcome_blocks_settlement(
        self, monkeypatch, _workspace
    ):
        def rows(fixed):
            return {
                (USER_FILE, "test_add"): STATUS_PASSED if fixed else STATUS_FAILED,
                (AI_FILE, "test_log[case_a]"):
                    STATUS_FAILED if fixed else STATUS_PASSED,
                # Pre-existing unrelated failure of the same generated test
                # function: never a diagnostic, but it shares the bare name.
                (AI_FILE, "test_log[case_c]"): STATUS_FAILED,
            }

        pid, _applied, _src = self._applied_custom(monkeypatch, _workspace, rows)
        record = _read_result(_workspace, pid)
        assert [d.test_function for d in record.diagnostics] == ["test_log[case_a]"]
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == set()

        state = self._routing_state(pid)
        assert pl._next_action(state, _workspace)[0] == "stage"

    def test_class_scoped_user_collision_is_never_suppressed(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied_custom(
            monkeypatch, _workspace, self._class_rows
        )

        def add_collision(exec_dict):
            for file_result in exec_dict["file_results"]:
                if file_result["file_path"] == USER_FILE:
                    file_result["status"] = STATUS_FAILED
                    file_result["test_functions"].append(
                        {"test_function": "TestUser::test_log",
                         "status": STATUS_FAILED}
                    )

        record = self._rewrite_final_exec(_workspace, pid, add_collision)
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == set()

        state = self._routing_state(pid)
        assert pl._next_action(state, _workspace)[0] == "stage"

    def test_class_scoped_tampered_binding_cannot_settle(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied_custom(
            monkeypatch, _workspace, self._class_rows
        )

        def tamper_hash(exec_dict):
            for row in exec_dict["executed_files"]:
                if row["tests_rel_path"] == AI_FILE:
                    row["content_sha256"] = "0" * 64

        record = self._rewrite_final_exec(_workspace, pid, tamper_hash)
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == set()

        state = self._routing_state(pid)
        assert pl._next_action(state, _workspace)[0] == "stage"

    def test_settlement_does_not_require_p1_ingest_manifest(
        self, monkeypatch, _workspace
    ):
        pid, _applied, _src = self._applied(monkeypatch, _workspace)

        def boom(*_args, **_kwargs):
            raise AssertionError(
                "P1 ingest manifest must not gate generated-test trust"
            )

        monkeypatch.setattr(ingestion, "read_ingest_manifest", boom)
        monkeypatch.setattr(ingestion, "verify_manifest_entry", boom)
        record = _read_result(_workspace, pid)
        assert repair_service.settled_acknowledged_diagnostics(
            _workspace, pid, record.model_dump()
        ) == {"test_log"}


class TestSelectionMetadataFailClosed:
    """Selection-time metadata must never be silently dropped (audit Phase A).

    The second §3.2 evaluation (selection attach) is forced to diverge from
    the validation-time decision; the run must fail closed so the affected
    candidate can never be approved without the acknowledgement its recorded
    decision requires.
    """

    def _force_selection_evaluation(self, monkeypatch, second):
        real = repair_service._trusted_policy_decision
        calls = {"selection": 0}

        def wrapper(*args, **kwargs):
            caller = inspect.currentframe().f_back.f_code.co_name
            outcome = real(*args, **kwargs)
            if caller == "_attach_selection_trusted_metadata":
                calls["selection"] += 1
                return second(outcome)
            return outcome

        monkeypatch.setattr(repair_service, "_trusted_policy_decision", wrapper)
        return calls

    def _run_fault(self, monkeypatch, ws, second):
        pid = ingestion.save_upload(
            [("calc.py", SRC_TEXT.encode("utf-8"))], ws
        ).project_id
        calls = self._force_selection_evaluation(monkeypatch, second)
        result, src = _run_repair(monkeypatch, ws, pid, flag=True)
        assert calls["selection"] == 1
        return pid, result, src

    def _assert_failed_closed(self, ws, pid, src, result):
        assert result.status == REPAIR_FAILED
        assert result.approval_state == APPROVAL_REJECTED
        assert any("failing closed" in r for r in result.reasons), result.reasons

        with pytest.raises(RepairAcknowledgementError) as excinfo:
            acknowledge_repair(pid, "0" * 64, workspace=ws)
        assert excinfo.value.reason == ACK_REASON_NO_PENDING

        refused = approve_repair(pid, workspace=ws)
        assert refused.status == REPAIR_REJECTED
        assert refused.application_state != APPLICATION_APPLIED
        assert BROKEN_LINE in (src / "calc.py").read_text(encoding="utf-8")

    def test_selection_re_evaluation_none_fails_closed(
        self, monkeypatch, _workspace
    ):
        pid, result, src = self._run_fault(
            monkeypatch, _workspace, lambda _outcome: None
        )
        self._assert_failed_closed(_workspace, pid, src, result)

    def test_selection_re_evaluation_non_accept_fails_closed(
        self, monkeypatch, _workspace
    ):
        def force_reject(outcome):
            _decision, evidence, binding, bound = outcome
            return (
                repair_service.TrustedDecision(
                    repair_service.TRUSTED_DECISION_REJECT,
                    reason="forced by test",
                ),
                evidence,
                binding,
                bound,
            )

        pid, result, src = self._run_fault(monkeypatch, _workspace, force_reject)
        self._assert_failed_closed(_workspace, pid, src, result)


class TestReleaseReadinessContracts:
    """Documented release-readiness contracts (audit remediation Phase C)."""

    def test_flag_rollback_keeps_recorded_acknowledgement_required(
        self, monkeypatch, _workspace
    ):
        """Recorded-policy contract: a C artifact keeps its ack requirement.

        Turning the flag off must never bypass an outstanding acknowledgement
        on an already-persisted trusted-policy artifact (Design 02 §4.3).
        """
        pid = ingestion.save_upload(
            [("calc.py", SRC_TEXT.encode("utf-8"))], _workspace
        ).project_id
        result, src = _run_repair(monkeypatch, _workspace, pid, flag=True)
        assert result.ack_state == ACK_REQUIRED
        assert result.policy_version == TRUSTED_POLICY_VERSION

        monkeypatch.setattr(config, "REPAIR_TRUSTED_POLICY", False)
        with pytest.raises(RepairAcknowledgementError) as excinfo:
            approve_repair(pid, workspace=_workspace)
        assert excinfo.value.reason == ACK_REASON_REQUIRED
        assert BROKEN_LINE in (src / "calc.py").read_text(encoding="utf-8")

        acknowledge_repair(pid, result.required_digest, workspace=_workspace)
        applied = approve_repair(pid, workspace=_workspace)
        assert applied.status == REPAIR_APPLIED
        assert applied.application_state == APPLICATION_APPLIED
        assert applied.policy_version == TRUSTED_POLICY_VERSION
        assert applied.final_validation.status == FINAL_VALIDATION_PASSED

    def test_criterion_13_decision_equivalence_without_additive_metadata(
        self, monkeypatch, _workspace
    ):
        """Flag-off and unevaluable-C runs must be decision-equivalent.

        Criterion 13 is interpreted as decision equivalence: the additive
        trusted-policy metadata fields (which are absent/empty on both runs
        here) and volatile timestamps are excluded; every pre-existing
        Strategy A field must match exactly.
        """
        additive = {
            "policy_version", "trusted_decision", "trusted_decision_reason",
            "trusted_decision_flags", "file_scoped_baseline",
            "file_scoped_targets", "provenance_summary", "provenance_digest",
            "diagnostics", "ack_state", "required_digest",
            "acknowledged_digest", "acknowledged_at", "execution_run_id",
            "evidence_files",
        }

        def decision_dump(result: RepairResult) -> dict:
            data = result.model_dump()
            for key in additive:
                data.pop(key, None)
            data.pop("created_at", None)
            for attempt in data.get("attempts", []):
                attempt.pop("created_at", None)
                attempt.pop("trusted_decision", None)
            return data

        result_off, _src = _run_repair(
            monkeypatch, _workspace, PID, provenance=False, flag=False
        )
        result_on, _src = _run_repair(
            monkeypatch, _workspace, PID, provenance=False, flag=True
        )
        assert result_off.status == REPAIR_FAILED
        assert result_on.status == REPAIR_FAILED
        assert decision_dump(result_off) == decision_dump(result_on)
