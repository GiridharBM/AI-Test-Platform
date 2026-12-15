"""Strict sequential gated pipeline orchestrator.

Composes the existing M1-M11 milestone services into a deterministic
state machine. Every stage only runs after its persisted semantic
success predicate passes; HTTP status is never used as the source of
truth. Stage-success predicates:

- upload       : project persisted via ingestion (meta.json exists)
- profile      : ProjectProfile produced
- discover     : CodeMap produced
- plan         : TestPlan produced
- generate     : TestGenerationResult produced + files written
- execute      : TestExecutionResult.overall_status in {passed, failed}
                 (error / timeout / unavailable are NOT usable and STOP)
- diagnose     : DiagnosisResult produced; routing reads its overall_status
- improve      : ImprovementResult with status improved|partial→loop on;
                 no_change|blocked→loop exhausted (gate)
- retest       : ReTestResult with status fixed|passed|still_failing|
                 regression|no_op (blocked/unavailable/failed→STOP)
- repair       : RepairResult.status == validated_pending_approval only
- approve      : approve_repair applies the exact validated candidate then
                 runs final validation (passed→complete)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.core import config
from app.core.logging import log_event
from app.execution.runner import execute_tests
from app.models.codemap import CodeMap
from app.models.diagnosis import DIAGNOSIS_FAILURES_DIAGNOSED, DIAGNOSIS_NO_FAILURES
from app.models.execution import STATUS_FAILED, STATUS_PASSED, STATUS_UNAVAILABLE
from app.models.improvement import (
    IMPROVE_BLOCKED,
    IMPROVE_IMPROVED,
    IMPROVE_NO_CHANGE,
    IMPROVE_PARTIAL,
)
from app.models.pipeline import (
    GATE_APPROVAL,
    GATE_APPROVAL_ACTIONS,
    GATE_REPAIR,
    GATE_REPAIR_ACTIONS,
    GATE_RETEST,
    GATE_RETEST_ACTIONS,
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
    STAGE_APPROVED,
    STAGE_BLOCKED,
    STAGE_EXHAUSTED,
    STAGE_FAILED,
    STAGE_REJECTED,
    STAGE_SKIPPED,
    STAGE_SUCCESS,
    STAGE_UNAVAILABLE,
)
from app.models.project import ProjectProfile
from app.models.repair import (
    FINAL_VALIDATION_FAILED,
    FINAL_VALIDATION_PASSED,
    FINAL_VALIDATION_UNAVAILABLE,
    REPAIR_APPLIED,
    REPAIR_APPROVED,
    REPAIR_BLOCKED,
    REPAIR_FAILED,
    REPAIR_REJECTED,
    REPAIR_UNAVAILABLE,
    REPAIR_VALIDATED_PENDING_APPROVAL,
)
from app.models.retest import (
    RETEST_BLOCKED,
    RETEST_FIXED,
    RETEST_NO_OP,
    RETEST_PASSED,
    RETEST_REGRESSION,
    RETEST_STILL_FAILING,
    RETEST_UNAVAILABLE,
)
from app.models.test_generation import (
    ASSET_ORIGIN_USER,
    MergeMapEntry,
    TestGenerationResult,
    compute_asset_id,
)
from app.models.test_plan import TestPlan
from app.services import project_discovery as discovery
from app.services import project_ingestion as ingestion
from app.services import project_profiler as profiler
from app.services.call_graph import build_call_graph
from app.services.test_generator import generate_test_scaffolds, write_generated_files
from app.services.test_planner import generate_test_plan

logger = logging.getLogger(__name__)


class PipelineGateError(Exception):
    """Raised when a user decision action is not permitted by the gate."""


class PipelineStateCorruptError(PipelineGateError):
    """The persisted pipeline state exists but is unreadable (corrupt).

    The pipeline can NEVER advance on corrupt evidence: we refuse to fabricate
    a state. Surfaced as a recoverable conflict (409) with a safe reason.
    """


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _persist(ws: Path, state: PipelineState) -> None:
    state.updated_at = _now()
    ingestion.save_pipeline(ws, state.model_dump_json())


def _load(ws: Path, project_id: str) -> PipelineState | None:
    raw = ingestion.read_pipeline(ws, project_id)
    if raw is None:
        return None
    try:
        return PipelineState.model_validate_json(raw)
    except Exception:
        log_event(
            logger, logging.ERROR, "pipeline_corrupt_state",
            project_id=project_id,
            error_type="PipelineStateCorruptError",
        )
        # Authoritative state exists but cannot be parsed: an explicit
        # recoverable conflict, never a fabricated/empty state.
        raise PipelineStateCorruptError(
            "Persisted pipeline state is unreadable (corrupt); the pipeline "
            "cannot advance on corrupt state. This is a recoverable condition.",
        ) from None


def _require(ws: Path, project_id: str) -> PipelineState:
    state = _load(ws, project_id)
    if state is None:
        ingestion.read_meta(ws, project_id)  # raises 404 for unknown project
        raise PipelineGateError("No pipeline has been started for this project. Start it first.")
    return state


def _stale(state: PipelineState, now: datetime) -> bool:
    """True when a `running` pipeline made no persisted progress recently.

    The most recent of the active-stage start time and the last persisted
    update is the activity heartbeat. A long-running stage whose state is
    still being persisted (heartbeat) is NOT abandoned; a running state with
    no recent activity is.
    """
    last_activity = max(
        state.stage_started_at or state.updated_at,
        state.updated_at,
    )
    return (now - last_activity).total_seconds() > config.PIPELINE_STUCK_TIMEOUT_SECONDS


def _recover_if_stuck(state: PipelineState, ws: Path) -> bool:
    """Deterministically recover an abandoned `running` pipeline.

    Returns True when a stale `running` state was transitioned to
    `unavailable`. Never silently re-runs the interrupted stage: the existing
    human Resume path re-runs it deterministically from the last completed
    stage. Idempotent: after recovery the state is no longer `running`, so
    repeated calls (and repeated GET/start/resume) cannot double-recover.
    """
    if state.overall_status != PIPELINE_RUNNING or not _stale(state, _now()):
        return False
    log_event(
        logger, logging.WARNING, "pipeline_stuck_recovered",
        project_id=state.project_id,
    )
    _stop(state, PIPELINE_UNAVAILABLE, (
        "Pipeline was left running with no progress and has been marked "
        "unavailable after being abandoned; use Resume to re-run the "
        "interrupted stage deterministically."
    ))
    _persist(ws, state)
    return True


def mark_pipeline_unavailable(
    project_id: str,
    workspace: Path | None = None,
    reason: str = "Pipeline is unavailable.",
) -> PipelineState | None:
    """Record that a pipeline cannot proceed (e.g. auto-start failed).

    Creates pipeline state on first failure so the failure is ALWAYS visible
    through the authoritative pipeline state, with a safe reason and the
    existing Resume path as the recoverable action. Idempotent: an existing
    `unavailable` state is never overwritten. Returns the state or None for an
    unknown project.
    """
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _load(ws, project_id)
        if state is None:
            ingestion.read_meta(ws, project_id)  # raises 404 for unknown project
            state = PipelineState(
                project_id=project_id,
                pipeline_id=str(uuid.uuid4()),
                current_stage="",
                overall_status=PIPELINE_UNAVAILABLE,
            )
            state.reason = reason
            _persist(ws, state)
            return state
        if state.overall_status == PIPELINE_UNAVAILABLE:
            return state
        _stop(state, PIPELINE_UNAVAILABLE, reason)
        _persist(ws, state)
        return state


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _read_json_corruptible(path: Path) -> tuple[dict | None, bool]:
    """Read JSON as (obj, corrupt). (None, False) when absent; (None, True)
    when the file exists but is unreadable/corrupt — distinct from missing."""
    if not path.is_file():
        return None, False
    try:
        return json.loads(path.read_text(encoding="utf-8")), False
    except Exception:
        return None, True


def _artifact(ws: Path, project_id: str, name: str) -> dict | None:
    return _read_json(ingestion.project_dir(ws, project_id) / ".meta" / f"{name}.json")


def _artifact_corruptible(ws: Path, project_id: str, name: str) -> tuple[dict | None, bool]:
    return _read_json_corruptible(
        ingestion.project_dir(ws, project_id) / ".meta" / f"{name}.json"
    )


def _created(obj) -> str:
    created = getattr(obj, "created_at", None)
    if created is None:
        return ""
    return created.isoformat() if hasattr(created, "isoformat") else str(created)


# ---------------------------------------------------------------------------
# Concurrency guard (one pipeline mutation, standalone repair run, or
# standalone approval at a time per project). Reentrant: a pipeline stage
# that invokes the repair service while already holding the lock re-acquires
# it safely on the same thread.
# ---------------------------------------------------------------------------

_locks: dict[str, threading.RLock] = {}
_guard = threading.Lock()


def _project_lock(project_id: str) -> threading.RLock:
    with _guard:
        return _locks.setdefault(project_id, threading.RLock())


# ---------------------------------------------------------------------------
# Stage execution (each returns (status, result_id, reason, warnings))
# ---------------------------------------------------------------------------

def _exec_profile(ws: Path, project_id: str):
    result = profiler.profile_project(project_id, ws)
    ingestion.save_profile(ws, result.model_dump_json())
    return (STAGE_SUCCESS, _created(result), "", list(result.warnings))


def _exec_discover(ws: Path, project_id: str):
    result = discovery.discover_project(project_id, ws)
    ingestion.save_codemap(ws, result.model_dump_json())
    return (STAGE_SUCCESS, _created(result), "", list(result.warnings))


def _source_root(ws: Path, project_id: str) -> Path:
    return ingestion.source_root(ws, project_id)


def _read_python_files(root: Path) -> list[tuple[str, str]]:
    """Read all Python files under root: (relative_posix_path, content)."""
    files: list[tuple[str, str]] = []
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*.py")):
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        parts = rel.split("/")
        if any(p in config.IGNORED_DIRS for p in parts):
            continue
        try:
            files.append((rel, path.read_text(encoding="utf-8-sig", errors="replace")))
        except OSError:
            pass
    return files


def _resolve_contained_source(root: Path, rel: str) -> Path | None:
    """Resolve `rel` inside `root` only when it is a real, contained regular
    file (symlinks resolving outside are refused). None on traversal/escape."""
    if not rel or not rel.strip() or "\x00" in rel:
        return None
    cleaned = rel.replace("\\", "/").strip().lstrip("/")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or any(len(p) > 255 for p in parts):
        return None
    if len(cleaned) > 1 and cleaned[1] == ":":
        return None
    try:
        root_real = os.path.realpath(str(root))
        target = os.path.realpath(str(root / Path(*parts)))
    except (OSError, ValueError):
        return None
    if not Path(target).is_relative_to(Path(root_real)):
        return None
    candidate = Path(target)
    return candidate if candidate.is_file() else None


def _user_merge_dest(gen_dir: Path, rel: str, content: str, planned: set[str]) -> str:
    """Pick a collision-safe `user_<basename>` name for a copied test file.

    Never overwrites generated files (they never start with `user_`). A name
    already on disk is kept when its content matches the source (idempotent
    re-merge); differing content gets a numeric suffix so nothing is clobbered.
    """
    base = rel.replace("\\", "/").rsplit("/", 1)[-1]
    if not base.endswith(".py"):
        base += ".py"
    primary = f"user_{base}"
    if primary not in planned:
        dest = gen_dir / primary
        if dest.exists():
            if _read_as_text(dest) == content:
                return primary
            i = 2
            while (gen_dir / f"user_{i}_{base}").exists() or f"user_{i}_{base}" in planned:
                i += 1
            return f"user_{i}_{base}"
        return primary
    i = 2
    while f"user_{i}_{base}" in planned or (gen_dir / f"user_{i}_{base}").exists():
        i += 1
    return f"user_{i}_{base}"


def _read_as_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return ""


def _ensure_pytest_collection(gen_dir: Path) -> None:
    """Make the sandbox pytest collect merged `user_*` files.

    pytest's default python_files only matches `test_*.py` / `*_test.py`, so a
    merged `user_test_calc.py` would silently never run. A pytest.ini scoped to
    generated_tests/ (the /tests mount, resolution CWD) extends collection to
    `user_*.py` without touching the shared sandbox command contract.
    """
    cfg = gen_dir / "pytest.ini"
    cfg.write_text(
        "[pytest]\npython_files = test_*.py *_test.py user_*.py\n",
        encoding="utf-8",
    )


def _merge_user_tests(
    gen_dir: Path, source_root: Path, test_rel_paths: list[str], project_id: str,
) -> list[MergeMapEntry]:
    """Copy discovered user test files into generated_tests/ under `user_*` names.

    Preserves original content exactly (utf-8-sig decode -> utf-8 write),
    refuses traversal/symlink escapes, and treats an already-copied identical
    file as idempotent. Returns one merge-map record per merged file binding
    the executed name to its true source path/asset id and the hash of the
    exact bytes on disk. Provenance is never inferred from the name.
    """
    entries: list[MergeMapEntry] = []
    planned: set[str] = set()
    for rel in sorted(set(test_rel_paths)):
        src = _resolve_contained_source(source_root, rel)
        if src is None:
            continue
        content = _read_as_text(src)
        if not content:
            continue
        name = _user_merge_dest(gen_dir, rel, content, planned)
        planned.add(name)
        dest = gen_dir / name
        if not dest.exists():
            dest.write_text(content, encoding="utf-8")
        # Hash the on-disk bytes: text-mode writes may translate newlines and
        # reuse may pick up an existing identical file, so encoding the decoded
        # string would not bind what actually executes.
        merged_bytes = dest.read_bytes()
        entries.append(
            MergeMapEntry(
                merged_name=name,
                source_rel_path=rel,
                asset_id=compute_asset_id(project_id, ASSET_ORIGIN_USER, rel),
                content_sha256=hashlib.sha256(merged_bytes).hexdigest(),
            )
        )
    entries.sort(key=lambda entry: entry.merged_name)
    return entries


def _exec_plan(ws: Path, project_id: str):
    raw_cm = ingestion.read_codemap(ws, project_id)
    if raw_cm is None:
        raise FileNotFoundError("No CodeMap result. Discover must succeed first.")
    codemap = CodeMap.model_validate_json(raw_cm)
    raw_pr = ingestion.read_profile(ws, project_id)
    if raw_pr is None:
        raise FileNotFoundError("No profile result. Profile must succeed first.")
    profile = ProjectProfile.model_validate_json(raw_pr)
    call_graph = build_call_graph(_read_python_files(_source_root(ws, project_id)))
    plan = generate_test_plan(codemap, profile, call_graph)
    ingestion.save_test_plan(ws, plan.model_dump_json())
    return (STAGE_SUCCESS, _created(plan), "", list(plan.warnings))


def _exec_generate(ws: Path, project_id: str):
    raw_plan = ingestion.read_test_plan(ws, project_id)
    if raw_plan is None:
        raise FileNotFoundError("No test plan result. Plan must succeed first.")
    plan = TestPlan.model_validate_json(raw_plan)
    raw_cm = ingestion.read_codemap(ws, project_id)
    if raw_cm is None:
        raise FileNotFoundError("No CodeMap result. Discover must succeed first.")
    codemap = CodeMap.model_validate_json(raw_cm)
    raw_pr = ingestion.read_profile(ws, project_id)
    if raw_pr is None:
        raise FileNotFoundError("No profile result. Profile must succeed first.")
    profile = ProjectProfile.model_validate_json(raw_pr)
    result = generate_test_scaffolds(plan, codemap, profile)
    # M17-C1: optional AI-assisted augmentation. Additive only (separate
    # test_ai_*.py files through the deterministic renderer); any failure
    # keeps the deterministic result with a warning. AI files flow through
    # write_generated_files below, so they face the same sandbox execution
    # as deterministic files — raw model text is never written or run.
    try:
        from app.services import ai_testgen as ai_gen

        result.warnings.extend(
            ai_gen.apply_ai_suggestions(
                result, plan, codemap, profile,
                _source_root(ws, project_id),
            )
        )
    except Exception as exc:  # fail-safe: deterministic baseline stands
        result.warnings.append(f"AI test suggestion skipped: {exc}")
    write_generated_files(result, ws)
    # Merge the user's OWN discovered test files into the executed suite so
    # their behavioral assertions actually run (and can reach M9/M11). The
    # merge happens before persistence so the artifact records what executed.
    result.merge_map = _merge_user_tests(
        ingestion.project_dir(ws, project_id) / "generated_tests",
        _source_root(ws, project_id),
        [tf.file_path for tf in codemap.test_functions],
        project_id,
    )
    result.merged_user_files = [entry.merged_name for entry in result.merge_map]
    _ensure_pytest_collection(ingestion.project_dir(ws, project_id) / "generated_tests")
    ingestion.validate_merge_map(
        project_id, result.merged_user_files, result.merge_map
    )
    ingestion.validate_generation_ledger(result.files, result.generation_ledger)
    merged_only = not result.files and bool(result.merged_user_files)
    if merged_only:
        # The planner may legitimately produce zero new specs when the target is
        # already covered by two or more user tests. Executing the merged user
        # suite is then meaningful, so the empty-generation guard must only
        # fail when there is no executable file at all. The execute stage still
        # rejects a suite that collects zero tests.
        result.warnings.append(
            "No new test specifications were generated; executing existing "
            f"user test files merged into the suite: {result.merged_user_files}"
        )
    ingestion.save_test_generation(ws, result.model_dump_json())
    warnings = list(result.warnings)
    if not result.files:
        if merged_only:
            return (STAGE_SUCCESS, _created(result), "", warnings)
        # Empty generation is NOT semantic success for the autonomous pipeline:
        # zero test files would make the subsequent execution vacuous. Fail
        # closed here (record reason carries the detail) instead of silently
        # continuing to `execute -> passed -> no_failures`.
        return (
            STAGE_FAILED,
            _created(result),
            "Test generation produced no executable test files (empty test plan); "
            "pipeline stops rather than silently succeeding on zero tests.",
            warnings,
        )
    return (STAGE_SUCCESS, _created(result), "", warnings)


def _exec_execute(ws: Path, project_id: str):
    gen_dir = ingestion.project_dir(ws, project_id) / "generated_tests"
    result = execute_tests(gen_dir, project_id, source_root=_source_root(ws, project_id))
    if result.overall_status in (STATUS_PASSED, STATUS_FAILED):
        status = STAGE_SUCCESS
    elif result.overall_status == STATUS_UNAVAILABLE:
        status = STAGE_UNAVAILABLE
    else:
        status = STAGE_FAILED  # error / timeout
    if (
        result.overall_status in (STATUS_PASSED, STATUS_FAILED)
        and not result.file_results
        and result.summary.total_test_functions == 0
    ):
        # Vacuous success guard: an execution that ran ZERO tests (e.g. no
        # generated tests collected -> pytest exit 5 mapped to `passed`) must
        # not be treated as a meaningful execution for pipeline progression.
        status = STAGE_FAILED
        _reason = "Execution ran 0 tests (no generated tests collected); not a usable execution."
    else:
        _reason = f"execution overall_status={result.overall_status}"
    ingestion.save_execution(ws, result.model_dump_json())
    return (
        status,
        _created(result),
        _reason,
        list(result.warnings),
    )


def _exec_diagnose(ws: Path, project_id: str):
    from app.agents.diagnose import diagnose_project as run_diagnosis

    result = run_diagnosis(project_id, ws)
    ingestion.save_diagnosis(ws, result.model_dump_json())
    return (
        STAGE_SUCCESS,
        _created(result),
        f"diagnosis overall_status={result.overall_status}",
        list(result.warnings),
    )


def _refresh_generation_ledger(ws: Path, project_id: str) -> None:
    """Re-bind the P3 generation ledger after the improve stage rewrote files.

    The improve stage legitimately rewrites platform-generated test files
    after generation (M8). The ledger must record the exact bytes at that
    write moment, or the P6 execution-content binding will (correctly) treat
    every improved file as stale and downgrade all candidates to Strategy A.
    Only hashes of ledger-covered files are refreshed, and only when the
    on-disk bytes differ; any unreadable artifact or validation failure
    leaves the persisted records unchanged (fail closed).
    """
    try:
        raw = ingestion.read_test_generation(ws, project_id)
        if raw is None:
            return
        result = TestGenerationResult.model_validate_json(raw)
        gen_dir = ingestion.project_dir(ws, project_id) / "generated_tests"
        changed = False
        for entry in result.generation_ledger:
            try:
                digest = hashlib.sha256(
                    (gen_dir / entry.tests_rel_path).read_bytes()
                ).hexdigest()
            except OSError:
                continue
            if digest != entry.content_sha256:
                entry.content_sha256 = digest
                changed = True
        if not changed:
            return
        ingestion.validate_generation_ledger(result.files, result.generation_ledger)
        ingestion.save_test_generation(ws, result.model_dump_json())
    except Exception:
        return  # fail closed: stale records keep the Strategy A fallback


def _exec_improve(ws: Path, project_id: str):
    from app.services.improvement import improve_project as run_improve

    result = run_improve(project_id, ws)
    ingestion.save_improvement(ws, result.model_dump_json())
    _refresh_generation_ledger(ws, project_id)
    if result.status in (IMPROVE_NO_CHANGE, IMPROVE_BLOCKED):
        # M8's `blocked` means no evidence-supported change could be applied:
        # every attempted finding was refused (insufficient evidence, non-
        # actionable scaffold, unsafe-to-touch path) and ZERO files changed.
        # That is bounded improvement-loop exhaustion — nothing was modified,
        # so there is nothing unsafe to stop over — and the pipeline routes it
        # to the human re-test gate, exactly like `no_change` (M11's retest
        # already treats both identically as a no-op).
        status = STAGE_EXHAUSTED
    elif result.status in (IMPROVE_IMPROVED, IMPROVE_PARTIAL):
        status = STAGE_SUCCESS
    else:
        status = STAGE_FAILED  # invalid/unexpected improvement status — fail closed
    return (status, _created(result), f"improvement status={result.status}", list(result.warnings))


def _exec_retest(ws: Path, project_id: str):
    from app.services.retest import retest_project as run_retest

    result = run_retest(project_id, ws)  # self-persists via save_retest
    if result.status in (
        RETEST_FIXED, RETEST_PASSED, RETEST_STILL_FAILING, RETEST_REGRESSION, RETEST_NO_OP,
    ):
        status = STAGE_SUCCESS
    elif result.status == RETEST_BLOCKED:
        status = STAGE_BLOCKED
    elif result.status == RETEST_UNAVAILABLE:
        status = STAGE_UNAVAILABLE
    else:
        status = STAGE_FAILED
    return (status, _created(result), f"retest status={result.status}", list(result.reasons))


def _exec_repair(ws: Path, project_id: str):
    from app.services.repair import repair_project as run_repair

    result = run_repair(project_id, ws)  # self-persists via save_repair
    if result.status == REPAIR_VALIDATED_PENDING_APPROVAL:
        status = STAGE_SUCCESS
    elif result.status == REPAIR_BLOCKED or result.status == REPAIR_REJECTED:
        status = STAGE_BLOCKED
    elif result.status == REPAIR_UNAVAILABLE:
        status = STAGE_UNAVAILABLE
    elif result.status == REPAIR_FAILED:
        status = STAGE_FAILED
    else:
        status = STAGE_FAILED
    return (status, _created(result), f"repair status={result.status}", list(result.reasons))


def _exec_approve(ws: Path, project_id: str):
    from app.services.repair import approve_repair as run_approve

    result = run_approve(project_id, ws)  # self-persists via save_repair
    if result.status in (REPAIR_APPLIED, REPAIR_APPROVED):
        status = STAGE_APPROVED
    elif result.status == REPAIR_REJECTED:
        status = STAGE_REJECTED
    elif result.status == REPAIR_BLOCKED:
        status = STAGE_BLOCKED
    elif result.status == REPAIR_UNAVAILABLE:
        status = STAGE_UNAVAILABLE
    else:
        status = STAGE_FAILED
    fv = result.final_validation.status if result.final_validation else ""
    if (
        status == STAGE_APPROVED
        and result.status == REPAIR_APPLIED
        and fv == FINAL_VALIDATION_UNAVAILABLE
    ):
        # Applied, but final validation could not run (interrupted or Docker
        # unavailable): report the stage as unavailable so the existing Resume
        # path re-runs it — a validation retry only, never a re-apply.
        status = STAGE_UNAVAILABLE
    return (status, _created(result), f"approval status={result.status}, final_validation={fv}", list(result.reasons))


_EXEC: dict[str, object] = {
    "profile": _exec_profile,
    "discover": _exec_discover,
    "plan": _exec_plan,
    "generate": _exec_generate,
    "execute": _exec_execute,
    "diagnose": _exec_diagnose,
    "improve": _exec_improve,
    "retest": _exec_retest,
    "repair": _exec_repair,
    "approve": _exec_approve,
}

_IN_PROGRESS_NAME = {
    "profile": "profiling", "discover": "discovering", "plan": "planning",
    "generate": "generating", "execute": "executing", "diagnose": "diagnosing",
    "improve": "improving", "retest": "retesting", "repair": "repairing",
    "approve": "applying_repair",
}

_COMPLETED_NAME = {
    "profile": "profiled", "discover": "discovered", "plan": "planned",
    "generate": "generated", "execute": "executed", "diagnose": "diagnosed",
    "improve": "improved", "retest": "retested", "repair": "repaired",
    "approve": "applied",
}


def _run_stage(state: PipelineState, stage: str, ws: Path) -> None:
    """Execute one stage, append its history record, and persist."""
    start = _now()
    state.current_stage = _IN_PROGRESS_NAME.get(stage, stage)
    state.overall_status = PIPELINE_RUNNING
    state.user_decision_required = False
    state.available_actions = []
    state.stage_started_at = start
    _persist(ws, state)
    log_event(
        logger, logging.INFO, "stage_started",
        project_id=state.project_id, stage=stage,
    )
    try:
        fn = _EXEC[stage]
        status, result_id, reason, warnings = fn(ws, state.project_id)
    except Exception as exc:  # deterministic, explicit failure — pipeline stops
        status, result_id, reason, warnings = STAGE_FAILED, "", str(exc), []
    record = StageRecord(
        stage=stage, status=status, start_time=start, end_time=_now(),
        result_id=result_id, reason=reason, warnings=warnings,
    )
    state.stage_history.append(record)
    state.current_stage = _COMPLETED_NAME.get(stage, stage)
    state.stage_started_at = None
    if status in (STAGE_SUCCESS, STAGE_EXHAUSTED, STAGE_SKIPPED, STAGE_APPROVED):
        state.completed_stages.append(stage)
    if stage == "improve":
        state.current_improvement_round = sum(
            1 for h in state.stage_history if h.stage == "improve"
        )
    _persist(ws, state)
    log_event(
        logger, logging.INFO, "stage_completed",
        project_id=state.project_id, stage=stage, status=status,
        duration_seconds=round(
            (record.end_time - record.start_time).total_seconds(), 3
        ),
    )


# ---------------------------------------------------------------------------
# Gate / terminal transitions
# ---------------------------------------------------------------------------

def _enter_gate(state: PipelineState, gate: str, actions, reason: str) -> None:
    state.current_stage = gate
    state.overall_status = (
        PIPELINE_WAITING_APPROVAL if gate == GATE_APPROVAL else PIPELINE_WAITING_USER
    )
    state.user_decision_required = True
    state.available_actions = list(actions)
    state.reason = reason


def _final_validation_remaining(rp: dict) -> list[str] | None:
    """Sorted failing-test ids from final validation, or None if unknowable.

    Identity-based (never bare counts): the repair loop compares these sets
    across rounds to detect real progress. Returns None when the stored
    execution result is missing or unparseable so callers fail closed.
    """
    from app.models.execution import TestExecutionResult
    from app.services.repair import _parse_test_statuses

    fv = (rp or {}).get("final_validation", {}) or {}
    raw = fv.get("execution_result")
    if not isinstance(raw, dict):
        return None
    try:
        statuses = _parse_test_statuses(TestExecutionResult.model_validate(raw))
    except Exception:
        return None
    return sorted(
        t for t, s in statuses.items() if s in ("failed", "error")
    )


def _final_validation_test_kinds(rp: dict) -> dict[str, str]:
    """Per-test classifications persisted with the final-validation run.

    Returns {} when the execution result or its kinds map is missing /
    unreadable; consumers must then treat every failing test as behavioral.
    """
    from app.models.execution import TestExecutionResult

    fv = (rp or {}).get("final_validation", {}) or {}
    raw = fv.get("execution_result")
    if not isinstance(raw, dict):
        return {}
    try:
        return dict(TestExecutionResult.model_validate(raw).test_kinds)
    except Exception:
        return {}


def _user_authored_failing_tests(rp: dict) -> set[str]:
    """Bare names of failing tests whose rows live in user-authored files.

    Pytest allows the same function name in different files, so the
    name-keyed kinds map cannot tell a generated test from a user contract
    test with a colliding name. When per-test rows positively show a
    failure inside a ``user_test_*.py`` file, that name must never be
    tolerated. Missing or unreadable rows yield an empty set: the kind
    lookup alone decides, exactly as before this check existed.
    """
    from app.models.execution import TestExecutionResult

    fv = (rp or {}).get("final_validation", {}) or {}
    raw = fv.get("execution_result")
    if not isinstance(raw, dict):
        return set()
    try:
        result = TestExecutionResult.model_validate(raw)
    except Exception:
        return set()
    names: set[str] = set()
    for file_result in result.file_results:
        if not Path(file_result.file_path).name.startswith("user_test_"):
            continue
        for row in file_result.test_functions:
            if row.status in ("failed", "error"):
                names.add(row.test_function.split("[", 1)[0])
    return names


def _split_final_validation_failures(rp: dict) -> tuple[list[str] | None, list[str]]:
    """Split final-validation failures into (actionable, tolerated).

    Tolerated means the failing test is POSITIVELY classified from its own
    source as an incomplete scaffold placeholder or a non-behavioral smoke
    call — tests that cannot verify behavior by construction. Everything
    else (behavioral tests, unclassified or user-authored tests, unreadable
    evidence) stays actionable so the gate fails closed. A name that
    positively shows a failing row in a ``user_test_*.py`` file is always
    actionable, even when a generated test with the same function name was
    classified as a scaffold or smoke call (pytest permits such collisions).
    Returns (None, []) when the failing set itself is unknowable.
    """
    from app.services.test_classification import (
        KIND_INCOMPLETE_SCAFFOLD,
        KIND_NON_BEHAVIORAL,
    )

    remaining = _final_validation_remaining(rp)
    if remaining is None:
        return None, []
    kinds = _final_validation_test_kinds(rp)
    user_failures = _user_authored_failing_tests(rp)
    actionable: list[str] = []
    tolerated: list[str] = []
    for name in remaining:
        if name.split("[", 1)[0] in user_failures:
            actionable.append(name)
            continue
        kind = kinds.get(name)
        if kind is None and "[" in name:
            kind = kinds.get(name.split("[", 1)[0])
        if kind in (KIND_INCOMPLETE_SCAFFOLD, KIND_NON_BEHAVIORAL):
            tolerated.append(name)
        else:
            actionable.append(name)
    return sorted(actionable), sorted(tolerated)


def _complete(state: PipelineState, reason: str) -> None:
    state.current_stage = "completed"
    state.overall_status = PIPELINE_COMPLETED
    state.user_decision_required = False
    state.available_actions = []
    state.reason = reason
    log_event(
        logger, logging.INFO, "pipeline_completed",
        project_id=state.project_id,
    )


def _stop(state: PipelineState, overall: str, reason: str) -> None:
    state.current_stage = overall
    state.overall_status = overall
    state.user_decision_required = False
    state.available_actions = []
    state.reason = reason
    state.stage_started_at = None
    level = (
        logging.ERROR if overall == PIPELINE_FAILED
        else logging.WARNING if overall in (PIPELINE_BLOCKED, PIPELINE_UNAVAILABLE)
        else logging.INFO
    )
    log_event(
        logger, level, "pipeline_stopped",
        project_id=state.project_id, status=overall,
    )


# ---------------------------------------------------------------------------
# Next-action routing (strict gating)
# ---------------------------------------------------------------------------

def _next_action(state: PipelineState, ws: Path):
    tail = state.stage_history[-1] if state.stage_history else None
    if tail is None:
        return ("stage", "profile")

    stage, status = tail.stage, tail.status

    if stage == "upload":
        if status == STAGE_SUCCESS:
            return ("stage", "profile")
        return ("stop", PIPELINE_FAILED, "Upload did not succeed; pipeline not started.")

    if stage in ("profile", "discover", "plan", "generate"):
        if status == STAGE_SUCCESS:
            nxt = {
                "profile": "discover",
                "discover": "plan",
                "plan": "generate",
                "generate": "execute",
            }[stage]
            return ("stage", nxt)
        return _stop_from_status(state, stage, status)

    if stage == "execute":
        if status == STAGE_SUCCESS:
            return ("stage", "diagnose")
        return _stop_from_status(state, stage, status)

    if stage == "diagnose":
        if status != STAGE_SUCCESS:
            return _stop_from_status(state, stage, status)
        diag = _artifact(ws, state.project_id, "diagnosis")
        overall = diag.get("overall_status") if diag else ""
        if overall == DIAGNOSIS_NO_FAILURES:
            # A re-test decision gate is meaningful only after an improvement
            # actually produced changes and was re-executed. On the very first
            # diagnosis there is no improvement result to re-test, so reaching
            # the gate here would be vacuous (zero tests -> passed ->
            # no_failures removed by the generate/execute guards as well).
            if any(h.stage == "improve" for h in state.stage_history):
                return (
                    "gate", GATE_RETEST,
                    "Improved tests pass; awaiting re-test decision.",
                )
            return (
                "complete",
                "No failing tests remain; nothing to improve or re-test; pipeline complete.",
            )
        if overall == DIAGNOSIS_FAILURES_DIAGNOSED:
            rounds = state.current_improvement_round
            if rounds < state.maximum_improvement_rounds:
                return ("stage", "improve")
            return (
                "gate", GATE_RETEST,
                f"Improvement loop exhausted after {rounds} round(s) "
                f"(max {state.maximum_improvement_rounds}); awaiting re-test decision.",
            )
        return ("stop", PIPELINE_BLOCKED, f"Diagnosis overall_status={overall!r} is not usable.")

    if stage == "improve":
        if status == STAGE_EXHAUSTED:
            return (
                "gate", GATE_RETEST,
                f"Improvement made no change after {state.current_improvement_round} round(s); "
                "improvement loop exhausted.",
            )
        if status == STAGE_SUCCESS:
            return ("stage", "execute")
        if status == STAGE_BLOCKED:
            return ("stop", PIPELINE_BLOCKED, "Improvement blocked: no evidence-supported changes available.")
        return _stop_from_status(state, stage, status)

    if stage == "retest":
        if status == STAGE_SUCCESS:
            rt = _artifact(ws, state.project_id, "retest")
            rst = rt.get("status") if rt else ""
            if rst in (RETEST_FIXED, RETEST_PASSED):
                return ("complete", f"Re-test {rst}: improved tests now pass; pipeline complete.")
            if rst in (RETEST_STILL_FAILING, RETEST_REGRESSION):
                return ("gate", GATE_REPAIR, f"Re-test {rst}; awaiting source-repair decision.")
            if rst == RETEST_NO_OP:
                return ("gate", GATE_REPAIR, "Re-test was a no-op; awaiting source-repair decision.")
            return ("stop", PIPELINE_BLOCKED, f"Re-test produced unusable status: {rst!r}.")
        if status == STAGE_SKIPPED:
            return ("gate", GATE_REPAIR, "Re-test skipped by user; awaiting source-repair decision.")
        return _stop_from_status(state, stage, status)

    if stage == "repair":
        if status == STAGE_SUCCESS:
            return ("gate", GATE_APPROVAL, "Validated repair candidate awaiting approval.")
        if status == STAGE_SKIPPED:
            return ("complete", "Source repair skipped by user; pipeline complete.")
        return _stop_from_status(state, stage, status)

    if stage == "approve":
        if status == STAGE_APPROVED:
            rp, corrupt = _artifact_corruptible(ws, state.project_id, "repair")
            if corrupt:
                # A corrupt repair artifact must never fabricate completion.
                return (
                    "stop", PIPELINE_UNAVAILABLE,
                    "Repair artifact is unreadable (corrupt); the applied-repair "
                    "outcome cannot be determined.",
                )
            fv = (rp or {}).get("final_validation", {})
            fv_status = fv.get("status") if isinstance(fv, dict) else ""
            if fv_status == FINAL_VALIDATION_PASSED:
                from app.services.repair import settled_acknowledged_diagnostics

                actionable, tolerated = _split_final_validation_failures(rp or {})
                settled = settled_acknowledged_diagnostics(
                    ws, state.project_id, rp or {}
                )
                if settled and actionable:
                    actionable = [n for n in actionable if n not in settled]
                return _route_after_approval(
                    state, actionable, tolerated,
                    settled=sorted(settled), repair_artifact=rp or {},
                )
            if fv_status == FINAL_VALIDATION_FAILED:
                return ("stop", PIPELINE_FAILED, "Repair applied but final validation failed.")
            if fv_status == FINAL_VALIDATION_UNAVAILABLE:
                return ("stop", PIPELINE_UNAVAILABLE, "Repair applied but final validation is unavailable.")
            return ("complete", "Repair applied; final validation outcome not recorded.")
        if status == STAGE_UNAVAILABLE:
            return (
                "stop", PIPELINE_UNAVAILABLE,
                "Repair applied but final validation is unavailable; "
                "Resume re-runs final validation without re-applying.",
            )
        if status == STAGE_REJECTED:
            return ("stop", PIPELINE_REJECTED, "Repair approval rejected by user; source unchanged.")
        return _stop_from_status(state, stage, status)

    return ("stop", PIPELINE_FAILED, f"Unreachable stage in history: {stage!r}/{status!r}.")


def _repair_round_record(
    state: PipelineState,
    remaining: list[str] | None,
    tolerated: list[str],
    repair_artifact: dict | None,
) -> None:
    """Append one RepairRoundRecord describing the round just closed.

    Extraction is best-effort from the persisted repair artifact: a missing
    or unreadable artifact records the round with zeroed counters instead of
    failing the routing decision (counters are reporting, never gates).
    """
    from app.models.pipeline import RepairRoundRecord

    rp = repair_artifact or {}
    batch = rp.get("selected_batch")
    if isinstance(batch, list) and batch:
        candidates = [c for c in batch if isinstance(c, dict)]
    else:
        selected = rp.get("selected_candidate")
        candidates = [selected] if isinstance(selected, dict) else []
    candidate_ids = [str(c.get("candidate_id", "")) for c in candidates if c.get("candidate_id")]
    source_files = sorted({str(c.get("file_path", "")) for c in candidates if c.get("file_path")})
    attempts = rp.get("attempts")
    attempts_count = len(attempts) if isinstance(attempts, list) else 0
    passed_tests = 0
    failed_tests = 0
    fv = rp.get("final_validation")
    raw_exec = fv.get("execution_result") if isinstance(fv, dict) else None
    summary = raw_exec.get("summary") if isinstance(raw_exec, dict) else None
    if isinstance(summary, dict):
        passed_tests = int(summary.get("passed", 0) or 0)
        failed_tests = int(summary.get("failed", 0) or 0)
    state.repair_round_history.append(RepairRoundRecord(
        round=state.current_repair_round,
        candidate_ids=candidate_ids,
        source_files=source_files,
        candidate_attempts=attempts_count,
        remaining_failures=list(remaining or []),
        tolerated_failures=list(tolerated),
        passed_tests=passed_tests,
        failed_tests=failed_tests,
        stopping_reason=state.stopping_reason,
    ))


def _route_after_approval(
    state: PipelineState,
    remaining: list[str] | None,
    tolerated: list[str] | None = None,
    settled: list[str] | None = None,
    repair_artifact: dict | None = None,
) -> tuple[str, ...]:
    """Decide the next step after an approved+applied repair.

    The just-applied repair closes the current round: counters increment
    first, so `current_repair_round` counts applied repairs and never
    exceeds `maximum_repair_rounds`. Returns ("stage", "execute") to open
    a new repair round, or ("complete", reason) to finish. `remaining` is
    the sorted ACTIONABLE failing-test identity set from sandbox final
    validation (None = unreadable evidence); `tolerated` holds failures
    positively classified as incomplete scaffolds / non-behavioral smoke
    calls; `settled` holds failures positively matched to acknowledged
    generated-test diagnostics under the recorded trusted policy. Tolerated
    and settled failures are surfaced in `tolerated_test_failures`, never
    counted as passing, and never let `all_tests_passed` become True.
    `repair_artifact` (the persisted repair result) feeds the per-round
    history record; it is optional so pure routing callers stay unchanged.

    Rules, in order:
    - unreadable evidence -> finish WITHOUT claiming test success;
    - no actionable, tolerated, or settled failures -> finish successfully;
    - no actionable failures -> finish WITHOUT claiming test success
      (settled-only uses `acknowledged_generated_diagnostics`);
    - rounds exhausted -> finish WITHOUT claiming test success;
    - identical failure set to the previous round -> no progress -> finish;
    - otherwise open a new round (full re-execution on patched source).
    """
    tolerated = list(tolerated or [])
    settled = [n for n in (settled or []) if n not in tolerated]
    accounted = tolerated + settled
    state.current_repair_round += 1
    state.repairs_applied += 1
    state.tolerated_test_failures = accounted
    if remaining is not None and not remaining and not accounted:
        state.all_tests_passed = True
        state.stopping_reason = ""
        _repair_round_record(state, remaining, accounted, repair_artifact)
        return ("complete", "Repair applied and final validation passed; pipeline complete.")
    if remaining is not None and not remaining:
        state.all_tests_passed = False
        if not tolerated:
            state.stopping_reason = "acknowledged_generated_diagnostics"
            _repair_round_record(state, remaining, accounted, repair_artifact)
            return ("complete", f"Repair applied; {len(settled)} failing test(s) are "
                                "recorded generated-test diagnostics covered by the "
                                "acknowledged trusted-policy decision. No actionable "
                                "behavioral failures remain; they are NOT counted as "
                                "passing.")
        state.stopping_reason = "tolerated_incomplete_tests"
        _repair_round_record(state, remaining, accounted, repair_artifact)
        return ("complete", f"Repair applied; {len(tolerated)} failing test(s) are "
                            "incomplete scaffolds or non-behavioral smoke calls and "
                            f"{len(settled)} are acknowledged generated-test diagnostics. "
                            "No actionable behavioral failures remain; the tolerated "
                            "failures are NOT counted as passing.")
    if remaining is None:
        state.all_tests_passed = False
        state.stopping_reason = "inconclusive_evidence"
        _repair_round_record(state, remaining, accounted, repair_artifact)
        return ("complete", "Repair applied; final validation passed but remaining-test "
                            "evidence is unreadable — treating the test outcome as incomplete.")
    if state.current_repair_round >= state.maximum_repair_rounds:
        state.all_tests_passed = False
        state.stopping_reason = "iteration_limit"
        state.last_round_remaining_failures = remaining
        _repair_round_record(state, remaining, accounted, repair_artifact)
        return ("complete", f"Repair rounds exhausted ({state.current_repair_round}/"
                            f"{state.maximum_repair_rounds}); {len(remaining)} test(s) "
                            "still failing. Not all tests pass.")
    if remaining == state.last_round_remaining_failures and state.last_round_remaining_failures:
        state.all_tests_passed = False
        state.stopping_reason = "no_progress"
        state.last_round_remaining_failures = remaining
        _repair_round_record(state, remaining, accounted, repair_artifact)
        return ("complete", "Applied repair produced an identical failing-test set; "
                            "no progress justifies another round. Not all tests pass.")
    state.last_round_remaining_failures = remaining
    state.all_tests_passed = False
    state.stopping_reason = ""
    _repair_round_record(state, remaining, accounted, repair_artifact)
    return ("stage", "execute")


def _stop_from_status(state: PipelineState, stage: str, status: str):
    if status == STAGE_UNAVAILABLE:
        return ("stop", PIPELINE_UNAVAILABLE, f"{stage} is unavailable.")
    if status == STAGE_BLOCKED:
        return ("stop", PIPELINE_BLOCKED, f"{stage} is blocked.")
    return ("stop", PIPELINE_FAILED, f"{stage} failed.")


def _advance(state: PipelineState, ws: Path) -> None:
    """Run automatic stages until a gate or terminal state is reached."""
    while True:
        nxt = _next_action(state, ws)
        if nxt[0] == "stage":
            _run_stage(state, nxt[1], ws)
            continue
        if nxt[0] == "gate":
            _enter_gate(state, nxt[1], {
                GATE_RETEST: GATE_RETEST_ACTIONS,
                GATE_REPAIR: GATE_REPAIR_ACTIONS,
                GATE_APPROVAL: GATE_APPROVAL_ACTIONS,
            }[nxt[1]], nxt[2])
            return
        if nxt[0] == "complete":
            _complete(state, nxt[1])
            return
        _stop(state, nxt[1], nxt[2])  # "stop"
        return


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def start_pipeline(project_id: str, workspace: Path | None = None) -> PipelineState:
    """Create (if absent) and advance the pipeline. Idempotent."""
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    meta = ingestion.read_meta(ws, project_id)  # raises 404 for unknown project
    with _project_lock(project_id):
        existing = _load(ws, project_id)
        if existing is not None:
            _recover_if_stuck(existing, ws)
            return existing
        state = PipelineState(
            project_id=project_id,
            pipeline_id=str(uuid.uuid4()),
            current_stage="uploaded",
            maximum_improvement_rounds=min(
                config.AUTO_IMPROVEMENT_MAX_ROUNDS,
                config.AUTO_IMPROVEMENT_MAX_ROUNDS_HARD_MAX,
            ),
            maximum_repair_rounds=min(
                config.AUTO_REPAIR_MAX_ROUNDS,
                config.AUTO_REPAIR_MAX_ROUNDS_HARD_MAX,
            ),
        )
        state.stage_history.append(StageRecord(
            stage="upload", status=STAGE_SUCCESS, start_time=_now(), end_time=_now(),
            reason="Upload succeeded; pipeline started.",
            warnings=list(meta.warnings),
        ))
        state.completed_stages.append("upload")
        _persist(ws, state)
        log_event(
            logger, logging.INFO, "pipeline_started",
            project_id=project_id, pipeline_id=state.pipeline_id,
        )
        _advance(state, ws)
        _persist(ws, state)
        return state


def get_pipeline(project_id: str, workspace: Path | None = None) -> PipelineState:
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _recover_if_stuck(state, ws)
        return state


def _resume_needs_validation_retry(state: PipelineState, ws: Path) -> bool:
    """A pre-5G approve record can be APPROVED while the recorded final
    validation is unavailable. Re-running the approve stage retries final
    validation only (``approve_repair`` refuses to re-apply an applied patch,
    Phase 5G P4). Corrupt or unreadable artifacts keep the existing stop
    behavior — resume must never act on unverifiable evidence."""
    tail = state.stage_history[-1] if state.stage_history else None
    if tail is None or tail.stage != "approve" or tail.status != STAGE_APPROVED:
        return False
    artifact, corrupt = _artifact_corruptible(ws, state.project_id, "repair")
    if corrupt or artifact is None:
        return False
    fv = artifact.get("final_validation", {})
    fv_status = fv.get("status") if isinstance(fv, dict) else ""
    return fv_status == FINAL_VALIDATION_UNAVAILABLE


def resume_pipeline(project_id: str, workspace: Path | None = None) -> PipelineState:
    """Retry the last failed/unavailable stage, then continue the chain.

    Not resumable at a human gate or from a terminal state (returns state
    unchanged).
    """
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _recover_if_stuck(state, ws)
        if state.overall_status in (
            PIPELINE_WAITING_USER, PIPELINE_WAITING_APPROVAL,
            PIPELINE_COMPLETED, PIPELINE_REJECTED,
        ):
            return state
        tail = state.stage_history[-1] if state.stage_history else None
        if tail is not None and tail.status in (STAGE_FAILED, STAGE_UNAVAILABLE):
            _run_stage(state, tail.stage, ws)
        elif _resume_needs_validation_retry(state, ws):
            # Legacy pre-5G state: approval recorded APPROVED but final
            # validation is unavailable. Re-running the stage performs a
            # validation-only retry; the patch is never applied twice.
            _run_stage(state, "approve", ws)
        _advance(state, ws)
        _persist(ws, state)
        return state


def _require_gate(state: PipelineState, gate: str) -> None:
    if state.current_stage != gate or state.overall_status not in (
        PIPELINE_WAITING_USER, PIPELINE_WAITING_APPROVAL,
    ):
        raise PipelineGateError(
            f"Action requires current_stage={gate}, but the pipeline is at "
            f"{state.current_stage!r} ({state.overall_status!r})."
        )


def decide_retest(project_id: str, workspace: Path | None = None) -> PipelineState:
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _require_gate(state, GATE_RETEST)
        _run_stage(state, "retest", ws)
        _advance(state, ws)
        _persist(ws, state)
        return state


def decide_skip_retest(project_id: str, workspace: Path | None = None) -> PipelineState:
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _require_gate(state, GATE_RETEST)
        state.stage_history.append(StageRecord(
            stage="retest", status=STAGE_SKIPPED,
            start_time=_now(), end_time=_now(), reason="Re-test skipped by user.",
        ))
        state.completed_stages.append("retest")
        _advance(state, ws)
        _persist(ws, state)
        return state


def decide_repair(project_id: str, workspace: Path | None = None) -> PipelineState:
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _require_gate(state, GATE_REPAIR)
        _run_stage(state, "repair", ws)
        _advance(state, ws)
        _persist(ws, state)
        return state


def decide_skip_repair(project_id: str, workspace: Path | None = None) -> PipelineState:
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _require_gate(state, GATE_REPAIR)
        state.stage_history.append(StageRecord(
            stage="repair", status=STAGE_SKIPPED,
            start_time=_now(), end_time=_now(), reason="Source repair skipped by user.",
        ))
        state.completed_stages.append("repair")
        _advance(state, ws)
        _persist(ws, state)
        return state


def decide_approve(project_id: str, workspace: Path | None = None) -> PipelineState:
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _require_gate(state, GATE_APPROVAL)
        from app.services.repair import ensure_approval_acknowledgement

        # Design 02 §2.4 step 6: refuse a missing/stale acknowledgement BEFORE
        # any stage runs, so the conflict (409) is returned with the pipeline
        # state untouched instead of a failed stage record. Recovery
        # conditions take precedence inside the helper, exactly as they do in
        # the approval business logic.
        ensure_approval_acknowledgement(project_id, ws)
        _run_stage(state, "approve", ws)
        _advance(state, ws)
        _persist(ws, state)
        log_event(
            logger, logging.INFO, "pipeline_action_approved",
            project_id=state.project_id,
        )
        return state


def decide_acknowledge(
    project_id: str, digest: str, workspace: Path | None = None,
) -> PipelineState:
    """Explicit USER ACKNOWLEDGEMENT of generated-test diagnostics (§2.4).

    Gate-aware: only permitted at ``awaiting_repair_approval``. Records the
    server-validated acknowledgement on the pending repair artifact under the
    per-project lock and returns the (unchanged) pipeline state — the gate,
    the approval ordering, and every other stage stay exactly as they are.
    """
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _require_gate(state, GATE_APPROVAL)
        from app.services.repair import acknowledge_repair

        acknowledge_repair(project_id, digest, ws)
        log_event(
            logger, logging.INFO, "pipeline_repair_acknowledged",
            project_id=state.project_id,
        )
        return state


def decide_reject(project_id: str, workspace: Path | None = None) -> PipelineState:
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with _project_lock(project_id):
        state = _require(ws, project_id)
        _require_gate(state, GATE_APPROVAL)
        state.stage_history.append(StageRecord(
            stage="approve", status=STAGE_REJECTED,
            start_time=_now(), end_time=_now(),
            reason="Repair approval rejected by user; source unchanged.",
        ))
        state.completed_stages.append("approve")
        _advance(state, ws)
        _persist(ws, state)
        log_event(
            logger, logging.INFO, "pipeline_action_rejected",
            project_id=state.project_id,
        )
        return state