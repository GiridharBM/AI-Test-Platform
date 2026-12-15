"""Docker-gated end-to-end verification of the Strategy C trusted repair path.

Runs the real pipeline (generate -> improve -> retest -> repair -> approval)
with the trusted-policy feature flag enabled for this test only. Every test
execution is a real sandbox run; no execution boundary is stubbed and the
provenance artifacts are the ones the pipeline persists.

Scenario (row 30, ``accept_with_diagnostics``):
``subtract(data, payload)`` adds instead of subtracting. The user contract
test (merged and trusted) must transition failing -> passing after the
name-derived ``+`` -> ``-`` candidate, while the improved generated smoke
call ``subtract("", "")`` passes at baseline and fails on the candidate
(``TypeError``). That generated regression is the recorded diagnostic the
user must acknowledge before approval.
"""

import hashlib
import json
from datetime import datetime, timezone

import pytest

from app.core import config
from app.models.test_generation import (
    GeneratedTestFile,
    GenerationLedgerEntry,
    MergeMapEntry,
    TestGenerationResult,
    compute_asset_id,
)
from app.models.repair import (
    ACK_ACKNOWLEDGED,
    ACK_REQUIRED,
    APPLICATION_APPLIED,
    FINAL_VALIDATION_PASSED,
    REPAIR_APPLIED,
    REPAIR_FAILED,
    REPAIR_VALIDATED_PENDING_APPROVAL,
    TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS,
    TRUSTED_DECISION_REJECT,
    TRUSTED_POLICY_VERSION,
)
from app.services import pipeline as pl
from app.services import project_ingestion as ingestion
from app.services import repair as repair_service

_SOURCE = "def subtract(data, payload):\n    return data + payload\n"
_USER_TEST = (
    "from calc import subtract\n\n"
    "def test_subtract_returns_difference():\n"
    "    assert subtract(5, 3) == 2\n"
)


def _docker_ready() -> bool:
    from app.execution.runner import _docker_available

    return _docker_available(0)


def _upload(ws) -> str:
    return ingestion.save_upload([
        ("demo/calc.py", _SOURCE.encode()),
        ("demo/tests/test_contract.py", _USER_TEST.encode()),
    ], ws).project_id


def _pipeline_stage(ws, pid) -> str:
    return json.loads(ingestion.read_pipeline(ws, pid))["current_stage"]


def _repair_artifact(ws, pid) -> dict:
    return json.loads(ingestion.read_repair(ws, pid))


def test_trusted_policy_default_is_off():
    """Strategy A remains the shipped default; only this test turns C on."""
    assert config.REPAIR_TRUSTED_POLICY is False


def test_refresh_generation_ledger_rebinds_only_changed_platform_files(_workspace):
    pid = "p-refresh"
    gen_dir = _workspace / pid / "generated_tests"
    gen_dir.mkdir(parents=True)
    (gen_dir / "test_mod.py").write_text(
        "def test_mod():\n    pass\n", encoding="utf-8"
    )
    user_content = "def test_user():\n    pass\n"
    (gen_dir / "user_test_x.py").write_text(user_content, encoding="utf-8")
    user_digest = hashlib.sha256(user_content.encode("utf-8")).hexdigest()
    result = TestGenerationResult(
        project_id=pid,
        created_at=datetime.now(timezone.utc),
        files=[GeneratedTestFile(
            file_path="test_mod.py",
            content="def test_mod():\n    raise NotImplementedError()\n",
            origin="platform_deterministic",
        )],
        merged_user_files=["user_test_x.py"],
        merge_map=[MergeMapEntry(
            merged_name="user_test_x.py",
            source_rel_path="tests/test_x.py",
            asset_id=compute_asset_id(pid, "user", "tests/test_x.py"),
            content_sha256=user_digest,
        )],
        generation_ledger=[GenerationLedgerEntry(
            tests_rel_path="test_mod.py",
            content_sha256=hashlib.sha256(b"scaffold-bytes").hexdigest(),
            origin="platform_deterministic",
        )],
    )
    ingestion.save_test_generation(_workspace, result.model_dump_json())

    pl._refresh_generation_ledger(_workspace, pid)

    refreshed = json.loads(ingestion.read_test_generation(_workspace, pid))
    assert refreshed["generation_ledger"][0]["content_sha256"] == hashlib.sha256(
        (gen_dir / "test_mod.py").read_bytes()
    ).hexdigest()
    assert refreshed["merge_map"][0]["content_sha256"] == user_digest


def test_refresh_generation_ledger_leaves_corrupt_artifact_untouched(_workspace):
    pid = "p-corrupt"
    artifact = _workspace / pid / ".meta" / "test_generation.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("{not json", encoding="utf-8")

    pl._refresh_generation_ledger(_workspace, pid)  # must not raise

    assert artifact.read_text(encoding="utf-8") == "{not json"


def test_live_trusted_policy_row30_end_to_end(_workspace, monkeypatch):
    if not _docker_ready():
        pytest.skip("Docker required for the trusted-policy integration path")
    monkeypatch.setattr(config, "REPAIR_TRUSTED_POLICY", True)
    pid = _upload(_workspace)

    state = pl.start_pipeline(pid, _workspace)
    assert state.current_stage == pl.GATE_RETEST, [
        (h.stage, h.status, h.reason) for h in state.stage_history
    ]

    # The improve stage rewrote the generated test after generation: the P3
    # ledger must bind the bytes that will actually execute, otherwise the P6
    # binding downgrades every candidate to Strategy A and row 30 is
    # unreachable (regression for the stale-ledger integration gap).
    generation = json.loads(ingestion.read_test_generation(_workspace, pid))
    assert generation["merged_user_files"] == ["user_test_contract.py"]
    gen_dir = _workspace / pid / "generated_tests"
    for entry in generation["generation_ledger"]:
        actual = hashlib.sha256(
            (gen_dir / entry["tests_rel_path"]).read_bytes()
        ).hexdigest()
        assert entry["content_sha256"] == actual, entry["tests_rel_path"]

    state = pl.decide_retest(pid, _workspace)
    assert state.current_stage == pl.GATE_REPAIR
    state = pl.decide_repair(pid, _workspace)
    assert state.current_stage == pl.GATE_APPROVAL
    assert state.overall_status == pl.PIPELINE_WAITING_APPROVAL
    assert state.available_actions == ["approve", "reject"]

    repair = _repair_artifact(_workspace, pid)
    assert repair["status"] == REPAIR_VALIDATED_PENDING_APPROVAL
    assert repair["policy_version"] == TRUSTED_POLICY_VERSION
    assert repair["trusted_decision"] == TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS
    assert repair["ack_state"] == ACK_REQUIRED
    assert repair["acknowledged_digest"] == ""
    assert len(repair["required_digest"]) == 64
    assert repair["execution_run_id"]
    assert repair["provenance_summary"] == {
        "test_calc.py": "platform_deterministic",
        "user_test_contract.py": "user",
    }
    assert repair["diagnostics"] == [{
        "tests_rel_path": "test_calc.py",
        "test_function": "test_subtract_success",
        "baseline_status": "passed",
        "candidate_status": "failed",
    }]
    assert repair["file_scoped_targets"] == [{
        "tests_rel_path": "user_test_contract.py",
        "test_function": "test_subtract_returns_difference",
    }]
    bound_files = {
        f["tests_rel_path"]: f["content_sha256"]
        for f in repair["evidence_files"]
    }
    for rel, digest in bound_files.items():
        assert hashlib.sha256((gen_dir / rel).read_bytes()).hexdigest() == digest
    attempt = repair["attempts"][0]
    assert attempt["validation_status"] == "passed"
    assert attempt["trusted_decision"] == TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS
    candidate = repair["selected_candidate"]
    assert candidate["file_path"] == "calc.py"
    assert candidate["before"] == "return data + payload"
    assert candidate["after"] == "return data - payload"

    # Approval before acknowledgement is refused server-side and nothing runs.
    with pytest.raises(repair_service.RepairAcknowledgementError) as missing_ack:
        pl.decide_approve(pid, _workspace)
    assert missing_ack.value.reason == repair_service.ACK_REASON_REQUIRED
    assert _pipeline_stage(_workspace, pid) == pl.GATE_APPROVAL
    assert _repair_artifact(_workspace, pid)["application_state"] == "not_applied"

    # Stale/tampered evidence after validation is refused on the recomputed
    # validation digest; restoring the exact evidence makes the gate legal.
    artifact_path = _workspace / pid / ".meta" / "repair.json"
    original = artifact_path.read_text(encoding="utf-8")
    tampered = json.loads(original)
    tampered["selected_candidate"]["after"] = "return data * payload"
    artifact_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(repair_service.RepairAcknowledgementError) as stale:
        pl.decide_approve(pid, _workspace)
    assert stale.value.reason == repair_service.ACK_REASON_MISMATCH
    artifact_path.write_text(original, encoding="utf-8")
    assert _repair_artifact(_workspace, pid)["required_digest"] == repair["required_digest"]

    digest = repair["required_digest"]
    pl.decide_acknowledge(pid, digest, _workspace)
    acknowledged = _repair_artifact(_workspace, pid)
    assert acknowledged["ack_state"] == ACK_ACKNOWLEDGED
    assert acknowledged["acknowledged_digest"] == digest

    state = pl.decide_approve(pid, _workspace)
    assert state.current_stage == "completed"
    assert state.overall_status == pl.PIPELINE_COMPLETED
    # The acknowledged generated diagnostic is settled, never counted as
    # passing and never allowed to open another repair round.
    assert state.current_repair_round == 1
    assert state.repairs_applied == 1
    assert [h.stage for h in state.stage_history].count("repair") == 1
    assert state.stage_history[-1].stage == "approve"
    assert state.tolerated_test_failures.count("test_subtract_success") == 1
    assert state.all_tests_passed is False

    applied = _repair_artifact(_workspace, pid)
    assert applied["status"] == REPAIR_APPLIED
    assert applied["application_state"] == APPLICATION_APPLIED
    assert applied["ack_state"] == ACK_ACKNOWLEDGED
    assert (
        applied["final_validation"]["status"] == FINAL_VALIDATION_PASSED
    ), applied["final_validation"]
    assert "trusted policy" in applied["final_validation"]["reason"]
    assert (
        (ingestion.source_dir(_workspace, pid) / "calc.py").read_text(encoding="utf-8")
        == "def subtract(data, payload):\n    return data - payload\n"
    )
    assert repair_service.settled_acknowledged_diagnostics(
        _workspace, pid, applied
    ) == {"test_subtract_success"}


def test_live_existing_coverage_only_reaches_repair_rejection(_workspace, monkeypatch):
    """The regression-trap fixture has two existing tests and no new specs.
    Its merged suite must execute, reach the repair gate, and reject the
    multiplication candidate on the passing identity test."""
    if not _docker_ready():
        pytest.skip("Docker required for the existing-coverage integration path")
    monkeypatch.setattr(config, "REPAIR_TRUSTED_POLICY", True)
    source = "def scale(data, payload):\n    return data + payload\n"
    user_tests = (
        "from ops import scale\n\n\n"
        "def test_scale_contract():\n"
        "    assert scale(2, 3) == 6\n\n\n"
        "def test_scale_identity():\n"
        "    assert scale(1, 2) == 3\n"
    )
    pid = ingestion.save_upload([
        ("demo/ops.py", source.encode()),
        ("demo/tests/test_ops.py", user_tests.encode()),
    ], _workspace).project_id

    state = pl.start_pipeline(pid, _workspace)
    assert state.current_stage == pl.GATE_RETEST, [
        (h.stage, h.status, h.reason) for h in state.stage_history
    ]
    generation = json.loads(ingestion.read_test_generation(_workspace, pid))
    assert generation["files"] == []
    assert generation["merged_user_files"] == ["user_test_ops.py"]

    state = pl.decide_retest(pid, _workspace)
    assert state.current_stage == pl.GATE_REPAIR
    state = pl.decide_repair(pid, _workspace)
    assert state.current_stage == pl.PIPELINE_FAILED
    assert state.overall_status == pl.PIPELINE_FAILED
    assert state.available_actions == []

    repair = _repair_artifact(_workspace, pid)
    assert repair["status"] == REPAIR_FAILED
    # Rejection metadata lives on the attempt; the result-level policy fields
    # are reserved for accepted candidates (A-fallback/reject are no-ops).
    assert repair["trusted_decision"] == ""
    assert repair["application_state"] == "not_applied"
    assert repair["selected_candidate"] is None
    assert repair["attempts"][0]["validation_status"] == "failed"
    assert repair["attempts"][0]["trusted_decision"] == TRUSTED_DECISION_REJECT
    assert "trusted_regression" in repair["attempts"][0]["failure_reason"]
    assert (
        ingestion.source_dir(_workspace, pid) / "ops.py"
    ).read_text(encoding="utf-8") == source
