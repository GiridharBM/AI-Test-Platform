"""Pydantic models for bounded source-code repair (Milestone 11).

RepairResult holds the structured outcome of generating and validating
evidence-supported source-code repair candidates against a diagnosed M9
re-test failure, then requiring explicit human approval before the validated
candidate is applied to the original source and the final validation runs.

The autonomous repair loop NEVER modifies the original source; candidate
validation happens exclusively inside an isolated repair workspace using the
existing M6 Docker runner. Only the explicit approval endpoint may apply the
validated candidate to the original source.

No code execution, no LLM, no AI, no network access.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

from app.models.execution import ExecutedTestFile

# Result-level repair statuses (a run terminates at exactly one of these).
REPAIR_CANDIDATE_GENERATED = "candidate_generated"
REPAIR_VALIDATING = "validating"
REPAIR_VALIDATED_PENDING_APPROVAL = "validated_pending_approval"
REPAIR_APPROVED = "approved"
REPAIR_APPLIED = "applied"
REPAIR_REJECTED = "rejected"
REPAIR_BLOCKED = "blocked"
REPAIR_UNAVAILABLE = "unavailable"
REPAIR_FAILED = "failed"
VALID_REPAIR_RESULT_STATUSES = {
    REPAIR_CANDIDATE_GENERATED,
    REPAIR_VALIDATING,
    REPAIR_VALIDATED_PENDING_APPROVAL,
    REPAIR_APPROVED,
    REPAIR_APPLIED,
    REPAIR_REJECTED,
    REPAIR_BLOCKED,
    REPAIR_UNAVAILABLE,
    REPAIR_FAILED,
}

# Per-attempt validation outcomes.
VALIDATION_PASSED = "passed"
VALIDATION_FAILED = "failed"
VALIDATION_UNAVAILABLE = "unavailable"
VALID_ATTEMPT_STATUSES = {
    VALIDATION_PASSED,
    VALIDATION_FAILED,
    VALIDATION_UNAVAILABLE,
}

# Approval states.
APPROVAL_PENDING = "pending"
APPROVAL_APPROVED = "approved"
APPROVAL_REJECTED = "rejected"
VALID_APPROVAL_STATES = {APPROVAL_PENDING, APPROVAL_APPROVED, APPROVAL_REJECTED}

# Application states.
APPLICATION_NOT_APPLIED = "not_applied"
APPLICATION_APPLIED = "applied"
VALID_APPLICATION_STATES = {APPLICATION_NOT_APPLIED, APPLICATION_APPLIED}

# Final-validation outcomes.
FINAL_VALIDATION_PASSED = "passed"
FINAL_VALIDATION_FAILED = "failed"
FINAL_VALIDATION_UNAVAILABLE = "unavailable"
FINAL_VALIDATION_NOT_RUN = "not_run"

# Durable repair-transaction journal schema (Phase 5G).
REPAIR_TRANSACTION_SCHEMA_VERSION = 1

# Provenance-aware policy version (Design 02 §2.2/§2.3). Recorded on results
# that carry file-scoped decision metadata; empty on legacy artifacts.
TRUSTED_POLICY_VERSION = "trusted-c-1"

# Acknowledgement states for generated-test conflicts (Design 02 §2.3).
# Legacy/Strategy-A artifacts carry the default `not_required`, so the P7
# persistence and approval gate added for these fields is inert unless the
# additive provenance-aware layer recorded diagnostics.
ACK_NOT_REQUIRED = "not_required"
ACK_REQUIRED = "required"
ACK_ACKNOWLEDGED = "acknowledged"
VALID_ACK_STATES = {ACK_NOT_REQUIRED, ACK_REQUIRED, ACK_ACKNOWLEDGED}

# Canonical evidence-digest schema (Design 02 §2.2).
ACK_DIGEST_SCHEMA = "repair-ack-1"

# File-scoped validation decisions (Design 02 §3.2). P5 computes these from
# explicit provenance; the active repair policy is still Strategy A.
TRUSTED_DECISION_ACCEPT = "accept"
TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS = "accept_with_diagnostics"
TRUSTED_DECISION_REJECT = "reject"
TRUSTED_DECISION_A_FALLBACK = "a_fallback"
TRUSTED_DECISION_INCONCLUSIVE = "inconclusive"

TRUSTED_FLAG_PROVENANCE_INSUFFICIENT = "provenance_insufficient"
TRUSTED_FLAG_TRUSTED_EVIDENCE_ABSENT = "trusted_evidence_absent"
TRUSTED_FLAG_TARGET_RESOLUTION_AMBIGUOUS = "target_resolution_ambiguous"

TRUSTED_REASON_TRUSTED_REGRESSION = "trusted_regression"
TRUSTED_REASON_NO_TRUSTED_TRANSITION = "no_trusted_transition"

# Trust-class origin label for user-authored assets whose durable record
# (the P2 merge map) does not distinguish upload from registered path.
PROVENANCE_ORIGIN_USER = "user"


class FileScopedStatus(BaseModel):
    """One file-scoped baseline status row ``(tests_rel_path, test_function)``.

    Stored as a list rather than a dict so test paths/functions are never
    flattened into an ambiguous string key.
    """

    tests_rel_path: str
    test_function: str
    status: str


class FileScopedTestRef(BaseModel):
    """A file-scoped test identity ``(tests_rel_path, test_function)``."""

    tests_rel_path: str
    test_function: str


class RepairDiagnostic(BaseModel):
    """One platform-generated file-scoped conflict (Design 02 §2.1).

    Recorded for generated-origin files only: baseline passed -> candidate not
    passed, or candidate failing while unknown at baseline. Trusted
    regressions are never diagnostics; they reject the candidate outright.
    """

    tests_rel_path: str
    test_function: str
    baseline_status: str = ""
    candidate_status: str = ""


class RepairCandidate(BaseModel):
    """A single structured, evidence-supported source-code repair candidate.

    `file_path` is project-relative (`demo_project/calculator.py`).
    `source_location` is the 1-based line range within that file that the
    candidate replaces. `before`/`after` are the exact source lines at that
    range. `operation` is a short, bounded description of the repair kind.
    """

    candidate_id: str
    file_path: str
    source_location: str = ""  # "L<start>-<end>" (single line for binop bodies)
    operation: str = ""
    before: str = ""  # exact original source line(s)
    after: str = ""  # exact repaired source line(s)
    rationale: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    attempt_number: int = 0
    target_function: str = ""  # bare source function name this candidate repairs


class RepairAttempt(BaseModel):
    """A single persisted validation attempt for a candidate."""

    attempt_number: int = Field(ge=1)
    candidate_id: str
    file_path: str
    source_location: str = ""
    operation: str = ""
    before: str = ""
    after: str = ""
    rationale: str = ""
    validation_status: str = VALIDATION_FAILED
    execution_result: Optional[dict] = None  # serialized TestExecutionResult
    failure_reason: str = ""
    # §3.2 decision recorded when this attempt was validated under the trusted
    # gate ("" when the gate was off or the decision could not be evaluated).
    # Selection-time metadata persistence must re-derive exactly this decision:
    # a silent fallback would drop a required acknowledgement. Additive field;
    # legacy attempts default to "" and take the unchanged Strategy A path.
    trusted_decision: str = ""
    created_at: datetime


class FinalValidation(BaseModel):
    """Recorded outcome of post-application validation against original source."""

    status: str = FINAL_VALIDATION_NOT_RUN
    execution_result: Optional[dict] = None  # serialized TestExecutionResult
    reason: str = ""


class RepairTransactionFile(BaseModel):
    """One source file inside a durable repair-transaction journal.

    ``original_content`` / ``replacement_content`` are the exact full file
    contents before and after the approved patch, captured at staging time so
    recovery can classify the on-disk file (original / replaced / conflicting)
    without re-deriving the patch from candidate evidence.
    """

    rel_path: str
    original_content: str = ""
    replacement_content: str = ""
    candidate_ids: list[str] = Field(default_factory=list)


class RepairTransaction(BaseModel):
    """Journal of an in-flight multi-file repair application.

    Written atomically AFTER every patched file has been staged and BEFORE
    the first source-file replacement, so any crash during the replace pass
    leaves a complete journal behind. The journal is deleted only after the
    repair outcome has been durably persisted; it is the sole artifact that
    allows an interrupted application to be reconciled without guessing.
    """

    schema_version: int = REPAIR_TRANSACTION_SCHEMA_VERSION
    project_id: str
    candidate_ids: list[str] = Field(min_length=1)
    files: list[RepairTransactionFile] = Field(min_length=1)
    created_at: datetime


class RepairTarget(BaseModel):
    """One probable underlying defect with its supporting evidence.

    Discovered deterministically from diagnosis findings, CodeMap mappings,
    and still-failing re-test evidence (grouping/planning layer). Exposed on
    the repair result so the UI can show why a repair was attempted and what
    it was expected to fix.
    """

    qualified_name: str
    file_path: str = ""
    line_start: int = 0
    line_end: int = 0
    test_functions: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    evidence: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)


class RepairResult(BaseModel):
    """Full bounded source-repair result for an ingested project."""

    schema_version: int = 1
    project_id: str
    status: str = REPAIR_BLOCKED
    retest_diagnosis_id: str = ""  # anchor id from the consumed M9 result
    attempts: list[RepairAttempt] = []
    selected_candidate: Optional[RepairCandidate] = None
    # Combined batch approved as one unit (empty for single-candidate flow).
    # selected_candidate stays set (first batch member) for backward
    # compatibility; approval applies the whole batch atomically.
    selected_batch: list[RepairCandidate] = Field(default_factory=list)
    approval_state: str = APPROVAL_PENDING
    application_state: str = APPLICATION_NOT_APPLIED
    final_validation: FinalValidation = FinalValidation()
    # Acceptance baseline captured during candidate validation, reused by final
    # validation so both gates use the SAME justified boundary: the target-linked
    # behavioural failure must be resolved and no previously-passing test may
    # regress, while unrelated pre-existing failures (e.g. generated scaffold
    # placeholders) are tolerated. Keys are bare test function names as parsed
    # by _parse_test_statuses. Empty for legacy results -> final validation
    # falls back to the strict all-suite-pass gate (unchanged legacy behaviour).
    baseline_statuses: dict[str, str] = Field(default_factory=dict)
    # Still-failing behavioural tests linked to the SELECTED candidate's target.
    target_test_functions: list[str] = Field(default_factory=list)
    # Repair targets discovered for this run (Phase 3 grouping layer): probable
    # underlying defects with grouped evidence. Empty for legacy results.
    targets: list[RepairTarget] = Field(default_factory=list)
    # --- Additive provenance-aware decision metadata (P5, Design 02 §1.4) ---
    # These fields are written only by the file-scoped trusted-decision layer,
    # which is not yet the active policy; legacy/production artifacts keep the
    # fail-closed defaults below. Strategy A decisions are unchanged.
    policy_version: str = ""
    trusted_decision: str = ""
    trusted_decision_reason: str = ""
    trusted_decision_flags: list[str] = Field(default_factory=list)
    file_scoped_baseline: list[FileScopedStatus] = Field(default_factory=list)
    file_scoped_targets: list[FileScopedTestRef] = Field(default_factory=list)
    provenance_summary: dict[str, str] = Field(default_factory=dict)
    provenance_digest: str = ""
    diagnostics: list[RepairDiagnostic] = Field(default_factory=list)
    ack_state: str = ACK_NOT_REQUIRED
    required_digest: str = ""
    acknowledged_digest: str = ""
    acknowledged_at: Optional[datetime] = None
    # --- Additive execution-time content binding (P6, Design 02 §1.2.4) ---
    # The execution identity the decision evidence was bound to:
    # execution_run_id + one (tests_rel_path, content_sha256) row per file whose
    # host-side bytes were unchanged across the run. Empty for legacy results
    # and for evidence that could not be content-bound; consumers must treat
    # missing rows as unverified (fail closed), never as trusted.
    execution_run_id: str = ""
    evidence_files: list[ExecutedTestFile] = Field(default_factory=list)
    warnings: list[str] = []
    reasons: list[str] = []
    created_at: datetime