"""P6 execution-time content binding tests (Design 02 §1.2.4 / §1.4 item 6).

Covers host-side pre/post-run hashing at the execution boundary, the execution
identity `(run_id, tests_rel_path, content_sha256)`, verification against P1-P3
records for P4 file-scoped identities, fail-closed downgrades for stale /
missing / ambiguous evidence, legacy compatibility, and additive RepairResult
metadata. Strategy A remains the only active policy; no production decision
path consults these helpers.
"""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from app.execution import runner
from app.execution.runner import execute_tests
from app.models.execution import (
    ExecutedTestFile,
    STATUS_PASSED,
    STATUS_TIMEOUT,
    TestExecutionResult as ExecutionResult,
    TestFileResult as FileResult,
    TestFunctionResult as FunctionResult,
)
from app.models.repair import (
    ACK_NOT_REQUIRED,
    PROVENANCE_ORIGIN_USER,
    RepairResult,
)
from app.models.test_generation import (
    ASSET_ORIGIN_USER,
    PLATFORM_ORIGIN_DETERMINISTIC,
    GenerationLedgerEntry,
    MergeMapEntry,
    compute_asset_id,
)
from app.services import project_ingestion as ingestion
from app.services.repair import (
    FileScopedProvenance,
    _apply_trusted_decision_metadata,
    bind_file_scoped_provenance,
    evaluate_bound_trusted_candidate,
    load_bound_file_scoped_provenance,
)

USER_FILE = "user_test_calc.py"
AI_FILE = "test_calc_ai.py"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_results(*rows):
    return [
        FileResult(
            file_path=path,
            status=status,
            test_functions=[
                FunctionResult(test_function=func, status=status)
                for func in funcs
            ],
        )
        for path, status, funcs in rows
    ]


def _exec_result(*, run_id="run-1", rows=(), file_results=None):
    return ExecutionResult(
        project_id="proj",
        overall_status=STATUS_PASSED,
        run_id=run_id,
        executed_files=[
            ExecutedTestFile(tests_rel_path=path, content_sha256=digest)
            for path, digest in rows
        ],
        file_results=list(file_results or []),
    )


def _prov(by_path, hashes=None, conflicts=(), missing=()):
    return FileScopedProvenance(
        by_path=dict(by_path),
        content_sha256=dict(
            hashes if hashes is not None else {p: "a" * 64 for p in by_path}
        ),
        conflicts=tuple(conflicts),
        missing=tuple(missing),
    )


def _fake_docker(monkeypatch, *, returncode=0, stdout="", timed_out=False, mutate=None):
    def fake_docker_run(**kwargs):
        if mutate is not None:
            mutate(Path(kwargs["test_path"]))
        return returncode, stdout, "", 0.1, timed_out

    monkeypatch.setattr(runner, "_docker_available", lambda *a, **k: True)
    monkeypatch.setattr(runner, "_ensure_image", lambda image: None)
    monkeypatch.setattr(runner, "_docker_run", fake_docker_run)


# ---------------------------------------------------------------------------
# Execution boundary: runner binds host-side hashes around the run
# ---------------------------------------------------------------------------


def test_successful_run_binds_exact_host_side_hashes(monkeypatch, tmp_path):
    test_dir = tmp_path / "tests"
    (test_dir / "sub").mkdir(parents=True)
    (test_dir / "test_calc.py").write_bytes(b"def test_add():\n    assert True\n")
    (test_dir / "sub" / "test_nested.py").write_bytes(b"def test_nested():\n    pass\n")
    _fake_docker(
        monkeypatch,
        stdout="test_calc.py::test_add PASSED\n",
    )
    result = execute_tests(test_dir, "proj")
    assert result.run_id
    assert result.executed_files == [
        ExecutedTestFile(
            tests_rel_path="sub/test_nested.py",
            content_sha256=_sha(b"def test_nested():\n    pass\n"),
        ),
        ExecutedTestFile(
            tests_rel_path="test_calc.py",
            content_sha256=_sha(b"def test_add():\n    assert True\n"),
        ),
    ]
    assert not [w for w in result.warnings if "content-bound" in w]


def test_content_change_during_run_is_not_bound(monkeypatch, tmp_path):
    test_dir = tmp_path / "tests"
    test_dir.mkdir()
    (test_dir / "test_calc.py").write_bytes(b"original")

    def mutate(path):
        (path / "test_calc.py").write_bytes(b"tampered during run")

    _fake_docker(
        monkeypatch,
        stdout="test_calc.py::test_add PASSED\n",
        mutate=mutate,
    )
    result = execute_tests(test_dir, "proj")
    assert result.run_id
    assert result.executed_files == []
    assert any("changed during execution" in w for w in result.warnings)


def test_file_deleted_during_run_is_not_bound(monkeypatch, tmp_path):
    test_dir = tmp_path / "tests"
    test_dir.mkdir()
    (test_dir / "test_calc.py").write_bytes(b"original")

    def mutate(path):
        (path / "test_calc.py").unlink()

    _fake_docker(monkeypatch, mutate=mutate)
    result = execute_tests(test_dir, "proj")
    assert result.executed_files == []
    assert any("changed during execution" in w for w in result.warnings)


def test_file_appearing_during_run_is_not_bound(monkeypatch, tmp_path):
    test_dir = tmp_path / "tests"
    test_dir.mkdir()
    (test_dir / "test_calc.py").write_bytes(b"original")

    def mutate(path):
        (path / "test_new.py").write_bytes(b"new during run")

    _fake_docker(monkeypatch, mutate=mutate)
    result = execute_tests(test_dir, "proj")
    assert [row.tests_rel_path for row in result.executed_files] == ["test_calc.py"]
    assert any("appeared during execution" in w for w in result.warnings)


def test_timed_out_run_still_carries_verified_binding(monkeypatch, tmp_path):
    test_dir = tmp_path / "tests"
    test_dir.mkdir()
    (test_dir / "test_calc.py").write_bytes(b"def test_add():\n    pass\n")
    _fake_docker(monkeypatch, timed_out=True)
    result = execute_tests(test_dir, "proj", timeout=1)
    assert result.overall_status == STATUS_TIMEOUT
    assert result.run_id
    assert result.executed_files == [
        ExecutedTestFile(
            tests_rel_path="test_calc.py",
            content_sha256=_sha(b"def test_add():\n    pass\n"),
        )
    ]
    assert any("timed out" in w for w in result.warnings)


def test_legacy_execution_artifact_has_no_binding():
    legacy = ExecutionResult.model_validate_json(
        json.dumps({"project_id": "proj", "overall_status": "passed"})
    )
    assert legacy.run_id == ""
    assert legacy.executed_files == []


# ---------------------------------------------------------------------------
# Verification against persisted records (P6 -> P5 fail-closed)
# ---------------------------------------------------------------------------


def test_record_written_before_content_change_is_stale():
    content = b"def test_add():\n    assert True\n"
    old_record = _sha(b"def test_add():\n    assert False\n")
    baseline = {(USER_FILE, "test_add"): "failed"}
    candidate = {(USER_FILE, "test_add"): "passed"}
    provenance = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER}, hashes={USER_FILE: old_record},
    )
    exec_result = _exec_result(rows=[(USER_FILE, _sha(content))])
    decision, evidence, binding, bound = evaluate_bound_trusted_candidate(
        run_usable=True,
        exec_result=exec_result,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
    )
    assert binding.complete is False
    assert binding.stale == (USER_FILE,)
    assert decision.decision == "a_fallback"
    assert decision.flags == ("provenance_insufficient", "trusted_evidence_absent")
    assert evidence.trusted_evidence_present is False


def test_matching_content_hash_enables_trusted_acceptance():
    content = b"def test_add():\n    assert True\n"
    digest = _sha(content)
    baseline = {(USER_FILE, "test_add"): "failed"}
    candidate = {(USER_FILE, "test_add"): "passed"}
    provenance = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER}, hashes={USER_FILE: digest},
    )
    exec_result = _exec_result(rows=[(USER_FILE, digest)])
    decision, evidence, binding, bound = evaluate_bound_trusted_candidate(
        run_usable=True,
        exec_result=exec_result,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
    )
    assert binding.complete is True
    assert binding.verified == {USER_FILE: digest}
    assert decision.decision == "accept"
    assert evidence.trusted_transitions == ((USER_FILE, "test_add"),)


def test_missing_executed_hash_forces_a_fallback():
    digest = _sha(b"def test_add():\n    assert True\n")
    provenance = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER}, hashes={USER_FILE: digest},
    )
    decision, _, binding, _bound = evaluate_bound_trusted_candidate(
        run_usable=True,
        exec_result=_exec_result(rows=[]),
        baseline={(USER_FILE, "test_add"): "failed"},
        candidate={(USER_FILE, "test_add"): "passed"},
        provenance=provenance,
        linked_test_functions=["test_add"],
    )
    assert binding.complete is False
    assert binding.unbound == (USER_FILE,)
    assert decision.decision == "a_fallback"


def test_unrecorded_executed_file_forces_a_fallback():
    digest = _sha(b"def test_add():\n    assert True\n")
    provenance = _prov(
        {USER_FILE: "unknown_legacy"},
        hashes={},
        missing=(USER_FILE,),
    )
    decision, _, binding, _bound = evaluate_bound_trusted_candidate(
        run_usable=True,
        exec_result=_exec_result(rows=[(USER_FILE, digest)]),
        baseline={(USER_FILE, "test_add"): "failed"},
        candidate={(USER_FILE, "test_add"): "passed"},
        provenance=provenance,
        linked_test_functions=["test_add"],
    )
    assert binding.complete is False
    assert binding.unrecorded == (USER_FILE,)
    assert decision.decision == "a_fallback"


def test_duplicate_conflicting_hashes_are_ambiguous():
    first = _sha(b"first")
    second = _sha(b"second")
    provenance = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER}, hashes={USER_FILE: first},
    )
    exec_result = _exec_result(
        rows=[(USER_FILE, first), (USER_FILE, second)],
    )
    bound, binding = bind_file_scoped_provenance(
        provenance, exec_result, [USER_FILE],
    )
    assert binding.complete is False
    assert binding.ambiguous == (USER_FILE,)
    assert bound.records_complete is False
    assert bound.by_path[USER_FILE] == "unknown_legacy"


def test_unsafe_or_unusable_identity_is_unbound():
    provenance = _prov({USER_FILE: PROVENANCE_ORIGIN_USER})
    exec_result = _exec_result(rows=[(USER_FILE, "not-a-hash")])
    bound, binding = bind_file_scoped_provenance(
        provenance,
        exec_result,
        ["../escape.py", "/abs/test_x.py", USER_FILE],
    )
    assert binding.complete is False
    assert USER_FILE in binding.unbound
    assert "../escape.py" in binding.unbound
    assert bound.by_path[USER_FILE] == "unknown_legacy"


def test_stale_provenance_downgrade_is_a_conflict():
    stale_hash = "b" * 64
    provenance = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER}, hashes={USER_FILE: stale_hash},
    )
    bound, binding = bind_file_scoped_provenance(
        provenance, _exec_result(rows=[(USER_FILE, "c" * 64)]), [USER_FILE],
    )
    assert binding.stale == (USER_FILE,)
    assert bound.by_path[USER_FILE] == "unknown_legacy"
    assert USER_FILE in bound.conflicts
    assert bound.records_complete is False
    assert bound.content_sha256 == {}


# ---------------------------------------------------------------------------
# P4 identities + P1-P3 persisted records
# ---------------------------------------------------------------------------


def _write_artifact(ws, pid, *, merge=None, ledger=None, files=(), merged=()):
    merge_map = []
    if merge is not None:
        merge_map = [{
            "merged_name": merge[0],
            "source_rel_path": merge[1],
            "asset_id": compute_asset_id(pid, ASSET_ORIGIN_USER, merge[1]),
            "content_sha256": merge[2],
        }]
    ledger_rows = []
    if ledger is not None:
        ledger_rows = [{
            "tests_rel_path": ledger[0],
            "content_sha256": ledger[1],
            "origin": ledger[2],
        }]
    payload = {
        "schema_version": 1,
        "project_id": pid,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": list(files),
        "merged_user_files": list(merged),
        "merge_map": merge_map,
        "generation_ledger": ledger_rows,
    }
    ingestion.save_test_generation(ws, json.dumps(payload))


def test_load_bound_provenance_uses_p4_file_scoped_identities(_workspace):
    pid = ingestion.save_upload([("calc.py", b"x = 1\n")], _workspace).project_id
    user_digest = _sha(b"def test_add():\n    assert True\n")
    ai_digest = _sha(b"def test_log():\n    assert True\n")
    _write_artifact(
        _workspace,
        pid,
        merge=(USER_FILE, "tests/test_calc.py", user_digest),
        ledger=(AI_FILE, ai_digest, PLATFORM_ORIGIN_DETERMINISTIC),
        merged=(USER_FILE,),
        files=[{
            "file_path": AI_FILE,
            "content": "",
            "origin": PLATFORM_ORIGIN_DETERMINISTIC,
        }],
    )
    exec_result = _exec_result(
        rows=[(USER_FILE, user_digest), (AI_FILE, ai_digest)],
        file_results=_file_results(
            (USER_FILE, "passed", ["test_add"]),
            (f"{AI_FILE}::TestAI", "passed", ["test_log"]),
        ),
    )
    provenance, binding = load_bound_file_scoped_provenance(
        _workspace, pid, exec_result,
    )
    assert binding.complete is True
    assert binding.verified == {AI_FILE: ai_digest, USER_FILE: user_digest}
    assert provenance.records_complete is True
    assert provenance.by_path[USER_FILE] == PROVENANCE_ORIGIN_USER
    assert provenance.by_path[AI_FILE] == PLATFORM_ORIGIN_DETERMINISTIC


def test_load_bound_provenance_downgrades_stale_artifact(_workspace):
    pid = ingestion.save_upload([("calc.py", b"x = 1\n")], _workspace).project_id
    recorded = _sha(b"old bytes")
    executed = _sha(b"new bytes")
    _write_artifact(
        _workspace,
        pid,
        merge=(USER_FILE, "tests/test_calc.py", recorded),
        merged=(USER_FILE,),
    )
    exec_result = _exec_result(
        rows=[(USER_FILE, executed)],
        file_results=_file_results((USER_FILE, "passed", ["test_add"])),
    )
    provenance, binding = load_bound_file_scoped_provenance(
        _workspace, pid, exec_result,
    )
    assert binding.complete is False
    assert binding.stale == (USER_FILE,)
    assert provenance.by_path[USER_FILE] == "unknown_legacy"
    assert provenance.records_complete is False


def test_legacy_project_without_records_stays_unknown(_workspace):
    pid = ingestion.save_upload([("calc.py", b"x = 1\n")], _workspace).project_id
    digest = _sha(b"def test_add():\n    pass\n")
    exec_result = _exec_result(
        rows=[(USER_FILE, digest)],
        file_results=_file_results((USER_FILE, "passed", ["test_add"])),
    )
    provenance, binding = load_bound_file_scoped_provenance(
        _workspace, pid, exec_result,
    )
    assert binding.complete is False
    assert binding.unrecorded == (USER_FILE,)
    assert provenance.by_path[USER_FILE] == "unknown_legacy"
    assert provenance.records_complete is False


# ---------------------------------------------------------------------------
# Additive result metadata
# ---------------------------------------------------------------------------


def test_metadata_records_run_id_and_evidence_files():
    digest = _sha(b"def test_add():\n    assert True\n")
    baseline = {(USER_FILE, "test_add"): "failed"}
    candidate = {(USER_FILE, "test_add"): "passed"}
    provenance = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER}, hashes={USER_FILE: digest},
    )
    exec_result = _exec_result(run_id="run-xyz", rows=[(USER_FILE, digest)])
    decision, evidence, binding, bound = evaluate_bound_trusted_candidate(
        run_usable=True,
        exec_result=exec_result,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
    )
    updated = _apply_trusted_decision_metadata(
        RepairResult(project_id="proj", created_at=datetime.now(timezone.utc)),
        decision=decision,
        evidence=evidence,
        baseline=baseline,
        candidate=candidate,
        provenance=bound,
        execution_binding=binding,
    )
    assert updated.execution_run_id == "run-xyz"
    assert updated.evidence_files == [
        ExecutedTestFile(tests_rel_path=USER_FILE, content_sha256=digest),
    ]
    assert updated.ack_state == ACK_NOT_REQUIRED
    reloaded = RepairResult.model_validate_json(updated.model_dump_json())
    assert reloaded == updated


def test_legacy_repair_result_defaults_for_binding_fields():
    result = RepairResult(
        project_id="proj", created_at=datetime.now(timezone.utc),
    )
    assert result.execution_run_id == ""
    assert result.evidence_files == []
    legacy = RepairResult.model_validate_json(json.dumps({
        "schema_version": 1,
        "project_id": "proj",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }))
    assert legacy.execution_run_id == ""
    assert legacy.evidence_files == []
