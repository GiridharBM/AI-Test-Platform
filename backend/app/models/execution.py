"""Pydantic models for deterministic sandboxed test execution.

TestExecutionResult holds the outcome of running generated test scaffolds
inside a Docker sandbox. Pure deterministic execution — no LLM, no AI.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

# Overall execution statuses.
STATUS_PASSED = "passed"
STATUS_FAILED = "failed"
STATUS_ERROR = "error"
STATUS_TIMEOUT = "timeout"
STATUS_UNAVAILABLE = "unavailable"
VALID_STATUSES = {STATUS_PASSED, STATUS_FAILED, STATUS_ERROR, STATUS_TIMEOUT, STATUS_UNAVAILABLE}


class TestFunctionResult(BaseModel):
    """Structured result of a single test function within a test file.

    `duration_seconds` is only populated when pytest actually reports it;
    `None` means the duration was not available, never a fabricated zero.
    """

    test_function: str
    status: str  # STATUS_PASSED | STATUS_FAILED | STATUS_ERROR | "skipped"
    duration_seconds: Optional[float] = None


class TestFileResult(BaseModel):
    """Result of executing a single test file.

    `test_functions` holds one entry per test function parsed from the pytest
    output, when per-test parsing was possible. Older persisted artifacts
    (without per-test rows) remain valid: the field is optional and defaults
    to an empty list.
    """

    file_path: str
    status: str  # STATUS_PASSED | STATUS_FAILED | STATUS_ERROR
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    test_functions: list[TestFunctionResult] = Field(default_factory=list)


class CollectionError(BaseModel):
    """One pytest collection error (import/syntax failure before tests ran).

    Collection errors abort the pytest session (exit code 2), so none of the
    collected tests execute. This model preserves the identifiable per-file
    information so consumers never have to reverse-engineer the raw stdout.
    """

    file_path: str
    message: str = ""


class ExecutionSummary(BaseModel):
    """Aggregate counts for an execution run."""

    total_files: int = 0
    total_test_functions: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0


class ExecutedTestFile(BaseModel):
    """Host-side content binding for one executed test file (P6).

    ``tests_rel_path`` is relative to the executed tests directory (the same
    layout the container mounted read-only); ``content_sha256`` is the hash of
    the exact bytes that were present both before and after the run. Rows exist
    only for files whose pre-run and post-run host-side hashes matched: a file
    that changed, appeared, or vanished during execution is not bound and must
    be treated as unverifiable evidence by consumers.
    """

    tests_rel_path: str
    content_sha256: str


class TestExecutionResult(BaseModel):
    """Full deterministic test execution result.

    ``test_kinds`` maps test function names to their source-strength
    classification (behavioral / incomplete_scaffold / non_behavioral) when
    classification was possible. Names absent from the map must be treated
    as behavioral by consumers (fail closed). Optional for compatibility
    with older persisted artifacts, like ``test_functions``.

    ``run_id`` / ``executed_files`` (P6) bind this run's results to the exact
    test-file bytes the container mounted: the execution identity is
    ``(run_id, tests_rel_path, content_sha256)``. Both are additive and empty
    for legacy artifacts and for runs that never reached execution; consumers
    must treat missing rows as unbound evidence and fail closed.
    """

    schema_version: int = 1
    project_id: str
    overall_status: str = STATUS_UNAVAILABLE  # passed|failed|error|timeout|unavailable
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    summary: ExecutionSummary = ExecutionSummary()
    file_results: list[TestFileResult] = []
    collection_errors: list[CollectionError] = []
    test_kinds: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = []
    run_id: str = ""
    executed_files: list[ExecutedTestFile] = Field(default_factory=list)
