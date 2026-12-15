"""Typed Pydantic models for project ingestion and profiling."""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.models.codemap import CodeMap
from app.models.diagnosis import DiagnosisResult
from app.models.evaluation import EvaluationResult
from app.models.execution import TestExecutionResult
from app.models.improvement import ImprovementResult
from app.models.repair import RepairResult
from app.models.retest import ReTestResult
from app.models.test_generation import TestGenerationResult
from app.models.test_plan import TestPlan

OriginMode = Literal["upload", "path"]
ComplexityLevel = Literal["Small", "Medium", "Large"]
FileCategory = Literal["source", "test", "documentation", "configuration", "other"]

# Provenance origins recorded by the trusted platform ingestion paths (P1
# ingest manifest). Assigned from the ingestion path that created the record,
# never derived from filenames.
INGEST_ORIGIN_USER_UPLOAD = "user_upload"
INGEST_ORIGIN_USER_PATH = "user_path"
IngestOrigin = Literal[
    "user_upload",
    "user_path",
    "platform_deterministic",
    "platform_ai",
    "unknown_legacy",
]


class ProjectFile(BaseModel):
    """A single scanned file (relative posix path within the project)."""

    path: str
    language: Optional[str] = None
    category: FileCategory
    size_bytes: int
    lines: int


class LanguageStatistics(BaseModel):
    """Per-language aggregates. Percentages are based on source-code line
    count across source + test files (not raw file count)."""

    name: str
    files: int
    source_lines: int
    percentage: float


class ProjectMetrics(BaseModel):
    total_files: int
    source_files: int
    test_files: int
    documentation_files: int
    configuration_files: int
    other_files: int
    total_lines: int
    source_lines: int
    # Syntax metrics: Python via ast; None = unavailable for this project's
    # languages (Java/JS/TS parsers are not integrated yet).
    functions: Optional[int] = None
    classes: Optional[int] = None
    methods: Optional[int] = None


class DetectedEndpoint(BaseModel):
    method: str
    path: str
    source_file: str
    line: int


class ApiInfo(BaseModel):
    endpoints_detected: int
    endpoints: list[DetectedEndpoint] = []


class ExistingTestInfo(BaseModel):
    files: int
    frameworks: list[str] = []
    example_files: list[str] = []


class DocumentationInfo(BaseModel):
    files: int
    paths: list[str] = []


class DependencyInfo(BaseModel):
    manifests: list[str] = []
    packages_detected: Optional[int] = None
    details: dict[str, str] = Field(default_factory=dict)


class ComplexityInfo(BaseModel):
    level: ComplexityLevel
    reasons: list[str] = []


class ProjectProfile(BaseModel):
    """Full deterministic profile of an ingested project."""

    schema_version: int = 1
    project_id: str
    name: str
    origin: OriginMode
    created_at: datetime
    languages: list[LanguageStatistics] = []
    metrics: ProjectMetrics
    tests: ExistingTestInfo
    documentation: DocumentationInfo
    dependencies: DependencyInfo
    api: ApiInfo
    complexity: ComplexityInfo
    warnings: list[str] = []
    # Populated only when total_files <= config.MAX_PROFILE_FILE_LIST.
    files: Optional[list[ProjectFile]] = None


class ProjectMeta(BaseModel):
    """Basic registration metadata, available before/without profiling."""

    project_id: str
    name: str
    origin: OriginMode
    source_path: Optional[str] = None  # path mode only
    file_count: Optional[int] = None   # upload mode only
    created_at: datetime
    profiled: bool = False
    # Advisory layout notices from ingestion (never fatal, never a verdict).
    warnings: list[str] = []


class IngestManifestEntry(BaseModel):
    """One ingested file's provenance record (P1 ingest manifest).

    ``source_rel_path`` is the stored, project-source-relative posix path.
    ``sha256`` is the server-computed hash of the exact stored bytes.
    ``origin`` comes from the ingestion path that created the record
    (``user_upload`` for uploads, ``user_path`` for registered local paths),
    never from the filename.
    """

    source_rel_path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    origin: IngestOrigin
    created_at: datetime


class IngestManifest(BaseModel):
    """Durable per-file ingestion provenance manifest stored under .meta/.

    ``truncated`` records that some files under the ingested tree were not
    recorded (file/size caps or unreadable files). Missing, malformed, or
    unverifiable manifests must never grant trusted status to any test —
    consumers fail closed on unverifiable provenance. ``schema_version`` and
    ``truncated`` are deliberately required: omission must fail validation,
    never silently default to a "complete" record.
    """

    schema_version: int
    project_id: str
    project_origin: OriginMode
    created_at: datetime
    truncated: bool
    files: list[IngestManifestEntry] = Field(default_factory=list)


class ProjectSummary(BaseModel):
    """Safe index-entry metadata for GET /api/projects.

    Field-for-field: ProjectMeta minus ``source_path`` (an absolute local
    path that must never be exposed through the index). Mirrors the exact
    field names/types of ProjectMeta so consumers can treat it as a subset.
    """

    project_id: str
    name: str
    origin: OriginMode
    file_count: Optional[int] = None   # upload mode only
    created_at: datetime
    profiled: bool = False


class ProjectDetails(ProjectMeta):
    """GET /api/projects/{id} response: metadata plus profile, code map, test plan, generated tests, execution, and diagnosis results."""

    profile: Optional[ProjectProfile] = None
    codemap: Optional[CodeMap] = None  # populated after discover
    test_plan: Optional[TestPlan] = None  # populated after plan
    test_generation: Optional[TestGenerationResult] = None  # populated after generate
    execution: Optional[TestExecutionResult] = None  # populated after execute
    diagnosis: Optional[DiagnosisResult] = None  # populated after diagnose
    improvement: Optional[ImprovementResult] = None  # populated after improve
    retest: Optional[ReTestResult] = None  # populated after retest
    evaluation: Optional[EvaluationResult] = None  # populated after evaluate
    repair: Optional[RepairResult] = None  # populated after repair
    # .meta artifacts that exist but failed validation (corrupt). Their sections
    # are null — never a fabricated value.
    corrupt_artifacts: list[str] = Field(default_factory=list)


class LocalPathRequest(BaseModel):
    path: str
