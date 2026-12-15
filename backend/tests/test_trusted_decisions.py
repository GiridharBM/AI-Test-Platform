"""P5 provenance-aware trusted-decision tests (Design 02 §1-§4).

Covers the §3.2 truth table, provenance resolution from P2/P3 artifacts,
file-scoped regression/transition evidence, diagnostics, and the additive
RepairResult metadata. Strategy A remains the only active policy: these tests
exercise the decision layer directly and must not flip production behavior.
"""

import inspect
import itertools
import json
from datetime import datetime, timezone

import pytest

from app.models.repair import (
    ACK_NOT_REQUIRED,
    ACK_REQUIRED,
    APPROVAL_PENDING,
    APPLICATION_NOT_APPLIED,
    PROVENANCE_ORIGIN_USER,
    REPAIR_BLOCKED,
    FileScopedStatus,
    FileScopedTestRef,
    RepairDiagnostic,
    RepairResult,
    TRUSTED_DECISION_ACCEPT,
    TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS,
    TRUSTED_DECISION_A_FALLBACK,
    TRUSTED_DECISION_INCONCLUSIVE,
    TRUSTED_DECISION_REJECT,
    TRUSTED_FLAG_PROVENANCE_INSUFFICIENT,
    TRUSTED_FLAG_TARGET_RESOLUTION_AMBIGUOUS,
    TRUSTED_FLAG_TRUSTED_EVIDENCE_ABSENT,
    TRUSTED_POLICY_VERSION,
    TRUSTED_REASON_NO_TRUSTED_TRANSITION,
    TRUSTED_REASON_TRUSTED_REGRESSION,
)
from app.models.test_generation import (
    ASSET_ORIGIN_USER,
    PLATFORM_ORIGIN_AI,
    PLATFORM_ORIGIN_DETERMINISTIC,
    GenerationLedgerEntry,
    MergeMapEntry,
    compute_asset_id,
)
from app.services import project_ingestion as ingestion
from app.services.repair import (
    FileScopedProvenance,
    _apply_trusted_decision_metadata,
    _compute_provenance_digest,
    _file_scoped_evidence,
    _file_scoped_regression_keys,
    _link_file_scoped_targets,
    _resolve_file_scoped_provenance,
    decide_trusted_repair,
    evaluate_trusted_candidate,
    load_file_scoped_provenance,
)

PASSED = "passed"
FAILED = "failed"
SKIPPED = "skipped"
ERROR = "error"

USER_FILE = "user_test_calc.py"
AI_FILE = "test_calc_ai.py"
PID = "proj"


def _prov(mapping, hashes=None, conflicts=(), missing=()):
    return FileScopedProvenance(
        by_path=dict(mapping),
        content_sha256=dict(
            hashes if hashes is not None
            else {path: "a" * 64 for path in mapping}
        ),
        conflicts=tuple(conflicts),
        missing=tuple(missing),
    )


def _merge(merged_name, source_rel_path, content_sha256="a" * 64, project_id=PID):
    return MergeMapEntry(
        merged_name=merged_name,
        source_rel_path=source_rel_path,
        asset_id=compute_asset_id(project_id, ASSET_ORIGIN_USER, source_rel_path),
        content_sha256=content_sha256,
    )


def _ledger(path, origin=PLATFORM_ORIGIN_DETERMINISTIC, content_sha256="b" * 64):
    return GenerationLedgerEntry(
        tests_rel_path=path,
        content_sha256=content_sha256,
        origin=origin,
    )


def _write_artifact(ws, pid, *, merge_map=(), merged=(), ledger=(), files=()):
    payload = {
        "schema_version": 1,
        "project_id": pid,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": list(files),
        "merged_user_files": list(merged),
        "merge_map": [
            entry.model_dump() if hasattr(entry, "model_dump") else entry
            for entry in merge_map
        ],
        "generation_ledger": [
            entry.model_dump() if hasattr(entry, "model_dump") else entry
            for entry in ledger
        ],
    }
    ingestion.save_test_generation(ws, json.dumps(payload))


# ---------------------------------------------------------------------------
# §3.2 truth table
# ---------------------------------------------------------------------------


def test_unusable_run_is_inconclusive_for_all_inputs():
    for bits in itertools.product([False, True], repeat=5):
        provenance_complete, evidence_present, transition, regression, generated = bits
        decision = decide_trusted_repair(
            run_usable=False,
            provenance_complete=provenance_complete,
            trusted_evidence_present=evidence_present,
            trusted_transition=transition,
            trusted_regression=regression,
            generated_regression=generated,
            a_decision=TRUSTED_DECISION_ACCEPT,
        )
        assert decision.decision == TRUSTED_DECISION_INCONCLUSIVE
        assert decision.reason == ""
        assert decision.flags == ()


def test_rows_1_to_24_always_fall_back_to_strategy_a():
    seen = 0
    for provenance_complete, evidence_present, transition, regression, generated in (
        itertools.product([False, True], repeat=5)
    ):
        if provenance_complete and evidence_present:
            continue
        expected_flags = []
        if not provenance_complete:
            expected_flags.append(TRUSTED_FLAG_PROVENANCE_INSUFFICIENT)
        if not evidence_present:
            expected_flags.append(TRUSTED_FLAG_TRUSTED_EVIDENCE_ABSENT)
        decision = decide_trusted_repair(
            run_usable=True,
            provenance_complete=provenance_complete,
            trusted_evidence_present=evidence_present,
            trusted_transition=transition,
            trusted_regression=regression,
            generated_regression=generated,
            a_decision=TRUSTED_DECISION_REJECT,
        )
        assert decision.decision == TRUSTED_DECISION_A_FALLBACK
        assert list(decision.flags) == expected_flags
        assert decision.reason == ""
        assert decision.a_decision == TRUSTED_DECISION_REJECT
        seen += 1
    assert seen == 24


@pytest.mark.parametrize(
    ("transition", "regression", "generated", "expected", "reason"),
    [
        (False, False, False, TRUSTED_DECISION_REJECT, TRUSTED_REASON_NO_TRUSTED_TRANSITION),
        (False, False, True, TRUSTED_DECISION_REJECT, TRUSTED_REASON_NO_TRUSTED_TRANSITION),
        (False, True, False, TRUSTED_DECISION_REJECT, TRUSTED_REASON_TRUSTED_REGRESSION),
        (False, True, True, TRUSTED_DECISION_REJECT, TRUSTED_REASON_TRUSTED_REGRESSION),
        (True, False, False, TRUSTED_DECISION_ACCEPT, ""),
        (True, False, True, TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS, ""),
        (True, True, False, TRUSTED_DECISION_REJECT, TRUSTED_REASON_TRUSTED_REGRESSION),
        (True, True, True, TRUSTED_DECISION_REJECT, TRUSTED_REASON_TRUSTED_REGRESSION),
    ],
)
def test_rows_25_to_32_use_trusted_file_scoped_evidence(
    transition, regression, generated, expected, reason,
):
    decision = decide_trusted_repair(
        run_usable=True,
        provenance_complete=True,
        trusted_evidence_present=True,
        trusted_transition=transition,
        trusted_regression=regression,
        generated_regression=generated,
        a_decision=TRUSTED_DECISION_ACCEPT,
    )
    assert decision.decision == expected
    assert decision.reason == reason
    assert decision.flags == ()


def test_decision_signatures_cannot_receive_expected_fix_metadata():
    for function in (decide_trusted_repair, evaluate_trusted_candidate):
        names = [p.name.lower() for p in inspect.signature(function).parameters.values()]
        assert names
        for name in names:
            assert "expected" not in name
            assert "label" not in name


# ---------------------------------------------------------------------------
# Provenance resolution (P2 merge map + P3 ledger)
# ---------------------------------------------------------------------------


def test_resolver_assigns_explicit_origins_and_marks_gaps():
    merge_map = {USER_FILE: _merge(USER_FILE, "tests/test_calc.py")}
    ledger = {"test_calc_ai.py": _ledger("test_calc_ai.py", PLATFORM_ORIGIN_AI)}
    provenance = _resolve_file_scoped_provenance(
        merge_map,
        ledger,
        [USER_FILE, "./test_calc_ai.py", "untracked_test.py", "../escape.py"],
    )
    assert provenance.by_path[USER_FILE] == PROVENANCE_ORIGIN_USER
    assert provenance.by_path["test_calc_ai.py"] == PLATFORM_ORIGIN_AI
    assert provenance.by_path["untracked_test.py"] == "unknown_legacy"
    assert provenance.by_path["../escape.py"] == "unknown_legacy"
    assert provenance.missing == ("untracked_test.py",)
    assert provenance.conflicts == ("../escape.py",)
    assert provenance.records_complete is False


def test_resolver_marks_dual_records_as_conflict_never_trust():
    merge_map = {USER_FILE: _merge(USER_FILE, "tests/test_calc.py")}
    ledger = {USER_FILE: _ledger(USER_FILE, PLATFORM_ORIGIN_DETERMINISTIC)}
    provenance = _resolve_file_scoped_provenance(merge_map, ledger, [USER_FILE])
    assert provenance.by_path[USER_FILE] == "unknown_legacy"
    assert USER_FILE in provenance.conflicts
    assert provenance.records_complete is False


def test_resolver_treats_missing_artifacts_as_legacy_unknown():
    provenance = _resolve_file_scoped_provenance(None, None, [USER_FILE])
    assert provenance.by_path == {USER_FILE: "unknown_legacy"}
    assert provenance.records_complete is False


def test_loader_without_artifacts_marks_every_file_unknown(_workspace):
    pid = ingestion.save_upload([("calc.py", b"x = 1\n")], _workspace).project_id
    provenance = load_file_scoped_provenance(
        _workspace, pid, ["tests/test_calc.py"],
    )
    assert provenance.by_path == {"tests/test_calc.py": "unknown_legacy"}
    assert provenance.missing == ("tests/test_calc.py",)
    assert provenance.records_complete is False


def test_loader_reads_valid_artifact_records(_workspace):
    pid = ingestion.save_upload([("calc.py", b"x = 1\n")], _workspace).project_id
    merge = _merge(USER_FILE, "tests/test_calc.py", project_id=pid)
    ai = _ledger(AI_FILE, PLATFORM_ORIGIN_AI)
    _write_artifact(
        _workspace,
        pid,
        merge_map=[merge],
        merged=[USER_FILE],
        ledger=[ai],
        files=[{"file_path": AI_FILE, "content": "", "origin": PLATFORM_ORIGIN_AI}],
    )
    provenance = load_file_scoped_provenance(
        _workspace, pid, [USER_FILE, AI_FILE],
    )
    assert provenance.by_path[USER_FILE] == PROVENANCE_ORIGIN_USER
    assert provenance.by_path[AI_FILE] == PLATFORM_ORIGIN_AI
    assert provenance.records_complete is True
    assert provenance.content_sha256[USER_FILE] == merge.content_sha256


def test_loader_fails_closed_on_corrupt_artifact(_workspace):
    pid = ingestion.save_upload([("calc.py", b"x = 1\n")], _workspace).project_id
    meta = ingestion.project_dir(_workspace, pid) / ".meta"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "test_generation.json").write_text("{not json", encoding="utf-8")
    provenance = load_file_scoped_provenance(
        _workspace, pid, [USER_FILE, AI_FILE],
    )
    assert set(provenance.by_path.values()) == {"unknown_legacy"}
    assert provenance.conflicts == (AI_FILE, USER_FILE)
    assert provenance.records_complete is False


def test_loader_marks_dual_map_records_as_conflict(_workspace):
    pid = ingestion.save_upload([("calc.py", b"x = 1\n")], _workspace).project_id
    merge = _merge(USER_FILE, "tests/test_calc.py", project_id=pid)
    ledger = _ledger(USER_FILE, PLATFORM_ORIGIN_DETERMINISTIC)
    _write_artifact(
        _workspace,
        pid,
        merge_map=[merge],
        merged=[USER_FILE],
        ledger=[ledger],
        files=[{
            "file_path": USER_FILE,
            "content": "",
            "origin": PLATFORM_ORIGIN_DETERMINISTIC,
        }],
    )
    provenance = load_file_scoped_provenance(_workspace, pid, [USER_FILE])
    assert provenance.by_path[USER_FILE] == "unknown_legacy"
    assert provenance.conflicts == (USER_FILE,)
    assert provenance.records_complete is False


# ---------------------------------------------------------------------------
# File-scoped evidence
# ---------------------------------------------------------------------------


def test_regression_rule_matches_strategy_a_semantics():
    baseline = {
        ("a.py", "passed_fail"): PASSED,
        ("a.py", "failed_fail"): FAILED,
        ("a.py", "skipped_fail"): SKIPPED,
        ("a.py", "passed_skip"): PASSED,
        ("a.py", "passed_error"): PASSED,
        ("a.py", "passed_pass"): PASSED,
        ("a.py", "failed_pass"): FAILED,
    }
    candidate = {
        ("a.py", "passed_fail"): FAILED,
        ("a.py", "failed_fail"): FAILED,
        ("a.py", "skipped_fail"): FAILED,
        ("a.py", "passed_skip"): SKIPPED,
        ("a.py", "passed_error"): ERROR,
        ("a.py", "passed_pass"): PASSED,
        ("a.py", "failed_pass"): PASSED,
        ("a.py", "new_fail"): FAILED,
    }
    assert _file_scoped_regression_keys(baseline, candidate) == {
        ("a.py", "passed_fail"),
        ("a.py", "passed_skip"),
        ("a.py", "passed_error"),
        ("a.py", "new_fail"),
    }


def test_link_matches_class_and_parametrized_variants_within_one_file():
    keys = {
        ("test_calc.py", "TestCalc::test_add"),
        ("test_calc.py", "test_add[a]"),
        ("test_calc.py", "test_addition"),
    }
    linked, ok = _link_file_scoped_targets(keys, ["test_add"])
    assert linked == {
        ("test_calc.py", "TestCalc::test_add"),
        ("test_calc.py", "test_add[a]"),
    }
    assert ok is True


def test_link_fails_closed_for_unknown_and_cross_file_names():
    assert _link_file_scoped_targets({("a.py", "test_x")}, ["test_missing"]) == (
        frozenset(), False,
    )
    linked, ok = _link_file_scoped_targets(
        {("a.py", "test_x"), ("b.py", "test_x")}, ["test_x"],
    )
    assert linked == frozenset()
    assert ok is False


def test_evidence_separates_trusted_and_generated_regressions():
    baseline = {
        (USER_FILE, "test_add"): FAILED,
        (AI_FILE, "test_log"): PASSED,
    }
    candidate = {
        (USER_FILE, "test_add"): PASSED,
        (AI_FILE, "test_log"): FAILED,
    }
    provenance = _prov({
        USER_FILE: PROVENANCE_ORIGIN_USER,
        AI_FILE: PLATFORM_ORIGIN_AI,
    })
    evidence = _file_scoped_evidence(
        baseline, candidate, {(USER_FILE, "test_add")}, provenance.by_path,
    )
    assert evidence.any_target_transition is True
    assert evidence.any_regression is True
    assert evidence.trusted_transitions == ((USER_FILE, "test_add"),)
    assert evidence.trusted_regressions == ()
    assert evidence.generated_regressions == ((AI_FILE, "test_log"),)
    assert evidence.trusted_evidence_present is True


# ---------------------------------------------------------------------------
# End-to-end decision layer
# ---------------------------------------------------------------------------


def test_trusted_transition_accepts():
    baseline = {(USER_FILE, "test_add"): FAILED}
    candidate = {(USER_FILE, "test_add"): PASSED}
    provenance = _prov({USER_FILE: PROVENANCE_ORIGIN_USER})
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    assert decision.decision == TRUSTED_DECISION_ACCEPT
    assert decision.reason == ""
    assert decision.flags == ()
    assert evidence.trusted_transitions == ((USER_FILE, "test_add"),)


def test_execution_binding_unverified_forces_a_fallback():
    baseline = {(USER_FILE, "test_add"): FAILED}
    candidate = {(USER_FILE, "test_add"): PASSED}
    decision, _ = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=_prov({USER_FILE: PROVENANCE_ORIGIN_USER}),
        linked_test_functions=["test_add"],
    )
    assert decision.decision == TRUSTED_DECISION_A_FALLBACK
    assert decision.a_decision == TRUSTED_DECISION_ACCEPT
    assert decision.flags == (TRUSTED_FLAG_PROVENANCE_INSUFFICIENT,)


def test_trusted_regression_rejects_even_when_a_generated_test_now_passes():
    baseline = {
        (USER_FILE, "test_const"): PASSED,
        (AI_FILE, "test_helper"): FAILED,
    }
    candidate = {
        (USER_FILE, "test_const"): FAILED,
        (AI_FILE, "test_helper"): PASSED,
    }
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=_prov({
            USER_FILE: PROVENANCE_ORIGIN_USER,
            AI_FILE: PLATFORM_ORIGIN_AI,
        }),
        linked_test_functions=["test_const"],
        execution_binding_verified=True,
    )
    assert decision.decision == TRUSTED_DECISION_REJECT
    assert decision.reason == TRUSTED_REASON_TRUSTED_REGRESSION
    assert evidence.trusted_regressions == ((USER_FILE, "test_const"),)
    assert evidence.trusted_transitions == ()


def test_generated_regression_yields_accept_with_diagnostics():
    baseline = {
        (USER_FILE, "test_add"): FAILED,
        (AI_FILE, "test_log"): PASSED,
    }
    candidate = {
        (USER_FILE, "test_add"): PASSED,
        (AI_FILE, "test_log"): FAILED,
    }
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=_prov({
            USER_FILE: PROVENANCE_ORIGIN_USER,
            AI_FILE: PLATFORM_ORIGIN_AI,
        }),
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    assert decision.decision == TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS
    assert evidence.generated_regressions == ((AI_FILE, "test_log"),)


def test_ambiguous_cross_file_target_name_falls_back_with_flag():
    baseline = {
        (USER_FILE, "test_add"): PASSED,
        (AI_FILE, "test_add"): FAILED,
    }
    candidate = {
        (USER_FILE, "test_add"): FAILED,
        (AI_FILE, "test_add"): PASSED,
    }
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=_prov({
            USER_FILE: PROVENANCE_ORIGIN_USER,
            AI_FILE: PLATFORM_ORIGIN_AI,
        }),
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    assert decision.decision == TRUSTED_DECISION_A_FALLBACK
    assert TRUSTED_FLAG_TARGET_RESOLUTION_AMBIGUOUS in decision.flags
    assert evidence.trusted_evidence_present is False


def test_incomplete_provenance_forces_a_fallback_with_trusted_evidence():
    baseline = {(USER_FILE, "test_add"): FAILED}
    candidate = {(USER_FILE, "test_add"): PASSED}
    provenance = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER, AI_FILE: "unknown_legacy"},
        missing=(AI_FILE,),
    )
    decision, _ = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    assert decision.decision == TRUSTED_DECISION_A_FALLBACK
    assert decision.flags == (TRUSTED_FLAG_PROVENANCE_INSUFFICIENT,)


# ---------------------------------------------------------------------------
# Additive metadata (RepairResult)
# ---------------------------------------------------------------------------


def _result():
    return RepairResult(project_id="proj", created_at=datetime.now(timezone.utc))


def test_metadata_is_additive_and_preserves_active_fields():
    baseline = {
        (USER_FILE, "test_add"): FAILED,
        (AI_FILE, "test_log"): PASSED,
    }
    candidate = {
        (USER_FILE, "test_add"): PASSED,
        (AI_FILE, "test_log"): FAILED,
    }
    provenance = _prov({
        USER_FILE: PROVENANCE_ORIGIN_USER,
        AI_FILE: PLATFORM_ORIGIN_AI,
    })
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    original = _result()
    updated = _apply_trusted_decision_metadata(
        original,
        decision=decision,
        evidence=evidence,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
    )
    assert updated is not original
    assert updated.status == original.status == REPAIR_BLOCKED
    assert updated.approval_state == original.approval_state == APPROVAL_PENDING
    assert updated.application_state == APPLICATION_NOT_APPLIED
    assert original.application_state == APPLICATION_NOT_APPLIED
    assert updated.attempts == []
    assert updated.selected_candidate is None
    assert updated.policy_version == TRUSTED_POLICY_VERSION
    assert updated.trusted_decision == TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS
    assert updated.trusted_decision_flags == []
    assert updated.file_scoped_baseline == [
        FileScopedStatus(tests_rel_path=AI_FILE, test_function="test_log", status=PASSED),
        FileScopedStatus(tests_rel_path=USER_FILE, test_function="test_add", status=FAILED),
    ]
    assert updated.file_scoped_targets == [
        FileScopedTestRef(tests_rel_path=USER_FILE, test_function="test_add"),
    ]
    assert updated.provenance_summary == {
        AI_FILE: PLATFORM_ORIGIN_AI,
        USER_FILE: PROVENANCE_ORIGIN_USER,
    }
    assert len(updated.provenance_digest) == 64
    assert updated.diagnostics == [
        RepairDiagnostic(
            tests_rel_path=AI_FILE,
            test_function="test_log",
            baseline_status=PASSED,
            candidate_status=FAILED,
        ),
    ]
    assert updated.ack_state == ACK_REQUIRED
    assert len(updated.required_digest) == 64
    assert updated.acknowledged_digest == ""
    assert updated.acknowledged_at is None


def test_metadata_without_diagnostics_requires_no_acknowledgement():
    baseline = {(USER_FILE, "test_add"): FAILED}
    candidate = {(USER_FILE, "test_add"): PASSED}
    provenance = _prov({USER_FILE: PROVENANCE_ORIGIN_USER})
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    updated = _apply_trusted_decision_metadata(
        _result(),
        decision=decision,
        evidence=evidence,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
    )
    assert updated.ack_state == ACK_NOT_REQUIRED
    assert updated.diagnostics == []
    assert updated.acknowledged_at is None


def test_diagnostics_are_sorted_by_path_then_function():
    baseline = {
        ("z.py", "test_b"): PASSED,
        ("a.py", "test_c"): PASSED,
        ("a.py", "test_a"): PASSED,
    }
    candidate = {
        ("z.py", "test_b"): FAILED,
        ("a.py", "test_c"): FAILED,
        ("a.py", "test_a"): FAILED,
    }
    provenance = _prov({
        "z.py": PLATFORM_ORIGIN_AI,
        "a.py": PLATFORM_ORIGIN_DETERMINISTIC,
    })
    evidence = _file_scoped_evidence(
        baseline, candidate, set(), provenance.by_path,
    )
    updated = _apply_trusted_decision_metadata(
        _result(),
        decision=decide_trusted_repair(
            run_usable=True,
            provenance_complete=True,
            trusted_evidence_present=True,
            trusted_transition=True,
            trusted_regression=False,
            generated_regression=True,
            a_decision=TRUSTED_DECISION_ACCEPT,
        ),
        evidence=evidence,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
    )
    assert [
        (d.tests_rel_path, d.test_function) for d in updated.diagnostics
    ] == [("a.py", "test_a"), ("a.py", "test_c"), ("z.py", "test_b")]


def test_provenance_digest_is_deterministic_and_content_bound():
    first = _prov({
        USER_FILE: PROVENANCE_ORIGIN_USER,
        AI_FILE: PLATFORM_ORIGIN_AI,
    })
    second = _prov({
        AI_FILE: PLATFORM_ORIGIN_AI,
        USER_FILE: PROVENANCE_ORIGIN_USER,
    })
    assert _compute_provenance_digest(first) == _compute_provenance_digest(second)
    changed = _prov({
        USER_FILE: PROVENANCE_ORIGIN_USER,
        AI_FILE: PLATFORM_ORIGIN_DETERMINISTIC,
    })
    assert _compute_provenance_digest(first) != _compute_provenance_digest(changed)
    rehashed = _prov(
        {USER_FILE: PROVENANCE_ORIGIN_USER},
        hashes={USER_FILE: "c" * 64},
    )
    assert _compute_provenance_digest(
        _prov({USER_FILE: PROVENANCE_ORIGIN_USER})
    ) != _compute_provenance_digest(rehashed)


def test_provenance_digest_is_empty_when_incomplete():
    assert _compute_provenance_digest(
        _prov({USER_FILE: "unknown_legacy"}, missing=(USER_FILE,))
    ) == ""
    assert _compute_provenance_digest(
        _prov({USER_FILE: "unknown_legacy"}, conflicts=(USER_FILE,))
    ) == ""


def test_legacy_repair_result_roundtrips_with_fail_closed_defaults():
    created = datetime.now(timezone.utc)
    result = RepairResult(project_id="proj", created_at=created)
    assert result.policy_version == ""
    assert result.trusted_decision == ""
    assert result.trusted_decision_flags == []
    assert result.file_scoped_baseline == []
    assert result.file_scoped_targets == []
    assert result.provenance_summary == {}
    assert result.provenance_digest == ""
    assert result.diagnostics == []
    assert result.ack_state == ACK_NOT_REQUIRED
    assert result.required_digest == ""
    assert result.acknowledged_digest == ""
    assert result.acknowledged_at is None
    reloaded = RepairResult.model_validate_json(result.model_dump_json())
    assert reloaded == result


def test_persisted_metadata_roundtrips():
    baseline = {(USER_FILE, "test_add"): FAILED}
    candidate = {(USER_FILE, "test_add"): PASSED}
    provenance = _prov({USER_FILE: PROVENANCE_ORIGIN_USER})
    decision, evidence = evaluate_trusted_candidate(
        run_usable=True,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
        linked_test_functions=["test_add"],
        execution_binding_verified=True,
    )
    updated = _apply_trusted_decision_metadata(
        _result(),
        decision=decision,
        evidence=evidence,
        baseline=baseline,
        candidate=candidate,
        provenance=provenance,
    )
    reloaded = RepairResult.model_validate_json(updated.model_dump_json())
    assert reloaded == updated
    assert len(reloaded.provenance_digest) == 64
