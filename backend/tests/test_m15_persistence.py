"""M15-A tests: atomic persistence (P3), corrupt-artifact handling (P4),
stuck-pipeline recovery (P1+O4), and upload auto-start failure visibility (P6).

Uses the existing deterministic stub pattern: milestone stage services are
stubbed at the orchestrator boundary (pipeline._EXEC) so state-machine,
recovery, and persistence behavior is tested without Docker.
"""

from datetime import datetime, timedelta, timezone

import json

import pytest

from app.core import config
from app.models.execution import (
    STATUS_PASSED,
    ExecutionSummary,
    TestExecutionResult,
)
from app.models.pipeline import (
    PIPELINE_BLOCKED,
    PIPELINE_COMPLETED,
    PIPELINE_FAILED,
    PIPELINE_REJECTED,
    PIPELINE_RUNNING,
    PIPELINE_UNAVAILABLE,
    PIPELINE_WAITING_APPROVAL,
    PIPELINE_WAITING_USER,
    PipelineState,
    StageRecord,
    STAGE_SUCCESS,
)
from app.services import pipeline as pl
from app.services import project_ingestion as ingestion
from app.execution import runner


def _now():
    return datetime.now(timezone.utc)


def _old():
    return _now() - timedelta(seconds=2 * config.PIPELINE_STUCK_TIMEOUT_SECONDS)


def _mk_project(ws, files=None):
    files = files or [("app.py", b"def add(a, b):\n    return a + b\n")]
    return ingestion.save_upload(files, ws).project_id


def _fake_executor(ws, pid, stage, status, artifact=None):
    if artifact is not None:
        name, payload = artifact
        p = ws / pid / ".meta" / f"{name}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(payload, encoding="utf-8")
    if stage == "execute" and status == pl.STAGE_SUCCESS:
        return (status, "id", "execute: success", [])
    return (status, f"id-{stage}", f"{stage}: {status}", [])


def _patch(monkeypatch, stage, status=pl.STAGE_SUCCESS, artifact=None):
    monkeypatch.setitem(
        pl._EXEC, stage,
        lambda ws, pid, _s=stage, _st=status, _a=artifact: _fake_executor(
            ws, pid, _s, _st, _a
        ),
    )


def _running_state(ws, pid, started, updated):
    """Persist a hand-built `running` state with explicit timestamps."""
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="profiling",
        overall_status=PIPELINE_RUNNING, stage_started_at=started, updated_at=updated,
    )
    state.stage_history.append(StageRecord(
        stage="upload", status=STAGE_SUCCESS,
        start_time=_now(), end_time=_now(), reason="Upload succeeded.",
    ))
    state.completed_stages.append("upload")
    ingestion.save_pipeline(ws, state.model_dump_json())
    return state


def _execution_json(ws, pid):
    result = TestExecutionResult(
        project_id=pid,
        overall_status=STATUS_PASSED,
        summary=ExecutionSummary(
            total_files=1, total_test_functions=2, passed=2,
            failed=0, errors=0, skipped=0,
        ),
    )
    return result.model_dump_json()


# ---------------------------------------------------------------------------
# P3 — atomic JSON persistence
# ---------------------------------------------------------------------------

def test_save_writes_authoritative_json_without_tmp_leftover(_workspace):
    pid = _mk_project(_workspace)
    pl.start_pipeline(pid, _workspace)
    meta_dir = _workspace / pid / ".meta"
    leftovers = list(meta_dir.glob("*.tmp"))
    assert leftovers == []
    assert json.loads((meta_dir / "pipeline.json").read_text(encoding="utf-8"))["project_id"] == pid


def test_atomic_write_failure_preserves_previous_content(monkeypatch, _workspace):
    pid = _mk_project(_workspace)
    ingestion.save_profile(_workspace, json.dumps({"project_id": pid, "v": 1}))
    before = (_workspace / pid / ".meta" / "profile.json").read_text(encoding="utf-8")

    def boom(src, dst):
        raise OSError("simulated crash before replace")

    monkeypatch.setattr("app.services.project_ingestion.os.replace", boom)
    with __import__("pytest").raises(OSError):
        ingestion.save_profile(_workspace, json.dumps({"project_id": pid, "v": 2}))
    after = (_workspace / pid / ".meta" / "profile.json").read_text(encoding="utf-8")
    # A failed replace never corrupts the authoritative destination.
    assert after == before
    assert json.loads(after)["v"] == 1


def _corrupt(ws, pid, name):
    p = ws / pid / ".meta" / f"{name}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not valid json", encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# P4 — corrupt artifacts (never convert corruption into success)
# ---------------------------------------------------------------------------

def test_corrupt_pipeline_state_returns_409(client, monkeypatch):
    pid = _mk_project(config.WORKSPACE_DIR)
    st = PipelineState(project_id=pid, pipeline_id="pipe")
    ingestion.save_pipeline(config.WORKSPACE_DIR, st.model_dump_json())
    _corrupt(config.WORKSPACE_DIR, pid, "pipeline")
    res = client.get(f"/api/projects/{pid}/pipeline")
    assert res.status_code == 409
    assert "corrupt" in res.json()["detail"].lower()
    res2 = client.post(f"/api/projects/{pid}/pipeline/resume")
    assert res2.status_code == 409


def test_corrupt_meta_returns_409(client, monkeypatch):
    pid = _mk_project(config.WORKSPACE_DIR)
    _corrupt(config.WORKSPACE_DIR, pid, "meta")
    res = client.get(f"/api/projects/{pid}")
    assert res.status_code == 409
    assert "corrupt" in res.json()["detail"].lower()


def test_corrupt_execution_digest_unavailable_never_passed(_workspace):
    pid = _mk_project(_workspace)
    p = _workspace / pid / ".meta" / "execution.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{corrupt", encoding="utf-8")
    from app.services.results import build_results_digest
    digest = build_results_digest(pid, _workspace)
    assert digest.overall_verdict == "unavailable"
    assert digest.execution_status is None
    assert "execution" in digest.corrupt_artifacts
    assert any("corrupt" in w.lower() for w in digest.warnings)


def test_corrupt_pipeline_recorded_but_execution_verdict_intact(_workspace):
    pid = _mk_project(_workspace)
    p = _workspace / pid / ".meta"
    p.mkdir(parents=True, exist_ok=True)
    (p / "pipeline.json").write_text("{corrupt", encoding="utf-8")
    (p / "execution.json").write_text(_execution_json(_workspace, pid), encoding="utf-8")
    from app.services.results import build_results_digest
    digest = build_results_digest(pid, _workspace)
    assert "pipeline" in digest.corrupt_artifacts
    assert "execution" not in digest.corrupt_artifacts
    assert digest.pipeline_status is None
    assert digest.overall_verdict == "passed"


def test_corrupt_artifacts_get_project_tolerant(client, monkeypatch):
    pid = _mk_project(config.WORKSPACE_DIR)
    _corrupt(config.WORKSPACE_DIR, pid, "codemap")
    _corrupt(config.WORKSPACE_DIR, pid, "retest")
    res = client.get(f"/api/projects/{pid}")
    assert res.status_code == 200
    body = res.json()
    assert body["codemap"] is None
    assert body["retest"] is None
    assert body["repair"] is None
    assert sorted(body["corrupt_artifacts"]) == sorted(["codemap", "retest"])


def test_corrupt_repair_never_completes_approve_gate(_workspace):
    pid = _mk_project(_workspace)
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="awaiting_repair_approval",
        overall_status="waiting_for_approval",
    )
    state.stage_history.append(StageRecord(
        stage="approve", status=pl.STAGE_APPROVED, start_time=_now(), end_time=_now(),
    ))
    state.completed_stages.append("approve")
    repair_p = _workspace / pid / ".meta" / "repair.json"
    repair_p.parent.mkdir(parents=True, exist_ok=True)
    repair_p.write_text("{corrupt", encoding="utf-8")
    nxt = pl._next_action(state, _workspace)
    assert nxt[0] == "stop"
    assert nxt[1] == pl.PIPELINE_UNAVAILABLE
    assert "corrupt" in nxt[2].lower()


# ---------------------------------------------------------------------------
# P5G — interrupted final validation: applied source, validation-only resume
# ---------------------------------------------------------------------------

def _applied_unvalidated_repair(ws, pid):
    from app.models.repair import FinalValidation, RepairResult

    repair = RepairResult(
        project_id=pid, created_at=_now(), status="applied",
        approval_state="approved", application_state="applied",
        final_validation=FinalValidation(
            status="unavailable",
            reason="interrupted before the validation outcome was recorded"),
    )
    ingestion.save_repair(ws, repair.model_dump_json())
    return repair


def test_approve_stage_maps_applied_unavailable_to_unavailable(
    _workspace, monkeypatch
):
    """Applied with no recorded outcome must surface as UNAVAILABLE so the
    stage is resumable — never wedged forever as a completed approve."""
    pid = _mk_project(_workspace)
    _applied_unvalidated_repair(_workspace, pid)

    def boom(*args, **kwargs):
        raise RuntimeError("Docker unavailable")

    monkeypatch.setattr("app.execution.runner.execute_tests", boom)
    status, _, reason, _ = pl._exec_approve(_workspace, pid)
    assert status == pl.STAGE_UNAVAILABLE
    assert "final_validation=unavailable" in reason


def test_resume_after_unavailable_approve_reruns_validation_only(
    _workspace, monkeypatch
):
    pid = _mk_project(_workspace)
    _applied_unvalidated_repair(_workspace, pid)
    source_f = _workspace / pid / "source" / "app.py"
    before = source_f.read_text(encoding="utf-8")
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="approve",
        overall_status=PIPELINE_UNAVAILABLE,
    )
    state.stage_history.append(StageRecord(
        stage="approve", status=pl.STAGE_UNAVAILABLE,
        start_time=_now(), end_time=_now(),
        reason="approval status=applied, final_validation=unavailable",
    ))
    ingestion.save_pipeline(_workspace, state.model_dump_json())

    calls = {"n": 0}

    def passing(*args, **kwargs):
        calls["n"] += 1
        return TestExecutionResult(
            project_id=pid, overall_status=STATUS_PASSED,
            summary=ExecutionSummary(
                total_files=1, total_test_functions=1, passed=1,
                failed=0, errors=0))

    monkeypatch.setattr("app.execution.runner.execute_tests", passing)
    resumed = pl.resume_pipeline(pid, _workspace)

    assert calls["n"] == 1  # validation re-run, nothing re-applied
    approves = [h for h in resumed.stage_history if h.stage == "approve"]
    assert len(approves) == 2
    assert approves[-1].status == pl.STAGE_APPROVED
    assert resumed.overall_status == PIPELINE_COMPLETED
    # The source was never touched by the validation-only retry.
    assert source_f.read_text(encoding="utf-8") == before
    from app.models.repair import RepairResult

    repair = RepairResult.model_validate_json(
        ingestion.read_repair(_workspace, pid))
    assert repair.application_state == "applied"
    assert repair.final_validation.status == "passed"


# ---------------------------------------------------------------------------
# C1 — legacy pre-5G state: approve/APPROVED + recorded validation unavailable
# ---------------------------------------------------------------------------

def _legacy_approved_unavailable_state(ws, pid):
    """The pre-5G persisted pair: the approve stage is APPROVED while the
    recorded final validation is unavailable (a pre-5G finalize crash could
    persist exactly this). Resume previously made no progress on it."""
    _applied_unvalidated_repair(ws, pid)
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="applied",
        overall_status=PIPELINE_UNAVAILABLE,
        reason="Repair applied but final validation is unavailable.",
    )
    state.stage_history.append(StageRecord(
        stage="approve", status=pl.STAGE_APPROVED,
        start_time=_now(), end_time=_now(),
        reason="approval status=applied, final_validation=unavailable",
    ))
    state.completed_stages.append("approve")
    ingestion.save_pipeline(ws, state.model_dump_json())
    return state


def test_resume_recovers_legacy_approved_unavailable_state(
    _workspace, monkeypatch
):
    pid = _mk_project(_workspace)
    _legacy_approved_unavailable_state(_workspace, pid)
    source_f = _workspace / pid / "source" / "app.py"
    before = source_f.read_text(encoding="utf-8")

    calls = {"n": 0}

    def passing(*args, **kwargs):
        calls["n"] += 1
        return TestExecutionResult(
            project_id=pid, overall_status=STATUS_PASSED,
            summary=ExecutionSummary(
                total_files=1, total_test_functions=1, passed=1,
                failed=0, errors=0))

    monkeypatch.setattr("app.execution.runner.execute_tests", passing)
    resumed = pl.resume_pipeline(pid, _workspace)

    assert calls["n"] == 1  # validation-only retry, never a re-apply
    approves = [h for h in resumed.stage_history if h.stage == "approve"]
    assert len(approves) == 2
    assert approves[-1].status == pl.STAGE_APPROVED
    assert resumed.overall_status == PIPELINE_COMPLETED
    # The already-applied source was not touched by the retry.
    assert source_f.read_text(encoding="utf-8") == before
    from app.models.repair import RepairResult

    repair = RepairResult.model_validate_json(
        ingestion.read_repair(_workspace, pid))
    assert repair.application_state == "applied"
    assert repair.final_validation.status == "passed"


def test_resume_legacy_state_unavailable_validation_stays_safely_unavailable(
    _workspace, monkeypatch
):
    pid = _mk_project(_workspace)
    _legacy_approved_unavailable_state(_workspace, pid)
    source_f = _workspace / pid / "source" / "app.py"
    before = source_f.read_text(encoding="utf-8")

    calls = {"n": 0}

    def boom(*args, **kwargs):
        calls["n"] += 1
        raise RuntimeError("Docker unavailable")

    monkeypatch.setattr("app.execution.runner.execute_tests", boom)
    first = pl.resume_pipeline(pid, _workspace)
    assert calls["n"] == 1
    assert first.overall_status == PIPELINE_UNAVAILABLE

    # Exactly one validation attempt per user-triggered resume: an unavailable
    # outcome is reported, never retried in a loop, and never re-applies.
    second = pl.resume_pipeline(pid, _workspace)
    assert calls["n"] == 2
    assert second.overall_status == PIPELINE_UNAVAILABLE
    assert source_f.read_text(encoding="utf-8") == before
    from app.models.repair import RepairResult

    repair = RepairResult.model_validate_json(
        ingestion.read_repair(_workspace, pid))
    assert repair.application_state == "applied"
    assert repair.final_validation.status == "unavailable"


# ---------------------------------------------------------------------------
# P1 + O4 — stuck pipeline detection and deterministic recovery
# ---------------------------------------------------------------------------

def test_healthy_running_not_stuck(_workspace):
    pid = _mk_project(_workspace)
    _running_state(_workspace, pid, _now(), _now())
    state = pl._load(_workspace, pid)
    assert pl._stale(state, _now()) is False


def test_long_running_with_heartbeat_not_stuck(_workspace):
    pid = _mk_project(_workspace)
    _running_state(_workspace, pid, _old(), _now())
    state = pl._load(_workspace, pid)
    assert pl._stale(state, _now()) is False


def test_stale_running_recovered_to_unavailable(_workspace):
    pid = _mk_project(_workspace)
    _running_state(_workspace, pid, _old(), _old())
    state = pl.get_pipeline(pid, _workspace)
    assert state.overall_status == pl.PIPELINE_UNAVAILABLE
    assert "abandoned" in state.reason
    assert state.stage_started_at is None


def test_recovery_idempotent(_workspace):
    pid = _mk_project(_workspace)
    _running_state(_workspace, pid, _old(), _old())
    s1 = pl.get_pipeline(pid, _workspace)
    assert s1.overall_status == pl.PIPELINE_UNAVAILABLE
    s2 = pl.get_pipeline(pid, _workspace)
    assert s2.overall_status == pl.PIPELINE_UNAVAILABLE
    assert s2.reason == s1.reason
    assert len(s2.stage_history) == len(s1.stage_history)


def test_restart_with_running_state_recovers(_workspace):
    pid = _mk_project(_workspace)
    _running_state(_workspace, pid, _old(), _old())
    state = pl.start_pipeline(pid, _workspace)
    assert state.overall_status == pl.PIPELINE_UNAVAILABLE


def test_waiting_gate_never_recovered(_workspace):
    pid = _mk_project(_workspace)
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="awaiting_retest_decision",
        overall_status=PIPELINE_WAITING_USER, updated_at=datetime.now(timezone.utc),
    )
    state.updated_at = _old()
    assert pl._recover_if_stuck(state, _workspace) is False
    assert state.overall_status == PIPELINE_WAITING_USER


@pytest.mark.parametrize("status", [
    PIPELINE_COMPLETED, PIPELINE_REJECTED, PIPELINE_BLOCKED, PIPELINE_FAILED,
    PIPELINE_UNAVAILABLE, PIPELINE_WAITING_USER, PIPELINE_WAITING_APPROVAL,
])
def test_terminal_and_waiting_states_never_recovered(status, _workspace):
    """Only a stale `running` state is recoverable; every terminal or waiting
    state is left untouched even with long-abandoned timestamps."""
    pid = _mk_project(_workspace)
    old_ts = _old()
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="anything",
        overall_status=status, stage_started_at=old_ts, updated_at=old_ts,
        reason="original reason",
    )
    assert pl._recover_if_stuck(state, _workspace) is False
    assert state.overall_status == status
    assert state.reason == "original reason"
    assert state.stage_started_at == old_ts


def test_stale_boundary_exactly_at_timeout_is_not_stale(_workspace):
    pid = _mk_project(_workspace)
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    timeout = config.PIPELINE_STUCK_TIMEOUT_SECONDS
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="profiling",
        overall_status=PIPELINE_RUNNING, stage_started_at=t0, updated_at=t0,
    )
    # The staleness threshold is strictly greater-than: exactly at the timeout
    # the pipeline is not yet considered abandoned.
    assert pl._stale(state, t0 + timedelta(seconds=timeout)) is False
    assert pl._stale(state, t0 + timedelta(seconds=timeout + 1)) is True
    # The heartbeat is the NEWER of the stage start and the last update.
    state.stage_started_at = t0 + timedelta(seconds=timeout)
    assert pl._stale(state, t0 + timedelta(seconds=timeout + 1)) is False


def test_mark_unavailable_preserves_existing_unavailable_state(_workspace):
    pid = _mk_project(_workspace)
    first = pl.mark_pipeline_unavailable(pid, _workspace, reason="first failure reason")
    assert first.overall_status == PIPELINE_UNAVAILABLE
    assert first.reason == "first failure reason"
    again = pl.mark_pipeline_unavailable(pid, _workspace, reason="second failure reason")
    assert again.overall_status == PIPELINE_UNAVAILABLE
    assert again.reason == "first failure reason"


def test_mark_unavailable_updates_non_unavailable_state(_workspace):
    pid = _mk_project(_workspace)
    state = PipelineState(
        project_id=pid, pipeline_id="pipe", current_stage="awaiting_retest_decision",
        overall_status=PIPELINE_WAITING_USER, reason="waiting",
    )
    ingestion.save_pipeline(_workspace, state.model_dump_json())
    updated = pl.mark_pipeline_unavailable(pid, _workspace, reason="auto-start crashed")
    assert updated.overall_status == PIPELINE_UNAVAILABLE
    assert updated.reason == "auto-start crashed"
    assert updated.stage_started_at is None


def test_resume_recovery_reruns_interrupted_stage(monkeypatch, _workspace):
    pid = _mk_project(_workspace)
    _running_state(_workspace, pid, _old(), _old())
    _patch(monkeypatch, "profile")
    state = pl.resume_pipeline(pid, _workspace)
    profile_records = [h for h in state.stage_history if h.stage == "profile"]
    assert len(profile_records) == 1
    assert profile_records[0].status == STAGE_SUCCESS


def test_recovery_resume_does_not_loop_forever(monkeypatch, _workspace):
    pid = _mk_project(_workspace)
    _running_state(_workspace, pid, _old(), _old())
    from app.models.diagnosis import DIAGNOSIS_FAILURES_DIAGNOSED, DiagnosisResult
    diag = DiagnosisResult(
        project_id=pid, created_at=_now(), overall_status=DIAGNOSIS_FAILURES_DIAGNOSED
    ).model_dump_json()
    for stage in ("profile", "discover", "plan", "generate", "execute"):
        _patch(monkeypatch, stage)
    _patch(monkeypatch, "diagnose", artifact=("diagnosis", diag))
    _patch(monkeypatch, "improve", pl.STAGE_EXHAUSTED)
    state = pl.resume_pipeline(pid, _workspace)
    # Deterministic finite advance: stops at the re-test gate, never an
    # infinite automatic retry loop.
    assert state.current_stage == "awaiting_retest_decision"
    assert state.overall_status == pl.PIPELINE_WAITING_USER


def test_prune_stale_container_on_name_conflict(monkeypatch):
    """A stale container blocking the named run is pruned, then the run
    retried once (bounded) so recovery is never permanently blocked."""
    import subprocess
    from pathlib import Path
    calls = []
    outcomes = [
        subprocess.CompletedProcess(args=[], returncode=125, stdout=b"", stderr=b"docker: Error response from daemon: ... name already in use"),
        None,  # prune call — never inspected
        subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b""),
    ]

    def fake_run(argv, **kwargs):
        calls.append(argv)
        out = outcomes.pop(0)
        if out is None:
            return subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")
        return out

    monkeypatch.setattr("app.execution.runner.subprocess.run", fake_run)

    result = runner._docker_run(
        "exec_x", str(Path(".").resolve()), None, None, ["-v"],
        120, "512m", 1.0, "img",
    )
    assert result[0] == 0 and result[4] is False
    prune = [a for a in calls if a[:3] == ["docker", "rm", "-f"]]
    assert len(prune) == 1
    assert prune[0][3] == "exec_x"
    runs = [a for a in calls if a[:2] == ["docker", "run"]]
    assert len(runs) == 2


# ---------------------------------------------------------------------------
# P6 — upload auto-start failure visibility
# ---------------------------------------------------------------------------

def test_upload_auto_start_failure_visible_and_recoverable(client, monkeypatch, caplog):
    import logging
    def boom(*a, **k):
        raise RuntimeError("simulated auto-start crash")
    monkeypatch.setattr(pl, "start_pipeline", boom)

    with caplog.at_level(logging.ERROR):
        res = client.post(
            "/api/projects/upload",
            files=[("files", ("calc.py", b"def add(a, b):\n    return a + b\n"))],
        )
    # Upload still succeeds — the pipeline is best-effort.
    assert res.status_code == 200
    pid = res.json()["project_id"]

    # Failure is logged, never silently discarded.
    assert any("auto-start failed" in r.message for r in caplog.records)

    # Failure is visible through authoritative pipeline state with a safe
    # reason and Resume as the recoverable action.
    pipe = client.get(f"/api/projects/{pid}/pipeline")
    assert pipe.status_code == 200
    body = pipe.json()
    assert body["overall_status"] == "unavailable"
    assert "Resume" in body["reason"]
    assert body["user_decision_required"] is False