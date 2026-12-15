"""Central configuration constants for the AI Test Platform backend.

All resource limits and detection thresholds live here so there is a single
place to tune scanner behaviour. No magic numbers in service code.

A small deployment surface may be overridden through ``ATP_*`` environment
variables (documented in the root ``.env.example``). Overrides are parsed and
validated at import time: invalid values fail loudly at startup rather than
silently degrading, and configuration values are never logged. When no
variables are set, behaviour is identical to the legacy hard-coded defaults.
"""

import os
from pathlib import Path


def _env_str(name: str, default: str) -> str:
    """Return ``os.environ[name]`` if set to a non-empty value, else ``default``.

    An explicitly empty value is a misconfiguration and raises at import time.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip()
    if value == "":
        raise ValueError(f"Environment variable {name} must not be empty")
    return value


def _env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Like ``_env_str`` but parse and range-check an integer override."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {value}")
    return value


def _env_bool(name: str, default: bool) -> bool:
    """Like ``_env_str`` but parse a boolean override.

    Accepts 1/true/yes/on and 0/false/no/off (case-insensitive, padded
    values are stripped). Anything else raises at import time.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be a boolean (true/false/1/0), got {raw!r}")


# --- Workspace layout -------------------------------------------------------
BACKEND_DIR = Path(__file__).resolve().parents[2]
WORKSPACE_DIR = Path(_env_str("ATP_WORKSPACE_DIR", str(BACKEND_DIR / "workspace")))

# --- HTTP bind address (consumed by deployment launchers, not by the app) ---
# `uvicorn app.main:app` already defaults to 127.0.0.1:8000 when these are
# unset; they exist so deployments can override the bind address explicitly.
BACKEND_HOST = _env_str("ATP_BACKEND_HOST", "127.0.0.1")
BACKEND_PORT = _env_int("ATP_BACKEND_PORT", 8000, minimum=1, maximum=65535)

# --- Ingestion limits -------------------------------------------------------
MAX_UPLOAD_FILES = 5_000                    # files per upload request
MAX_FILES = 20_000                          # files scanned per project
MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024       # per-file content limit (2 MiB)
MAX_TOTAL_SIZE_BYTES = 200 * 1024 * 1024    # cumulative upload/scan limit
MAX_DEPTH = 20                              # directory traversal depth
UPLOAD_CHUNK_SIZE = 1024 * 1024             # streaming chunk for uploads
MAX_REL_PATH_LENGTH = 1_024                 # sanitized relative path length

# --- Profiling limits -------------------------------------------------------
MAX_PROFILE_FILE_LIST = 500                 # include file list up to this size
MAX_ENDPOINTS = 500                         # cap on detected API endpoints

# --- Directories never scanned (generated / dependency / VCS dirs) ----------
IGNORED_DIRS: frozenset[str] = frozenset({
    ".git", "node_modules", "__pycache__", ".pytest_cache", ".venv",
    "venv", "env", "dist", "build", "target", ".next", "coverage",
    "htmlcov", ".idea", ".vscode",
})

# --- Language detection (by extension) --------------------------------------
SOURCE_EXTENSIONS: dict[str, str] = {
    ".py": "Python",
    ".java": "Java",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript",
}

DOC_EXTENSIONS: frozenset[str] = frozenset({".md", ".rst"})

CONFIG_EXTENSIONS: frozenset[str] = frozenset({
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".xml",
    ".properties", ".gradle", ".kts", ".conf",
})

BINARY_EXTENSIONS: frozenset[str] = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg",
    ".pdf", ".zip", ".tar", ".gz", ".7z", ".rar", ".jar", ".war",
    ".exe", ".dll", ".so", ".dylib", ".class", ".pyc", ".pyo",
    ".woff", ".woff2", ".ttf", ".eot", ".otf", ".mp3", ".mp4", ".avi",
    ".db", ".sqlite", ".sqlite3", ".parquet", ".pkl", ".pickle",
})

# --- Dependency manifests ----------------------------------------------------
DEPENDENCY_MANIFESTS: tuple[str, ...] = (
    "requirements.txt", "pyproject.toml", "Pipfile",
    "pom.xml", "build.gradle", "build.gradle.kts",
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
)

# --- Local-path ingestion safety ---------------------------------------------
# Directory names that are rejected as any path component of a user-supplied
# local project path (exact, case-insensitive match per component).
PROTECTED_DIR_NAMES: frozenset[str] = frozenset({
    "windows", "program files", "program files (x86)", "programdata",
    "appdata", "$recycle.bin", "system volume information",
})

# --- Discovery limits --------------------------------------------------------
MAX_TESTABLE_TARGETS = 5_000                # functions/methods/classes in codemap
MAX_TEST_FUNCTIONS = 5_000                  # test functions discovered per project
MAX_MAPPING_ENTRIES = 10_000                # test-to-source mapping entries

# --- Complexity classification thresholds (documented in docs/architecture.md)
COMPLEXITY_LARGE_SOURCE_FILES = 100
COMPLEXITY_LARGE_SOURCE_LINES = 30_000
COMPLEXITY_SMALL_SOURCE_FILES = 20
COMPLEXITY_SMALL_SOURCE_LINES = 4_000

# --- Test plan risk scoring weights ------------------------------------------
RISK_WEIGHT_NO_TESTS = 0.40
RISK_WEIGHT_ARG_COUNT = 0.15
RISK_WEIGHT_ASYNC = 0.05
RISK_WEIGHT_NO_DOCSTRING = 0.05
RISK_WEIGHT_PUBLIC_METHOD = 0.10
RISK_WEIGHT_HIGH_COMPLEXITY = 0.15
RISK_WEIGHT_LOW_CONFIDENCE_MAP = 0.10

MAX_TEST_SPECS = 10_000

# --- Test scaffold generation limits -----------------------------------------
MAX_GENERATED_FILES = 1_000
MAX_GENERATED_FUNCTIONS = 10_000
MAX_SCAFFOLD_CONTENT_BYTES = 512 * 1024  # 512 KiB per generated file
MAX_EDGE_CASE_TESTS_PER_TARGET = 20

# --- Test execution limits ---------------------------------------------------
EXECUTION_TIMEOUT_SECONDS = 120           # max seconds per execution run
EXECUTION_MEMORY_LIMIT_MB = 512           # Docker --memory
EXECUTION_CPU_LIMIT = 1.0                 # Docker --cpus
EXECUTION_MAX_OUTPUT_BYTES = 1_048_576    # 1 MiB stdout/stderr capture limit
EXECUTION_IMAGE_NAME = _env_str("ATP_TESTRUNNER_IMAGE", "ai-test-platform-testrunner")
EXECUTION_DOCKERFILE = "docker/Dockerfile.testrunner"
# Docker Desktop (Windows/WSL2) can briefly report not-ready right after a
# container teardown or image build. Probe retries are bounded and the pipeline
# still fails closed (unavailable) when the daemon stays unreachable.
EXECUTION_DOCKER_PROBE_RETRIES = 2          # extra probes before declaring unavailable
EXECUTION_DOCKER_PROBE_RETRY_DELAY = 1.0    # seconds between probe retries

# --- Diagnosis limits (Milestone 7) ------------------------------------------
DIAGNOSIS_AI_ENABLED = _env_bool("ATP_LLM_ENABLE_DIAGNOSE", False)
DIAGNOSIS_MAX_FINDINGS = 100              # cap on findings per diagnosis run
DIAGNOSIS_MAX_TRACEBACK_BYTES = 32_768     # truncate stored tracebacks to this

# --- AI-assisted diagnosis limits (Milestone 17-C2) --------------------------
# DIAGNOSE_AI_MAX_FINDINGS: cap on deterministic findings forwarded to the
#   provider as context. Keeps prompts bounded and relevant; the deterministic
#   result itself is unaffected.
DIAGNOSE_AI_MAX_FINDINGS = 10

# --- Test improvement limits (Milestone 8) -----------------------------------
IMPROVE_AI_ENABLED = False                # local/private AI improvement is opt-in
IMPROVE_MAX_CHANGES = 100                 # cap on improvement changes per run
IMPROVE_MAX_TEST_FILES = 1_000            # cap on generated test files improved
IMPROVE_MAX_TEST_BYTES = 512 * 1024       # per improved file byte limit (512 KiB)

# --- Local inference layer (Milestone 17-A: interface only) ------------------
# Master switch, provider selection, and bounded per-call timeout for the
# provider-independent inference interface (app/agents/llm.py). M17-A ships
# no backend: enabling these without a registered backend fails safe through
# the existing deterministic fallbacks. Model loading and GPU inference arrive
# in M17-B as a separate sidecar process, never inside the API worker.
LLM_ENABLED = _env_bool("ATP_LLM_ENABLED", False)
LLM_PROVIDER = _env_str("ATP_LLM_PROVIDER", "none")
LLM_TIMEOUT_SECONDS = _env_int("ATP_LLM_TIMEOUT_SECONDS", 60, minimum=1, maximum=600)

# --- Local inference runtime (Milestone 17-B: sidecar only) ------------------
# Address, model identity, and bounds for the M17-B sidecar provider
# (app/inference/ollama_backend.py). The runtime is a separate OS process
# (never the API worker); the backend talks to it over loopback HTTP only.
# Inference stays disabled unless ATP_LLM_ENABLED is true AND ATP_LLM_PROVIDER
# names a registered backend. No model is downloaded or loaded by this repo.
LLM_ENDPOINT = _env_str("ATP_LLM_ENDPOINT", "http://127.0.0.1:11434")
LLM_MODEL = _env_str("ATP_LLM_MODEL", "qwen2.5-coder:7b")
LLM_CONNECT_TIMEOUT_SECONDS = _env_int(
    "ATP_LLM_CONNECT_TIMEOUT_SECONDS", 5, minimum=1, maximum=60
)
LLM_MIN_VRAM_MB = _env_int("ATP_LLM_MIN_VRAM_MB", 4096, minimum=0, maximum=131072)
LLM_MAX_PROMPT_CHARS = _env_int(
    "ATP_LLM_MAX_PROMPT_CHARS", 12000, minimum=1024, maximum=100000
)

# --- AI-assisted test generation (Milestone 17-C1: additive only) -----------
# Stage flag for AI-suggested test specs, overridable via
# ATP_LLM_ENABLE_GENERATE (default off): effective only together with
# ATP_LLM_ENABLED. AI specs
# are validated, grounded in the codemap, capped, and rendered with the
# deterministic renderer into separate test_ai_*.py files; raw model text is
# never written and never executed.
GENERATE_AI_ENABLED = _env_bool("ATP_LLM_ENABLE_GENERATE", False)
DISCOVER_AI_ENABLED = _env_bool("ATP_LLM_ENABLE_DISCOVER", False)
GENERATE_AI_MAX_SPECS = 50                # cap on AI specs rendered per run
GENERATE_AI_MAX_BODY_CHARS = 4000         # cap on one AI test body (chars)
# --- AI test-body grammar bounds (F1 expanded grammar) -----------------------
# All enforced in the validator (fail-closed); the sandbox timeout/memory
# caps remain the backstop. Bodies are small test functions: a 10-line body
# is roughly 60-100 AST nodes.
GENERATE_AI_MAX_BODY_NODES = 500         # cap on AST nodes per test body
GENERATE_AI_MAX_NESTING_DEPTH = 3        # cap on control-structure nesting
GENERATE_AI_MAX_LOOP_ITERATIONS = 100    # cap on static iterations per loop
GENERATE_AI_MAX_COLLECTION_LEN = 100     # cap on literal collection length
GENERATE_AI_MAX_STRING_CHARS = 1000      # cap on one string literal (chars)
# --- AI provider context evidence (F2 accuracy) -----------------------------
# The suggest-tests context may carry a bounded source snippet per planned
# target so oracles are derived from visible semantics instead of guessed
# from names. Snippets are evidence only: model output stays untrusted and
# faces the unchanged AST validator, renderer gates, and sandbox.
GENERATE_AI_MAX_SOURCE_CHARS_PER_TARGET = 2000  # cap on snippet chars/target
# --- AI provider context evidence, continued (F3 robustness) ---------------
# Total evidence budget across all targets in one suggest-tests call: the
# transport truncates the prompt at LLM_MAX_PROMPT_CHARS, so evidence must
# fit well under it instead of relying on mid-JSON truncation.
GENERATE_AI_MAX_CONTEXT_EVIDENCE_CHARS = 8000  # cap on all snippets/call
# Deterministic boundary-input hints per target (below/at/above comparison
# thresholds found in the shown source). Small enough to quote verbatim.
GENERATE_AI_MAX_BOUNDARY_HINTS = 9  # cap on boundary_hints entries/target

# --- Autonomous pipeline improvement loop ------------------------------------
# AUTO_IMPROVEMENT_MAX_ROUNDS: maximum Improve -> Execute -> Diagnose rounds the
#   autonomous orchestrator runs before pausing at the re-test decision gate.
#   Hard-capped at AUTO_IMPROVEMENT_MAX_ROUNDS_HARD_MAX so configuration can
#   never create an effectively unlimited loop.
AUTO_IMPROVEMENT_MAX_ROUNDS = 3
AUTO_IMPROVEMENT_MAX_ROUNDS_HARD_MAX = 10

# --- Autonomous pipeline repair loop -----------------------------------------
# AUTO_REPAIR_MAX_ROUNDS: maximum applied-repair rounds per pipeline run,
# overridable via ATP_AUTO_REPAIR_MAX_ROUNDS (integer 1..hard-max, validated at
# import). A new round starts only after a repair was applied AND sandbox final
# validation still reports failing tests, the failing-test set changed, and
# actionable failures remain. The default of 20 lets a project with several
# independent defects reach every evidence-supported candidate instead of
# stopping after the first few (the previous default of 3 could exhaust the
# budget before a lower-confidence candidate was ever attempted). Hard-capped
# at AUTO_REPAIR_MAX_ROUNDS_HARD_MAX so configuration can never create an
# effectively unlimited loop; without progress (identical failing set) the
# loop still stops early regardless of remaining rounds.
AUTO_REPAIR_MAX_ROUNDS = _env_int(
    "ATP_AUTO_REPAIR_MAX_ROUNDS", 20, minimum=1,
    maximum=50)
AUTO_REPAIR_MAX_ROUNDS_HARD_MAX = 50

# --- Source repair limits (Milestone 11) -------------------------------------
# REPAIR_MAX_ATTEMPTS: maximum distinct evidence-supported candidates validated
#   per repair run, overridable via ATP_REPAIR_MAX_ATTEMPTS (integer 1..hard-max,
#   validated at import). Phase 5A validates the whole slice even after an
#   earlier pass, so a higher limit lets independent defects combine into one
#   fully re-validated batch; it never weakens a gate.
#   Bounds: hard-capped at REPAIR_MAX_ATTEMPTS_HARD_MAX by the service.
# REPAIR_MAX_WORKERS: concurrent candidate validations (each in its own
#   isolated workspace AND its own uniquely-named container). 1 validates the
#   slice lazily in pool order; higher values validate it concurrently and
#   collect results in pool order. Either way every completed attempt is
#   recorded and the first passer leads batch composition.
# REPAIR_MAX_BATCH_SIZE: maximum candidates combined into one isolated
#   batch-validation run. Batches with overlapping source edits are refused.
REPAIR_MAX_WORKERS = _env_int(
    "ATP_REPAIR_MAX_WORKERS", 1, minimum=1, maximum=8)
REPAIR_MAX_BATCH_SIZE = _env_int(
    "ATP_REPAIR_MAX_BATCH_SIZE", 4, minimum=1, maximum=8)
REPAIR_MAX_ATTEMPTS = _env_int(
    "ATP_REPAIR_MAX_ATTEMPTS", 3, minimum=1, maximum=10)
REPAIR_MAX_ATTEMPTS_HARD_MAX = 10

# --- AI-assisted repair limits (Milestone 17-C3) ------------------------------
# Stage flag for AI-suggested repair candidates, overridable via
# ATP_LLM_ENABLE_REPAIR (default off): effective only together with
# ATP_LLM_ENABLED. Accepted candidates join the deterministic pool and face
# the identical isolated validation, approval, and final-validation gates.
REPAIR_AI_ENABLED = _env_bool("ATP_LLM_ENABLE_REPAIR", False)
REPAIR_AI_MAX_CANDIDATES = 3              # cap on AI candidates per repair run
REPAIR_AI_MAX_PATCH_CHARS = 2000          # cap on one before/after patch text

# --- Provenance-aware trusted policy gate (Design 02 §3.2/§6.1) --------------
# REPAIR_TRUSTED_POLICY: enables Strategy C (file-scoped, provenance-aware
# candidate decisions), overridable via ATP_REPAIR_TRUSTED_POLICY (default
# off). Off: Strategy A / bare-name rules are the only decision path and
# persisted artifacts are byte-identical to before (no provenance reads, no
# file-scoped parsing, no acknowledgement states). On: a candidate is decided
# by the §3.2 truth table only when the P4-P6 file-scoped evidence is complete
# and content-bound; incomplete/stale/ambiguous evidence falls back to
# Strategy A. Generated-test regressions become recorded diagnostics that
# require a server-enforced acknowledgement before approval; trusted
# regressions always reject and no gate is weakened.
REPAIR_TRUSTED_POLICY = _env_bool("ATP_REPAIR_TRUSTED_POLICY", False)

# --- Evaluation limits (Milestone 10) ----------------------------------------
# Each setting: name / purpose / safe default / bounds.
# EVALUATION_MAX_MUTANTS: cap on total mutants generated+executed per evaluation.
#   Purpose: mutation testing multiplies test execution; bound it hard.
#   Bounds: >= 0. 0 disables mutation execution (returns no-op, not run).
EVALUATION_MAX_MUTANTS = 20
# MUTATION_TIMEOUT_SECONDS: per-mutant test execution timeout in the sandbox.
#   Purpose: prevent one slow mutant from blocking the whole evaluation.
#   Bounds: > 0.
MUTATION_TIMEOUT_SECONDS = 30
# EVALUATION_TOTAL_TIMEOUT_SECONDS: overall wall-clock budget for an evaluation.
#   Purpose: resource protection for the total run across all components.
#   Bounds: > 0.
EVALUATION_TOTAL_TIMEOUT_SECONDS = 300
# COVERAGE_TIMEOUT_SECONDS: per coverage measurement execution timeout.
#   Purpose: bound coverage execution (reuses the execution-limit philosophy).
#   Bounds: > 0.
COVERAGE_TIMEOUT_SECONDS = 120
# BENCHMARK_WARMUP_RUNS: warm-up runs excluded from recorded measurements.
#   Purpose: allow the sandbox/runtime to stabilise before measurement.
#   Bounds: >= 0.
BENCHMARK_WARMUP_RUNS = 2
# BENCHMARK_MEASURED_RUNS: measured runs used for min/mean/median.
#   Purpose: keep benchmarking bounded and produce interpretable stats.
#   Bounds: >= 1.
BENCHMARK_MEASURED_RUNS = 5
# BENCHMARK_TIMEOUT_SECONDS: per benchmark run execution timeout.
#   Purpose: prevent a benchmark measuring an unbounded workload.
#   Bounds: > 0.
BENCHMARK_TIMEOUT_SECONDS = 120

# --- Pipeline stuck detection (M15 persistence & recovery) -------------------
# A pipeline left in `running` for longer than this without persisted progress
# is considered abandoned and is recovered to `unavailable` (never silently
# re-run); the existing human Resume path then re-runs the interrupted stage.
PIPELINE_STUCK_TIMEOUT_SECONDS = _env_int(
    "ATP_PIPELINE_STUCK_TIMEOUT_SECONDS", 1800, minimum=1
)
