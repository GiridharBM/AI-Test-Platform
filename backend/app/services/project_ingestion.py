"""Project ingestion: workspace creation, upload persistence, local-path
registration, input validation and path-traversal prevention.

Security model (Milestone 2):
- Uploaded files are written ONLY inside workspace/<project-id>/source/.
- Relative paths supplied by clients are sanitized; any path containing "..",
  absolute components or drive prefixes is rejected.
- Local paths are accepted only for existing directories outside protected
  system locations; the original project is treated strictly READ-ONLY.
- No uploaded code is ever executed, imported or installed.
"""

import hashlib
import json
import logging
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

from app.core import config
from app.core.logging import log_event
from app.models.project import (
    INGEST_ORIGIN_USER_PATH,
    INGEST_ORIGIN_USER_UPLOAD,
    IngestManifest,
    IngestManifestEntry,
    ProjectMeta,
)
from app.models.test_generation import (
    ASSET_ORIGIN_USER,
    PLATFORM_ORIGIN_AI,
    PLATFORM_ORIGIN_DETERMINISTIC,
    GeneratedTestFile,
    GenerationLedgerEntry,
    MergeMapEntry,
    TestGenerationResult,
    compute_asset_id,
)

_META_DIR = ".meta"
_SOURCE_DIR = "source"
_INGEST_MANIFEST_NAME = "ingest_manifest.json"
_INGEST_MANIFEST_SCHEMA_VERSION = 1
_TEST_GENERATION_SCHEMA_VERSION = 1
_HASH_CHUNK_SIZE = 1024 * 1024

logger = logging.getLogger(__name__)


class IngestionError(HTTPException):
    """Ingestion failures surfaced as API errors."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _atomic_write_json(path: Path, content: str) -> None:
    """Write JSON content atomically: serialize to a temp file in the same
    directory, flush, then os.replace.

    A crash between the temp write and the replace leaves the previous
    authoritative file fully intact; a partial write can never be observed at
    the destination, and a corrupt temp never replaces a valid destination.
    """
    temp = path.with_name(path.name + ".tmp")
    with open(temp, "w", encoding="utf-8") as fh:
        fh.write(content)
        fh.flush()
    os.replace(temp, path)


def sanitize_relative_path(raw: str) -> str:
    """Sanitize a client-supplied relative file path.

    Returns a safe posix-style relative path. Raises IngestionError on
    traversal attempts or invalid input rather than silently rewriting them.
    """
    if not raw or not raw.strip():
        raise IngestionError(status_code=400, detail="Empty file path.")
    if "\x00" in raw:
        raise IngestionError(status_code=400, detail=f"Invalid characters in path: {raw!r}")
    if len(raw) > config.MAX_REL_PATH_LENGTH:
        raise IngestionError(status_code=400, detail="File path too long.")

    # Normalize separators and strip drive prefixes / leading slashes so the
    # result can never be absolute.
    cleaned = raw.replace("\\", "/").strip()
    if len(cleaned) > 1 and cleaned[1] == ":":
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")

    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts:
        raise IngestionError(status_code=400, detail=f"Invalid file path: {raw!r}")
    if any(p == ".." for p in parts):
        raise IngestionError(
            status_code=400,
            detail=f"Path traversal rejected: {raw!r}",
        )
    if any(len(p) > 255 for p in parts):
        raise IngestionError(status_code=400, detail=f"Path component too long: {raw!r}")

    return str(PurePosixPath(*parts))


def derive_project_name(relative_paths: list[str]) -> str:
    """Derive a display name from uploaded relative paths.

    If all paths share a common first component that is itself a directory
    component of at least one path (typical browser folder uploads include
    the selected folder name), use it. Otherwise use a neutral fallback.
    The name is display-only and never used as a filesystem path.
    """
    if not relative_paths:
        return "uploaded-project"
    first = {p.split("/", 1)[0] for p in relative_paths}
    if len(first) == 1:
        candidate = next(iter(first))
        if any("/" in p for p in relative_paths):
            return candidate[:100]
    return "uploaded-project"


def _wrapper_prefix(relative_paths: list[str]) -> str:
    """Return the common leading directory component to strip from uploaded
    paths, or "".

    Browser folder uploads arrive as ``folder/file.py`` for every file. The
    folder is upload metadata (the user selected it in the OS file dialog),
    not part of the module namespace: the sandbox mounts the source tree at
    /source with PYTHONPATH=/source, so ``calc.py`` must sit directly under
    the root for a user behavioral test doing ``from calc import add`` to
    resolve. Strip only when all paths share the same first component, at
    least one path is nested under it, and it is not a real package root
    (no ``prefix/__init__.py``) that the code imports by name.
    """
    if not relative_paths:
        return ""
    first = {p.split("/", 1)[0] for p in relative_paths}
    if len(first) != 1:
        return ""
    prefix = next(iter(first))
    if not any("/" in p for p in relative_paths):
        return ""
    if f"{prefix}/__init__.py" in relative_paths:
        return ""
    return prefix


def _upload_layout_warnings(stored_paths: list[str]) -> list[str]:
    """Advisory layout warnings for an uploaded project's stored paths.

    One heuristic: the source root holds exactly one entry and it is a
    directory — typical of a doubly nested upload where only the outer
    wrapper could be stripped. The sandbox mounts /source as the import root
    (PYTHONPATH=/source), so user behavioral tests importing modules by name
    (``from calc import add``) cannot resolve anything one level deeper.
    Never a hard error and never triggers automatic stripping: the extra
    directory may be a real module namespace. A directory importing as a real
    package (has ``__init__.py``) or holding files directly at the source
    root is not flagged.
    """
    tops = {p.split("/", 1)[0] for p in stored_paths}
    if len(tops) != 1 or any("/" not in p for p in stored_paths):
        return []
    top = next(iter(tops))
    if f"{top}/__init__.py" in stored_paths:
        return []
    return [
        f"Uploaded project appears nested: the source root contains only the "
        f"directory '{top}/'. Tests importing modules by name (for example "
        f"'from calc import add') will not resolve this directory. If this was "
        f"unintended, re-upload the inner folder itself."
    ]


def project_dir(workspace: Path, project_id: str) -> Path:
    return workspace / project_id


def source_dir(workspace: Path, project_id: str) -> Path:
    return project_dir(workspace, project_id) / _SOURCE_DIR


def source_root(workspace: Path, project_id: str) -> Path:
    """Canonical, origin-aware source root for a project.

    Path-derived projects use their registered on-disk location (a path the
    user supplied once at registration; never client-controlled afterward).
    Uploaded projects use the sandboxed workspace copy. This is the single
    authoritative resolver so every consumer agrees on where source lives.
    """
    meta = read_meta(workspace, project_id)
    if meta.origin == "path":
        return Path(meta.source_path)
    return source_dir(workspace, project_id)


def _write_meta(workspace: Path, meta: ProjectMeta) -> None:
    meta_path = project_dir(workspace, meta.project_id) / _META_DIR / "meta.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, meta.model_dump_json())


def read_meta(workspace: Path, project_id: str) -> ProjectMeta:
    meta_path = project_dir(workspace, project_id) / _META_DIR / "meta.json"
    if not meta_path.is_file():
        raise IngestionError(status_code=404, detail=f"Unknown project: {project_id}")
    try:
        return ProjectMeta.model_validate_json(meta_path.read_text(encoding="utf-8"))
    except Exception:
        log_event(
            logger, logging.ERROR, "project_meta_corrupt",
            project_id=project_id,
        )
        # Authoritative project metadata that exists but cannot be parsed is an
        # explicit recoverable/unavailable condition, never a fabricated object.
        raise IngestionError(
            status_code=409,
            detail="Project metadata is unreadable (corrupt); project state cannot be determined.",
        ) from None


def save_profile(workspace: Path, profile_json: str) -> None:
    """Persist a generated profile under .meta/ (never inside scanned trees)."""
    # Caller supplies the project id via the JSON payload.
    pid = json.loads(profile_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "profile.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, profile_json)


def read_profile(workspace: Path, project_id: str) -> str | None:
    profile_path = project_dir(workspace, project_id) / _META_DIR / "profile.json"
    if not profile_path.is_file():
        return None
    return profile_path.read_text(encoding="utf-8")


def save_codemap(workspace: Path, codemap_json: str) -> None:
    """Persist a generated code map under .meta/ (never inside scanned trees)."""
    pid = json.loads(codemap_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "codemap.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, codemap_json)


def read_codemap(workspace: Path, project_id: str) -> str | None:
    codemap_path = project_dir(workspace, project_id) / _META_DIR / "codemap.json"
    if not codemap_path.is_file():
        return None
    return codemap_path.read_text(encoding="utf-8")


def save_test_plan(workspace: Path, plan_json: str) -> None:
    """Persist a generated test plan under .meta/ (never inside scanned trees)."""
    pid = json.loads(plan_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "test_plan.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, plan_json)


def read_test_plan(workspace: Path, project_id: str) -> str | None:
    plan_path = project_dir(workspace, project_id) / _META_DIR / "test_plan.json"
    if not plan_path.is_file():
        return None
    return plan_path.read_text(encoding="utf-8")


def save_test_generation(workspace: Path, gen_json: str) -> None:
    """Persist generated test scaffolds metadata under .meta/."""
    pid = json.loads(gen_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "test_generation.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, gen_json)


def read_test_generation(workspace: Path, project_id: str) -> str | None:
    gen_path = project_dir(workspace, project_id) / _META_DIR / "test_generation.json"
    if not gen_path.is_file():
        return None
    return gen_path.read_text(encoding="utf-8")


def validate_merge_map(
    project_id: str,
    merged_user_files: list[str],
    merge_map: list[MergeMapEntry],
) -> None:
    """Validate a persisted merge map for path/identity/consistency (P2).

    A server-written map must be an unambiguous one-to-one binding between
    merged executed files and source assets. Conflicts fail closed with 409
    instead of being silently resolved.

    An empty map is accepted for legacy artifacts that predate P2: it contains
    no evidence, so consumers must treat every merged file as unknown rather
    than trusting the legacy ``merged_user_files`` names.
    """
    if not merge_map:
        return

    seen_names: set[str] = set()
    seen_sources: set[str] = set()
    for entry in merge_map:
        if entry.merged_name in seen_names:
            raise IngestionError(
                status_code=409,
                detail=f"Duplicate merged test name in merge map: {entry.merged_name!r}.",
            )
        if entry.source_rel_path in seen_sources:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Ambiguous merge map: multiple entries reference source "
                    f"{entry.source_rel_path!r}."
                ),
            )
        seen_names.add(entry.merged_name)
        seen_sources.add(entry.source_rel_path)

        try:
            normalized_source = sanitize_relative_path(entry.source_rel_path)
        except IngestionError:
            normalized_source = None
        if normalized_source != entry.source_rel_path:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Unsafe or non-normalized merge map source path: "
                    f"{entry.source_rel_path!r}."
                ),
            )

        try:
            normalized_name = sanitize_relative_path(entry.merged_name)
        except IngestionError:
            normalized_name = None
        if normalized_name != entry.merged_name or "/" in entry.merged_name:
            raise IngestionError(
                status_code=409,
                detail=f"Unsafe merged test name in merge map: {entry.merged_name!r}.",
            )

        expected_asset_id = compute_asset_id(
            project_id, ASSET_ORIGIN_USER, entry.source_rel_path
        )
        if entry.asset_id != expected_asset_id:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Merge map asset identity does not match its source path: "
                    f"{entry.merged_name!r}."
                ),
            )

    if len(merged_user_files) != len(set(merged_user_files)):
        raise IngestionError(
            status_code=409,
            detail="Duplicate merged user file entries; provenance is ambiguous.",
        )
    if set(merged_user_files) != seen_names:
        raise IngestionError(
            status_code=409,
            detail=(
                "Merge map does not match merged_user_files exactly; "
                "provenance is missing or ambiguous."
            ),
        )


def read_merge_map(
    workspace: Path, project_id: str
) -> dict[str, MergeMapEntry] | None:
    """Read and validate the persisted P2 merge map.

    Returns ``None`` when no test generation artifact exists. An artifact
    without merge-map records (legacy) yields an empty dict. Existing but
    corrupt, unsupported, conflicting, or ambiguous evidence raises 409:
    callers must fail closed rather than guess provenance.
    """
    raw = read_test_generation(workspace, project_id)
    if raw is None:
        return None
    try:
        result = TestGenerationResult.model_validate_json(raw)
    except Exception:
        log_event(
            logger, logging.ERROR, "merge_map_corrupt",
            project_id=project_id,
        )
        raise IngestionError(
            status_code=409,
            detail=(
                "Test generation metadata is unreadable (corrupt); "
                "the merge map cannot be trusted."
            ),
        ) from None
    if result.schema_version != _TEST_GENERATION_SCHEMA_VERSION:
        raise IngestionError(
            status_code=409,
            detail=(
                "Unsupported test generation schema version: "
                f"{result.schema_version}."
            ),
        )
    if result.project_id != project_id:
        raise IngestionError(
            status_code=409,
            detail=(
                "Test generation metadata project id does not match the "
                "requested project."
            ),
        )
    validate_merge_map(project_id, result.merged_user_files, result.merge_map)
    return {entry.merged_name: entry for entry in result.merge_map}


def validate_generation_ledger(
    files: list[GeneratedTestFile],
    ledger: list[GenerationLedgerEntry],
) -> None:
    """Validate the P3 generation ledger against the generated files.

    Every platform-origin file must have exactly one hash-bound ledger entry
    with a matching creation-path origin. Paths, identities, and consistency
    errors fail closed with 409. An empty ledger is accepted only for legacy
    artifacts whose files carry no explicit platform origin (they are
    ``unknown_legacy`` and consumers must not trust them).
    """
    file_origins: dict[str, str] = {}
    for gf in files:
        if gf.file_path in file_origins:
            raise IngestionError(
                status_code=409,
                detail=f"Duplicate generated test file identity: {gf.file_path!r}.",
            )
        file_origins[gf.file_path] = gf.origin

    platform_files = {
        path
        for path, origin in file_origins.items()
        if origin in (PLATFORM_ORIGIN_DETERMINISTIC, PLATFORM_ORIGIN_AI)
    }
    if not ledger:
        if platform_files:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Generated files declare platform origins but the "
                    "generation ledger is missing."
                ),
            )
        return

    seen: set[str] = set()
    for entry in ledger:
        if entry.tests_rel_path in seen:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Duplicate generation ledger identity: "
                    f"{entry.tests_rel_path!r}."
                ),
            )
        seen.add(entry.tests_rel_path)

        try:
            normalized = sanitize_relative_path(entry.tests_rel_path)
        except IngestionError:
            normalized = None
        if normalized != entry.tests_rel_path:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Unsafe or non-normalized generation ledger path: "
                    f"{entry.tests_rel_path!r}."
                ),
            )

        recorded_origin = file_origins.get(entry.tests_rel_path)
        if recorded_origin is None:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Generation ledger entry is not backed by a generated "
                    f"file: {entry.tests_rel_path!r}."
                ),
            )
        if recorded_origin != entry.origin:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Generation ledger origin conflicts with the creation "
                    f"record for {entry.tests_rel_path!r}."
                ),
            )

    if seen != platform_files:
        raise IngestionError(
            status_code=409,
            detail=(
                "Generation ledger does not cover exactly the generated "
                "platform files; provenance is missing or ambiguous."
            ),
        )


def read_generation_ledger(
    workspace: Path, project_id: str
) -> dict[str, GenerationLedgerEntry] | None:
    """Read and validate the persisted P3 generation ledger.

    Returns ``None`` when no test generation artifact exists. An artifact
    without a ledger (legacy) yields an empty dict. Existing but corrupt,
    unsupported, conflicting, or ambiguous evidence raises 409: callers must
    fail closed rather than guess provenance.
    """
    raw = read_test_generation(workspace, project_id)
    if raw is None:
        return None
    try:
        result = TestGenerationResult.model_validate_json(raw)
    except Exception:
        log_event(
            logger, logging.ERROR, "generation_ledger_corrupt",
            project_id=project_id,
        )
        raise IngestionError(
            status_code=409,
            detail=(
                "Test generation metadata is unreadable (corrupt); "
                "the generation ledger cannot be trusted."
            ),
        ) from None
    if result.schema_version != _TEST_GENERATION_SCHEMA_VERSION:
        raise IngestionError(
            status_code=409,
            detail=(
                "Unsupported test generation schema version: "
                f"{result.schema_version}."
            ),
        )
    if result.project_id != project_id:
        raise IngestionError(
            status_code=409,
            detail=(
                "Test generation metadata project id does not match the "
                "requested project."
            ),
        )
    validate_generation_ledger(result.files, result.generation_ledger)
    return {
        entry.tests_rel_path: entry for entry in result.generation_ledger
    }


def save_execution(workspace: Path, exec_json: str) -> None:
    """Persist execution results under .meta/execution.json."""
    pid = json.loads(exec_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "execution.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, exec_json)


def read_execution(workspace: Path, project_id: str) -> str | None:
    """Read persisted execution results. Returns None if not found."""
    exec_path = project_dir(workspace, project_id) / _META_DIR / "execution.json"
    if not exec_path.is_file():
        return None
    return exec_path.read_text(encoding="utf-8")


def save_diagnosis(workspace: Path, diagnosis_json: str) -> None:
    """Persist diagnosis results under .meta/diagnosis.json."""
    pid = json.loads(diagnosis_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "diagnosis.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, diagnosis_json)


def read_diagnosis(workspace: Path, project_id: str) -> str | None:
    """Read persisted diagnosis results. Returns None if not found."""
    diag_path = project_dir(workspace, project_id) / _META_DIR / "diagnosis.json"
    if not diag_path.is_file():
        return None
    return diag_path.read_text(encoding="utf-8")


def save_improvement(workspace: Path, improvement_json: str) -> None:
    """Persist improvement results under .meta/improvement.json."""
    pid = json.loads(improvement_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "improvement.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, improvement_json)


def read_improvement(workspace: Path, project_id: str) -> str | None:
    """Read persisted improvement results. Returns None if not found."""
    impl_path = project_dir(workspace, project_id) / _META_DIR / "improvement.json"
    if not impl_path.is_file():
        return None
    return impl_path.read_text(encoding="utf-8")


def save_retest(workspace: Path, retest_json: str) -> None:
    """Persist re-test results under .meta/retest.json."""
    pid = json.loads(retest_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "retest.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, retest_json)


def read_retest(workspace: Path, project_id: str) -> str | None:
    """Read persisted re-test results. Returns None if not found."""
    retest_path = project_dir(workspace, project_id) / _META_DIR / "retest.json"
    if not retest_path.is_file():
        return None
    return retest_path.read_text(encoding="utf-8")


def save_pipeline(workspace: Path, pipeline_json: str) -> None:
    """Persist pipeline state under .meta/pipeline.json."""
    pid = json.loads(pipeline_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "pipeline.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, pipeline_json)


def read_pipeline(workspace: Path, project_id: str) -> str | None:
    """Read persisted pipeline state. Returns None if not found."""
    pipeline_path = project_dir(workspace, project_id) / _META_DIR / "pipeline.json"
    if not pipeline_path.is_file():
        return None
    return pipeline_path.read_text(encoding="utf-8")


def save_evaluation(workspace: Path, evaluation_json: str) -> None:
    """Persist evaluation results under .meta/evaluation.json."""
    pid = json.loads(evaluation_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "evaluation.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, evaluation_json)


def read_evaluation(workspace: Path, project_id: str) -> str | None:
    """Read persisted evaluation results. Returns None if not found."""
    eval_path = project_dir(workspace, project_id) / _META_DIR / "evaluation.json"
    if not eval_path.is_file():
        return None
    return eval_path.read_text(encoding="utf-8")


def save_repair(workspace: Path, repair_json: str) -> None:
    """Persist source-repair results under .meta/repair.json."""
    pid = json.loads(repair_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "repair.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, repair_json)


def read_repair(workspace: Path, project_id: str) -> str | None:
    """Read persisted source-repair results. Returns None if not found."""
    repair_path = project_dir(workspace, project_id) / _META_DIR / "repair.json"
    if not repair_path.is_file():
        return None
    return repair_path.read_text(encoding="utf-8")


def save_repair_transaction(workspace: Path, transaction_json: str) -> None:
    """Persist the in-flight repair-transaction journal under .meta/.

    Written atomically after all patched files are staged and before the
    first source-file replacement; it is the durable record recovery uses
    to reconcile an interrupted application.
    """
    pid = json.loads(transaction_json)["project_id"]
    meta_path = project_dir(workspace, pid) / _META_DIR / "repair_transaction.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(meta_path, transaction_json)


def read_repair_transaction(workspace: Path, project_id: str) -> str | None:
    """Read the repair-transaction journal. Returns None if not found."""
    tx_path = project_dir(workspace, project_id) / _META_DIR / "repair_transaction.json"
    if not tx_path.is_file():
        return None
    return tx_path.read_text(encoding="utf-8")


def delete_repair_transaction(workspace: Path, project_id: str) -> None:
    """Remove the repair-transaction journal once its outcome is persisted.

    A deletion failure is logged, never raised: the journal simply remains
    on disk and the next approval reconciles it idempotently.
    """
    tx_path = project_dir(workspace, project_id) / _META_DIR / "repair_transaction.json"
    try:
        tx_path.unlink(missing_ok=True)
    except OSError:
        log_event(
            logger, logging.WARNING, "repair_transaction_cleanup_failed",
            project_id=project_id,
        )


def _is_junction(path: Path) -> bool:
    """Best-effort Windows junction/reparse-point detection.

    ``Path.is_junction`` exists on Python 3.12+. On platforms without it the
    realpath containment check in the scan remains the enforcing layer. If the
    check itself fails, treat the path as a junction (fail closed: do not
    traverse it).
    """
    checker = getattr(path, "is_junction", None)
    if checker is None:
        return False
    try:
        return bool(checker())
    except OSError:
        return True


def _read_and_hash_bounded(path: Path, limit: int) -> tuple[str | None, int, bool]:
    """Hash a file from a single opened handle without exceeding ``limit``.

    Returns ``(sha256_hex, bytes_consumed, over_limit)``. ``over_limit`` is
    True when the opened file is larger than ``limit`` or changes size during
    the read, in which case no digest is returned. At most ``limit + 1`` bytes
    are ever read.

    The size decision is made from the opened descriptor (``fstat``) and
    re-checked after reading, so growth between stat and read cannot force an
    unbounded read. A hostile concurrent writer can still swap the path before
    ``open`` (no portable O_NOFOLLOW on Windows); recorded digests are always
    of bytes actually read and verification re-checks realpath containment, so
    this can only cause later verification failure, never trusted status.
    Raises ``OSError`` when the file cannot be opened/read.
    """
    digest = hashlib.sha256()
    consumed = 0
    with open(path, "rb") as fh:
        if os.fstat(fh.fileno()).st_size > limit:
            return None, 0, True
        while consumed < limit:
            chunk = fh.read(min(_HASH_CHUNK_SIZE, limit - consumed))
            if not chunk:
                break
            digest.update(chunk)
            consumed += len(chunk)
        # One extra byte proves the file does not continue past the budget.
        if fh.read(1):
            return None, consumed, True
        if os.fstat(fh.fileno()).st_size != consumed:
            # The file changed size while being read; the digest is not a
            # stable snapshot of the file.
            return None, consumed, True
    return digest.hexdigest(), consumed, False


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ingest_manifest_path(workspace: Path, project_id: str) -> Path:
    return project_dir(workspace, project_id) / _META_DIR / _INGEST_MANIFEST_NAME


def save_ingest_manifest(workspace: Path, manifest_json: str) -> None:
    """Persist the ingest manifest under .meta/ (atomic, durable)."""
    pid = json.loads(manifest_json)["project_id"]
    manifest_path = _ingest_manifest_path(workspace, pid)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(manifest_path, manifest_json)


def _validate_ingest_manifest(
    workspace: Path, project_id: str, manifest: IngestManifest
) -> None:
    """Reject semantically invalid manifests (fail closed, explicit 409)."""
    if manifest.schema_version != _INGEST_MANIFEST_SCHEMA_VERSION:
        raise IngestionError(
            status_code=409,
            detail=(
                "Unsupported ingest manifest schema version: "
                f"{manifest.schema_version}."
            ),
        )
    if manifest.project_id != project_id:
        raise IngestionError(
            status_code=409,
            detail="Ingest manifest project id does not match the requested project.",
        )
    try:
        meta = read_meta(workspace, project_id)
    except IngestionError as exc:
        # Missing metadata: origin cannot be cross-checked (verify still fails
        # closed via the source-root lookup). Corrupt metadata is authoritative
        # failure and must propagate.
        if exc.status_code != 404:
            raise
    else:
        if manifest.project_origin != meta.origin:
            raise IngestionError(
                status_code=409,
                detail="Ingest manifest project origin does not match project metadata.",
            )
    seen: set[str] = set()
    for entry in manifest.files:
        if entry.source_rel_path in seen:
            raise IngestionError(
                status_code=409,
                detail=f"Duplicate ingest manifest path: {entry.source_rel_path!r}.",
            )
        seen.add(entry.source_rel_path)
        try:
            normalized = sanitize_relative_path(entry.source_rel_path)
        except IngestionError:
            normalized = None
        if normalized != entry.source_rel_path:
            raise IngestionError(
                status_code=409,
                detail=(
                    "Unsafe or non-normalized ingest manifest path: "
                    f"{entry.source_rel_path!r}."
                ),
            )


def read_ingest_manifest(workspace: Path, project_id: str) -> IngestManifest | None:
    """Read and validate the persisted ingest manifest.

    Missing manifest -> None (no provenance recorded). A manifest that exists
    but cannot be parsed, fails semantic validation, or is bound to a different
    project raises an explicit 409: invalid provenance is never silently
    treated as valid or as absent.
    """
    manifest_path = _ingest_manifest_path(workspace, project_id)
    if not manifest_path.is_file():
        return None
    try:
        manifest = IngestManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
    except Exception:
        log_event(
            logger, logging.ERROR, "ingest_manifest_corrupt",
            project_id=project_id,
        )
        raise IngestionError(
            status_code=409,
            detail="Ingest manifest is unreadable (corrupt); provenance cannot be determined.",
        ) from None
    _validate_ingest_manifest(workspace, project_id, manifest)
    return manifest


def verify_manifest_entry(
    workspace: Path, project_id: str, source_rel_path: str
) -> bool:
    """True only when the manifest records this exact path with a hash that
    matches the current stored bytes.

    Fail closed: missing manifest, corrupt or semantically invalid manifest,
    truncated (incomplete) manifest, absent entry, unsafe or non-normalized
    path, resolution outside the project source root, missing file, or hash
    mismatch all return False. This helper never grants trusted status on
    unverifiable evidence and never raises for these cases.
    """
    try:
        manifest = read_ingest_manifest(workspace, project_id)
        if manifest is None or manifest.truncated:
            return False
        entry = next(
            (e for e in manifest.files if e.source_rel_path == source_rel_path),
            None,
        )
        if entry is None:
            return False
        if sanitize_relative_path(source_rel_path) != source_rel_path:
            return False
        root_real = os.path.realpath(str(source_root(workspace, project_id)))
        target_real = os.path.realpath(
            os.path.join(root_real, *PurePosixPath(source_rel_path).parts)
        )
        if os.path.commonpath([root_real, target_real]) != root_real:
            return False
        if not os.path.isfile(target_real):
            return False
        digest = hashlib.sha256()
        with open(target_real, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest() == entry.sha256
    except (IngestionError, OSError, ValueError):
        return False


def _build_path_manifest(root: Path, project_id: str) -> IngestManifest:
    """Deterministically record every safely readable file under a registered
    local project root.

    Boundary and bounds:
    - Symlinks are never followed (walk ``followlinks=False``, symlinked files
      skipped) and Windows junctions/reparse-point directories are pruned;
      each candidate must also realpath-resolve inside the registered root.
    - Files are hashed from a single opened handle with a strict per-file and
      cumulative byte budget; a file is never read when doing so would exceed
      ``MAX_TOTAL_SIZE_BYTES``, and growth during the read is detected.
    - Ignored directories follow the platform scan rules.
    - Oversized, unreadable, unstable, out-of-boundary, or non-normalizable
      paths are excluded and mark the manifest ``truncated``; hitting a
      file-count or total-size cap stops the scan and marks it ``truncated``.

    Residual limitation: no portable API can pin a path between the realpath
    containment check and ``open`` (Windows has no ``O_NOFOLLOW``). A hostile
    writer with concurrent write access to the registered tree can still swap
    a file; bytes read stay strictly bounded, every digest is of bytes actually
    read, and verification re-checks realpath containment and content hashes,
    so such a race can only cause fail-closed verification later — never grant
    trusted status. Execution-time content binding is P6, not P1.
    """
    ingested_at = _now()
    files: list[IngestManifestEntry] = []
    total_bytes = 0
    truncated = False
    stopped = False
    try:
        root_real = os.path.realpath(str(root))
    except OSError:
        root_real = str(root)

    def _on_walk_error(_exc: OSError) -> None:
        nonlocal truncated
        truncated = True

    for dirpath, dirnames, filenames in os.walk(
        root, followlinks=False, onerror=_on_walk_error
    ):
        if stopped:
            break
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in config.IGNORED_DIRS
            and not _is_junction(Path(dirpath) / d)
        )
        for name in sorted(filenames):
            if len(files) >= config.MAX_UPLOAD_FILES:
                truncated = True
                stopped = True
                break
            remaining = config.MAX_TOTAL_SIZE_BYTES - total_bytes
            if remaining <= 0:
                truncated = True
                stopped = True
                break
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            try:
                rel = path.relative_to(root).as_posix()
                normalized = sanitize_relative_path(rel)
            except (IngestionError, ValueError):
                truncated = True
                continue
            if normalized != rel:
                # Keep the writer aligned with the reader/verifier; such a
                # path could never verify later.
                truncated = True
                continue
            try:
                candidate_real = os.path.realpath(str(path))
                inside = (
                    os.path.commonpath([root_real, candidate_real]) == root_real
                )
            except (OSError, ValueError):
                inside = False
            if not inside:
                truncated = True
                continue

            limit = min(config.MAX_FILE_SIZE_BYTES, remaining)
            try:
                digest_hex, consumed, over = _read_and_hash_bounded(path, limit)
            except OSError:
                truncated = True
                continue
            if over:
                truncated = True
                if limit == remaining:
                    # The total-size budget is what stopped us: do not read
                    # any further file.
                    stopped = True
                    break
                continue
            files.append(
                IngestManifestEntry(
                    source_rel_path=rel,
                    sha256=digest_hex,
                    origin=INGEST_ORIGIN_USER_PATH,
                    created_at=ingested_at,
                )
            )
            total_bytes += consumed
    files.sort(key=lambda e: e.source_rel_path)
    return IngestManifest(
        schema_version=_INGEST_MANIFEST_SCHEMA_VERSION,
        project_id=project_id,
        project_origin="path",
        created_at=ingested_at,
        truncated=truncated,
        files=files,
    )


def _persist_ingest_manifest(workspace: Path, manifest: IngestManifest) -> None:
    """Best-effort manifest persistence: failure must never break ingestion.

    Provenance is then simply absent, and every consumer fails closed rather
    than trusting unrecorded files.
    """
    try:
        save_ingest_manifest(workspace, manifest.model_dump_json())
    except OSError:
        log_event(
            logger, logging.WARNING, "ingest_manifest_write_failed",
            project_id=manifest.project_id,
        )


def save_upload(
    files: list[tuple[str, bytes]],
    workspace: Path | None = None,
) -> ProjectMeta:
    """Persist an uploaded folder, preserving relative directory structure.

    `files` is a list of (relative_path, content_bytes) pairs. Content is
    passed fully buffered by the API layer after per-file size checks.
    """
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    if len(files) > config.MAX_UPLOAD_FILES:
        raise IngestionError(
            status_code=413,
            detail=f"Too many files: {len(files)} (max {config.MAX_UPLOAD_FILES}).",
        )

    sanitized: list[tuple[str, bytes]] = []
    total = 0
    for rel, content in files:
        safe_rel = sanitize_relative_path(rel)
        size = len(content)
        if size > config.MAX_FILE_SIZE_BYTES:
            raise IngestionError(
                status_code=413,
                detail=f"File too large: {safe_rel} ({size} bytes, "
                       f"max {config.MAX_FILE_SIZE_BYTES}).",
            )
        total += size
        if total > config.MAX_TOTAL_SIZE_BYTES:
            raise IngestionError(
                status_code=413,
                detail=f"Total upload exceeds {config.MAX_TOTAL_SIZE_BYTES} bytes.",
            )
        sanitized.append((safe_rel, content))

    project_id = uuid.uuid4().hex
    dest_root = source_dir(ws, project_id).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    # Browser folder uploads carry the selected folder name as a path prefix
    # (e.g. "m11-success-demo/calc.py"). Strip it so the source tree matches
    # the project layout the user actually authored: /source/calc.py, not
    # /source/m11-success-demo/calc.py. The sandbox import root (PYTHONPATH=/source)
    # then resolves user + generated `from calc import add` identically.
    strip_prefix = _wrapper_prefix([rel for rel, _ in sanitized])

    # P1 ingest manifest timestamp: one timestamp for the ingestion act.
    ingested_at = _now()

    try:
        stored_paths: list[str] = []
        manifest_files: dict[str, IngestManifestEntry] = {}
        for safe_rel, content in sanitized:
            rel = safe_rel
            if strip_prefix and rel.startswith(strip_prefix + "/"):
                rel = rel[len(strip_prefix) + 1:]
            stored_paths.append(rel)
            final = (dest_root / rel).resolve()
            # Defence in depth: even after sanitization, verify containment.
            if not final.is_relative_to(dest_root):
                raise IngestionError(
                    status_code=400,
                    detail=f"Resolved path escapes workspace: {safe_rel}",
                )
            final.parent.mkdir(parents=True, exist_ok=True)
            final.write_bytes(content)
            # Duplicate stored paths are written in order (last write wins on
            # disk); the manifest records exactly that final state. Entries are
            # keyed by the platform's case-normalized path so aliases such as
            # "A.py"/"a.py" collapse deterministically on case-insensitive
            # filesystems (identity key elsewhere).
            manifest_files[os.path.normcase(rel)] = IngestManifestEntry(
                source_rel_path=rel,
                sha256=_sha256_hex(content),
                origin=INGEST_ORIGIN_USER_UPLOAD,
                created_at=ingested_at,
            )
    except Exception:
        # Never leave partial projects behind on failure.
        shutil.rmtree(project_dir(ws, project_id), ignore_errors=True)
        raise

    meta = ProjectMeta(
        project_id=project_id,
        name=derive_project_name([rel for rel, _ in sanitized]),
        origin="upload",
        file_count=len(sanitized),
        created_at=ingested_at,
        warnings=_upload_layout_warnings(stored_paths),
    )
    _write_meta(ws, meta)
    _persist_ingest_manifest(
        ws,
        IngestManifest(
            schema_version=_INGEST_MANIFEST_SCHEMA_VERSION,
            project_id=meta.project_id,
            project_origin=meta.origin,
            created_at=ingested_at,
            truncated=False,
            files=sorted(manifest_files.values(), key=lambda e: e.source_rel_path),
        ),
    )
    log_event(
        logger, logging.INFO, "project_uploaded",
        project_id=meta.project_id, name=meta.name, origin=meta.origin,
        file_count=meta.file_count,
    )
    return meta


def register_local_project(raw_path: str, workspace: Path | None = None) -> ProjectMeta:
    """Register an explicitly supplied local directory for READ-ONLY profiling.

    Validation rules:
    - path must exist and be a directory;
    - drive roots (e.g. C:\\) are rejected;
    - any path component matching a protected system directory name is rejected;
    - paths inside the platform workspace are rejected (self-analysis guard).

    Symlinks inside the project are NOT followed during scanning; resolving
    the user-supplied root itself is intentional (explicit user selection).
    """
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    try:
        resolved = Path(raw_path).expanduser().resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise IngestionError(
            status_code=400,
            detail=f"Path does not exist or cannot be resolved: {raw_path!r} ({exc})",
        ) from exc

    if not resolved.is_dir():
        raise IngestionError(status_code=400, detail=f"Not a directory: {resolved}")

    if len(resolved.parts) <= 1:
        raise IngestionError(
            status_code=400,
            detail="Refusing to analyze a filesystem/drive root.",
        )

    # Only check the first level under the drive/root. Protected system dirs
    # (Windows, Program Files) sit directly under the drive. Deep nesting
    # like C:\Users\girid\AppData\... is a legitimate user path.
    first_level = resolved.parts[1].casefold() if len(resolved.parts) > 1 else ""
    if first_level in {n.casefold() for n in config.PROTECTED_DIR_NAMES}:
        raise IngestionError(
            status_code=400,
            detail=f"Refusing protected/system location (matched: {first_level}).",
        )

    ws_resolved = ws.resolve()
    if resolved == ws_resolved or ws_resolved in resolved.parents:
        raise IngestionError(
            status_code=400,
            detail="Refusing to analyze a path inside the platform workspace.",
        )

    meta = ProjectMeta(
        project_id=uuid.uuid4().hex,
        name=resolved.name[:100],
        origin="path",
        source_path=str(resolved),
        created_at=_now(),
    )
    _write_meta(ws, meta)
    # P1 ingest manifest: record per-file provenance at the trusted path
    # ingestion event (registration), before any discovery runs. Read-only:
    # the user's directory is only ever read.
    _persist_ingest_manifest(
        ws, _build_path_manifest(resolved, meta.project_id)
    )
    log_event(
        logger, logging.INFO, "project_registered",
        project_id=meta.project_id, name=meta.name, origin=meta.origin,
    )
    return meta


def list_project_metas(workspace: Path | None = None) -> list[ProjectMeta]:
    """Enumerate registered projects in deterministic (project_id) order.

    Graceful index: directories without a meta.json are ignored, and a corrupt
    meta is skipped with a warning so one bad project can never break the
    whole list.
    """
    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    metas: list[ProjectMeta] = []
    if not ws.is_dir():
        return metas
    for child in sorted(ws.iterdir()):
        meta_path = child / _META_DIR / "meta.json"
        if not (child.is_dir() and meta_path.is_file()):
            continue
        try:
            metas.append(
                ProjectMeta.model_validate_json(meta_path.read_text(encoding="utf-8"))
            )
        except Exception:
            log_event(
                logger, logging.WARNING, "project_index_skip_corrupt",
                project_id=child.name,
            )
            continue
    metas.sort(key=lambda m: m.project_id)
    return metas
