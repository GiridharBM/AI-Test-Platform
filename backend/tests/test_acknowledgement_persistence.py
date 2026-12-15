"""P7 durable acknowledgement persistence / restart-recovery tests.

Covers Design 02 §2.2-§2.6 and §4.2/§4.4: the evidence digest and its
persistence, acknowledgement acceptance under the per-project lock, the
approval precondition, stale/replay rejection after evidence changes, corrupt
and unsupported records failing closed, and recovery branches taking
precedence over the acknowledgement gate. Strategy A remains the active
policy; every legacy artifact here carries ``ack_state=not_required`` and must
behave exactly as before.
"""

from datetime import datetime, timezone
import json

import pytest

from app.models.execution import (
    ExecutedTestFile,
    ExecutionSummary,
    TestExecutionResult as ExecutionResult,
    TestFileResult as FileResult,
)
from app.models.project import ProjectMeta
from app.models.repair import (
    ACK_ACKNOWLEDGED,
    ACK_NOT_REQUIRED,
    ACK_REQUIRED,
    APPLICATION_APPLIED,
    APPLICATION_NOT_APPLIED,
    APPROVAL_PENDING,
    FINAL_VALIDATION_NOT_RUN,
    PROVENANCE_ORIGIN_USER,
    REPAIR_APPLIED,
    REPAIR_REJECTED,
    REPAIR_VALIDATED_PENDING_APPROVAL,
    REPAIR_TRANSACTION_SCHEMA_VERSION,
    TRUSTED_POLICY_VERSION,
    VALIDATION_PASSED,
    FinalValidation,
    RepairAttempt,
    RepairCandidate,
    RepairDiagnostic,
    RepairResult,
    RepairTransaction,
    RepairTransactionFile,
)
from app.services import project_ingestion as ingestion
from app.services import pipeline as pipeline_service
from app.models.test_generation import PLATFORM_ORIGIN_AI
from app.services.repair import (
    ACK_REASON_MISMATCH,
    ACK_REASON_NOT_REQUIRED,
    ACK_REASON_NO_PENDING,
    ACK_REASON_REQUIRED,
    FileScopedProvenance,
    RepairAcknowledgementError,
    RepairEvidenceCorruptError,
    _apply_trusted_decision_metadata,
    acknowledge_repair,
    approve_repair,
    compute_validation_digest,
    evaluate_trusted_candidate,
)

PID = "proj"
SRC_CALC = "def add(a, b):\n    return a - b\n"
NEW_CALC = "def add(a, b):\n    return a + b\n"
SRC_UTIL = "def sub(a, b):\n    return a + b\n"
NEW_UTIL = "def sub(a, b):\n    return a - b\n"
CREATED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _candidate(
    cid="c1",
    file_path="calc.py",
    line="L2",
    before="return a - b",
    after="return a + b",
):
    return RepairCandidate(
        candidate_id=cid,
        file_path=file_path,
        source_location=line,
        before=before,
        after=after,
        attempt_number=1,
        target_function="add",
    )


def _attempt(cid="c1", no=1, created=CREATED):
    return RepairAttempt(
        attempt_number=no,
        candidate_id=cid,
        file_path="calc.py",
        source_location="L2",
        before="return a - b",
        after="return a + b",
        validation_status=VALIDATION_PASSED,
        created_at=created,
    )


def _diagnostic(
    path="test_ai_calc.py",
    fn="test_add",
    baseline="passed",
    candidate="failed",
):
    return RepairDiagnostic(
        tests_rel_path=path,
        test_function=fn,
        baseline_status=baseline,
        candidate_status=candidate,
    )


def _pending_result(
    *,
    diagnostics=None,
    evidence=None,
    batch=None,
    policy_version=TRUSTED_POLICY_VERSION,
    created_at=CREATED,
):
    diagnostics = [_diagnostic()] if diagnostics is None else list(diagnostics)
    evidence = (
        [ExecutedTestFile(tests_rel_path="test_ai_calc.py", content_sha256="b" * 64)]
        if evidence is None
        else list(evidence)
    )
    cand = _candidate()
    attempt = _attempt(created=created_at)
    result = RepairResult(
        project_id=PID,
        status=REPAIR_VALIDATED_PENDING_APPROVAL,
        attempts=[attempt],
        selected_candidate=cand,
        selected_batch=list(batch) if batch is not None else [],
        approval_state=APPROVAL_PENDING,
        application_state=APPLICATION_NOT_APPLIED,
        baseline_statuses={},
        target_test_functions=["test_add"],
        policy_version=policy_version,
        diagnostics=diagnostics,
        evidence_files=evidence,
        ack_state=ACK_REQUIRED if diagnostics else ACK_NOT_REQUIRED,
        created_at=CREATED,
    )
    if diagnostics:
        result = result.model_copy(
            update={"required_digest": compute_validation_digest(result)}
        )
    return result


def _acknowledged(result, *, digest=None, at=CREATED):
    return result.model_copy(update={
        "ack_state": ACK_ACKNOWLEDGED,
        "acknowledged_digest": digest or result.required_digest,
        "acknowledged_at": at,
    })


def _save(ws, result):
    ingestion.save_repair(ws, result.model_dump_json())


def _reload(ws):
    return RepairResult.model_validate_json(ingestion.read_repair(ws, PID))


def _project(ws):
    meta = ProjectMeta(
        project_id=PID, name=PID, origin="upload", created_at=CREATED
    )
    meta_path = ws / PID / ".meta" / "meta.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
    src = ws / PID / "source"
    src.mkdir(parents=True, exist_ok=True)
    (src / "calc.py").write_text(SRC_CALC, encoding="utf-8")
    gt = ws / PID / "generated_tests"
    gt.mkdir(parents=True, exist_ok=True)
    (gt / "test_calc.py").write_text(
        "def test_add():\n    assert True\n", encoding="utf-8"
    )
    return src / "calc.py"


def _fake_passing_exec(monkeypatch):
    def fake(test_dir, project_id, *, source_root=None, container_tag=None):
        return ExecutionResult(
            project_id=project_id,
            overall_status="passed",
            exit_code=0,
            stdout="test_calc.py::test_add PASSED\n",
            summary=ExecutionSummary(
                total_files=1, total_test_functions=1, passed=1
            ),
            file_results=[FileResult(file_path="test_calc.py", status="passed")],
        )

    monkeypatch.setattr("app.execution.runner.execute_tests", fake)


# ---------------------------------------------------------------------------
# Digest (Design 02 §2.2)
# ---------------------------------------------------------------------------


def test_digest_is_stable_across_persistence_and_restart(tmp_path):
    ws = tmp_path / "ws"
    result = _pending_result()
    digest = compute_validation_digest(result)
    assert result.required_digest == digest
    _save(ws, result)
    reloaded = _reload(ws)
    assert compute_validation_digest(reloaded) == digest
    assert reloaded.required_digest == digest
    assert reloaded.policy_version == TRUSTED_POLICY_VERSION
    assert reloaded.evidence_files == result.evidence_files


def test_digest_is_order_independent_for_sorted_inputs():
    a = _pending_result(
        diagnostics=[_diagnostic(fn="test_b"), _diagnostic(fn="test_a")],
        evidence=[
            ExecutedTestFile(tests_rel_path="z.py", content_sha256="1" * 64),
            ExecutedTestFile(tests_rel_path="a.py", content_sha256="2" * 64),
        ],
    )
    b = _pending_result(
        diagnostics=[_diagnostic(fn="test_a"), _diagnostic(fn="test_b")],
        evidence=[
            ExecutedTestFile(tests_rel_path="a.py", content_sha256="2" * 64),
            ExecutedTestFile(tests_rel_path="z.py", content_sha256="1" * 64),
        ],
    )
    assert compute_validation_digest(a) == compute_validation_digest(b)


def test_validation_issued_digest_survives_restart_with_all_metadata(tmp_path):
    ws = tmp_path / "ws"
    baseline = {
        ("user_test_calc.py", "test_add"): "failed",
        ("test_ai_calc.py", "test_log"): "passed",
    }
    candidate = {
        ("user_test_calc.py", "test_add"): "passed",
        ("test_ai_calc.py", "test_log"): "failed",
    }
    provenance = FileScopedProvenance(
        by_path={
            "user_test_calc.py": PROVENANCE_ORIGIN_USER,
            "test_ai_calc.py": PLATFORM_ORIGIN_AI,
        },
        content_sha256={
            "user_test_calc.py": "a" * 64,
            "test_ai_calc.py": "b" * 64,
        },
        conflicts=(),
        missing=(),
    )
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    updated = _apply_trusted_decision_metadata(
        _pending_result(diagnostics=[]),
        decision=decision,
        evidence=evidence,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
    )
    assert updated.ack_state == ACK_REQUIRED
    digest = compute_validation_digest(updated)
    assert updated.required_digest == digest
    assert updated.diagnostics

    _save(ws, updated)
    reloaded = _reload(ws)
    assert reloaded.policy_version == TRUSTED_POLICY_VERSION
    assert reloaded.diagnostics == updated.diagnostics
    assert reloaded.evidence_files == updated.evidence_files
    assert reloaded.required_digest == digest
    assert compute_validation_digest(reloaded) == digest


def test_digest_changes_when_any_decision_input_changes():
    base = compute_validation_digest(_pending_result())

    variants = [
        _pending_result(policy_version="trusted-c-2"),
        _pending_result(created_at=datetime(2026, 1, 2, 3, 4, 6, tzinfo=timezone.utc)),
        _pending_result(diagnostics=[_diagnostic(candidate="error")]),
        _pending_result(
            evidence=[
                ExecutedTestFile(
                    tests_rel_path="test_ai_calc.py", content_sha256="c" * 64
                )
            ]
        ),
    ]
    changed_candidate = _pending_result().model_copy(update={
        "selected_candidate": _candidate(after="return a - b + 0")
    })
    variants.append(changed_candidate)
    renamed = _pending_result().model_copy(update={"project_id": "other"})
    variants.append(renamed)

    for variant in variants:
        assert compute_validation_digest(variant) != base


# ---------------------------------------------------------------------------
# Acknowledgement recording + restart
# ---------------------------------------------------------------------------


def test_acknowledge_persists_and_survives_restart(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    source = _project(ws)
    result = _pending_result()
    _save(ws, result)
    digest = result.required_digest

    acknowledged = acknowledge_repair(PID, digest, ws)
    assert acknowledged.ack_state == ACK_ACKNOWLEDGED
    assert acknowledged.acknowledged_digest == digest
    assert acknowledged.required_digest == digest
    assert acknowledged.acknowledged_at is not None

    reloaded = _reload(ws)
    assert reloaded.ack_state == ACK_ACKNOWLEDGED
    assert reloaded.acknowledged_digest == digest
    assert compute_validation_digest(reloaded) == digest

    _fake_passing_exec(monkeypatch)
    applied = approve_repair(PID, ws)
    assert applied.status == REPAIR_APPLIED
    assert source.read_text(encoding="utf-8") == NEW_CALC


def test_acknowledgement_runs_under_the_per_project_lock(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    _save(ws, _pending_result())
    seen: list[str] = []
    original = pipeline_service._project_lock

    def spy(project_id):
        seen.append(project_id)
        return original(project_id)

    monkeypatch.setattr(pipeline_service, "_project_lock", spy)
    acknowledge_repair(PID, _reload(ws).required_digest, ws)
    assert seen == [PID]


def test_idempotent_acknowledgement_preserves_the_record(tmp_path):
    ws = tmp_path / "ws"
    _save(ws, _pending_result())
    first = acknowledge_repair(PID, _reload(ws).required_digest, ws)
    second = acknowledge_repair(PID, first.required_digest, ws)
    assert second.ack_state == ACK_ACKNOWLEDGED
    assert second.acknowledged_digest == first.acknowledged_digest
    assert second.acknowledged_at == first.acknowledged_at
    assert _reload(ws) == second


def test_acknowledgement_not_required_for_legacy_result(tmp_path):
    ws = tmp_path / "ws"
    _save(ws, _pending_result(diagnostics=[]))
    with pytest.raises(RepairAcknowledgementError) as exc:
        acknowledge_repair(PID, "a" * 64, ws)
    assert exc.value.reason == ACK_REASON_NOT_REQUIRED


def test_acknowledgement_without_pending_candidate_refused(tmp_path):
    ws = tmp_path / "ws"
    result = _pending_result().model_copy(update={"status": "failed"})
    _save(ws, result)
    with pytest.raises(RepairAcknowledgementError) as exc:
        acknowledge_repair(PID, result.required_digest, ws)
    assert exc.value.reason == ACK_REASON_NO_PENDING


def test_tampered_digest_refused_and_state_unchanged(tmp_path):
    ws = tmp_path / "ws"
    result = _pending_result()
    _save(ws, result)
    with pytest.raises(RepairAcknowledgementError) as exc:
        acknowledge_repair(PID, "f" * 64, ws)
    assert exc.value.reason == ACK_REASON_MISMATCH
    assert _reload(ws).ack_state == ACK_REQUIRED


# ---------------------------------------------------------------------------
# Approval gate (Design 02 §2.4 step 6)
# ---------------------------------------------------------------------------


def test_approval_refused_without_acknowledgement(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    source = _project(ws)
    result = _pending_result()
    _save(ws, result)
    _fake_passing_exec(monkeypatch)

    with pytest.raises(RepairAcknowledgementError) as exc:
        approve_repair(PID, ws)
    assert exc.value.reason == ACK_REASON_REQUIRED
    assert source.read_text(encoding="utf-8") == SRC_CALC
    assert _reload(ws).status == REPAIR_VALIDATED_PENDING_APPROVAL


def test_stale_acknowledgement_after_evidence_change_refused(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    source = _project(ws)
    _save(ws, _acknowledged(_pending_result()))
    old_digest = _reload(ws).acknowledged_digest

    result = _reload(ws)
    changed = result.model_copy(update={
        "evidence_files": [
            ExecutedTestFile(
                tests_rel_path="test_ai_calc.py", content_sha256="d" * 64
            )
        ]
    })
    _save(ws, changed)
    _fake_passing_exec(monkeypatch)

    with pytest.raises(RepairAcknowledgementError) as exc:
        approve_repair(PID, ws)
    assert exc.value.reason == ACK_REASON_MISMATCH
    with pytest.raises(RepairAcknowledgementError) as exc:
        acknowledge_repair(PID, old_digest, ws)
    assert exc.value.reason == ACK_REASON_MISMATCH
    assert source.read_text(encoding="utf-8") == SRC_CALC


def test_revalidation_issues_new_digest_and_replay_is_refused(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    _project(ws)
    _save(ws, _acknowledged(_pending_result()))
    stale_digest = _reload(ws).acknowledged_digest

    new_attempt = _attempt(no=2, created=datetime(2026, 1, 3, tzinfo=timezone.utc))
    revalidated = _pending_result(
        created_at=datetime(2026, 1, 3, tzinfo=timezone.utc)
    ).model_copy(update={"attempts": [_attempt(), new_attempt]})
    revalidated = revalidated.model_copy(
        update={"required_digest": compute_validation_digest(revalidated)}
    )
    _save(ws, revalidated)
    new_digest = revalidated.required_digest
    assert new_digest != stale_digest

    _fake_passing_exec(monkeypatch)
    with pytest.raises(RepairAcknowledgementError) as exc:
        approve_repair(PID, ws)
    assert exc.value.reason == ACK_REASON_REQUIRED
    with pytest.raises(RepairAcknowledgementError) as exc:
        acknowledge_repair(PID, stale_digest, ws)
    assert exc.value.reason == ACK_REASON_MISMATCH

    acknowledged = acknowledge_repair(PID, new_digest, ws)
    assert acknowledged.ack_state == ACK_ACKNOWLEDGED
    applied = approve_repair(PID, ws)
    assert applied.status == REPAIR_APPLIED


def test_acknowledgement_does_not_override_source_change_rejection(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    source = _project(ws)
    _save(ws, _acknowledged(_pending_result()))
    source.write_text("def add(a, b):\n    return 0\n", encoding="utf-8")
    _fake_passing_exec(monkeypatch)

    result = approve_repair(PID, ws)
    assert result.status == REPAIR_REJECTED
    assert source.read_text(encoding="utf-8") == "def add(a, b):\n    return 0\n"


# ---------------------------------------------------------------------------
# Corrupt / unsupported / inconsistent records fail closed
# ---------------------------------------------------------------------------


def _corrupt_payloads():
    required = _pending_result()
    acknowledged = _acknowledged(_pending_result())
    data = {
        "unknown_state": required.model_copy(update={"ack_state": "stale"}),
        "acknowledged_no_digest": acknowledged.model_copy(
            update={"acknowledged_digest": ""}
        ),
        "acknowledged_no_timestamp": acknowledged.model_copy(
            update={"acknowledged_at": None}
        ),
        "required_with_ack_data": required.model_copy(
            update={
                "acknowledged_digest": required.required_digest,
                "acknowledged_at": CREATED,
            }
        ),
        "not_required_with_ack_data": _pending_result(diagnostics=[]).model_copy(
            update={"required_digest": "a" * 64}
        ),
        "unsupported_policy": required.model_copy(
            update={"policy_version": "trusted-c-999"}
        ),
    }
    return data


@pytest.mark.parametrize("case", sorted(_corrupt_payloads()))
def test_inconsistent_acknowledgement_records_fail_closed(case, tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    _project(ws)
    _save(ws, _corrupt_payloads()[case])
    _fake_passing_exec(monkeypatch)

    with pytest.raises(RepairEvidenceCorruptError):
        acknowledge_repair(PID, "a" * 64, ws)
    with pytest.raises(RepairEvidenceCorruptError):
        approve_repair(PID, ws)


def test_corrupt_repair_json_fails_closed(tmp_path):
    ws = tmp_path / "ws"
    path = ws / PID / ".meta" / "repair.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(RepairEvidenceCorruptError):
        acknowledge_repair(PID, "a" * 64, ws)


# ---------------------------------------------------------------------------
# Recovery precedence (Design 02 §4.2/§4.4)
# ---------------------------------------------------------------------------


def _recovery_project(ws):
    src = ws / PID / "source"
    src.mkdir(parents=True, exist_ok=True)
    (src / "calc.py").write_text(SRC_CALC, encoding="utf-8")
    (src / "util.py").write_text(SRC_UTIL, encoding="utf-8")
    gt = ws / PID / "generated_tests"
    gt.mkdir(parents=True, exist_ok=True)
    (gt / "test_x.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    meta = ProjectMeta(project_id=PID, name=PID, origin="upload", created_at=CREATED)
    meta_path = ws / PID / ".meta" / "meta.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(meta.model_dump_json(), encoding="utf-8")
    c1 = _candidate()
    c2 = _candidate(
        cid="c2", file_path="util.py", line="L2",
        before="return a + b", after="return a - b",
    )
    result = RepairResult(
        project_id=PID,
        status=REPAIR_VALIDATED_PENDING_APPROVAL,
        attempts=[_attempt(), _attempt(cid="c2")],
        selected_candidate=c1,
        selected_batch=[c1, c2],
        approval_state=APPROVAL_PENDING,
        application_state=APPLICATION_NOT_APPLIED,
        baseline_statuses={},
        target_test_functions=["t_add", "t_sub"],
        policy_version=TRUSTED_POLICY_VERSION,
        diagnostics=[_diagnostic()],
        evidence_files=[
            ExecutedTestFile(tests_rel_path="test_x.py", content_sha256="e" * 64)
        ],
        ack_state=ACK_REQUIRED,
        created_at=CREATED,
    )
    result = result.model_copy(
        update={"required_digest": compute_validation_digest(result)}
    )
    _save(ws, result)
    transaction = RepairTransaction(
        schema_version=REPAIR_TRANSACTION_SCHEMA_VERSION,
        project_id=PID,
        candidate_ids=["c1", "c2"],
        files=[
            RepairTransactionFile(
                rel_path="calc.py",
                original_content=SRC_CALC,
                replacement_content=NEW_CALC,
                candidate_ids=["c1"],
            ),
            RepairTransactionFile(
                rel_path="util.py",
                original_content=SRC_UTIL,
                replacement_content=NEW_UTIL,
                candidate_ids=["c2"],
            ),
        ],
        created_at=CREATED,
    )
    ingestion.save_repair_transaction(ws, transaction.model_dump_json())
    return src


def test_interrupted_application_recovery_precedes_ack_gate(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    src = _recovery_project(ws)
    _fake_passing_exec(monkeypatch)

    result = approve_repair(PID, ws)
    assert result.status == REPAIR_APPLIED
    assert (src / "calc.py").read_text(encoding="utf-8") == NEW_CALC
    assert (src / "util.py").read_text(encoding="utf-8") == NEW_UTIL
    assert ingestion.read_repair_transaction(ws, PID) is None


def test_interrupted_final_validation_recovery_precedes_ack_gate(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    source = _project(ws)
    source.write_text(NEW_CALC, encoding="utf-8")
    result = _pending_result().model_copy(update={
        "application_state": APPLICATION_APPLIED,
        "final_validation": FinalValidation(status=FINAL_VALIDATION_NOT_RUN),
    })
    _save(ws, result)
    _fake_passing_exec(monkeypatch)

    recovered = approve_repair(PID, ws)
    assert recovered.status == REPAIR_APPLIED
    assert recovered.final_validation.status == "passed"
    assert source.read_text(encoding="utf-8") == NEW_CALC


# ---------------------------------------------------------------------------
# Backward compatibility
# ---------------------------------------------------------------------------


def test_legacy_artifact_approval_is_unchanged(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    source = _project(ws)
    legacy = RepairResult(
        project_id=PID,
        status=REPAIR_VALIDATED_PENDING_APPROVAL,
        attempts=[_attempt()],
        selected_candidate=_candidate(),
        approval_state=APPROVAL_PENDING,
        application_state=APPLICATION_NOT_APPLIED,
        baseline_statuses={},
        created_at=CREATED,
    )
    assert legacy.ack_state == ACK_NOT_REQUIRED
    assert legacy.policy_version == ""
    _save(ws, legacy)
    _fake_passing_exec(monkeypatch)

    applied = approve_repair(PID, ws)
    assert applied.status == REPAIR_APPLIED
    assert source.read_text(encoding="utf-8") == NEW_CALC
