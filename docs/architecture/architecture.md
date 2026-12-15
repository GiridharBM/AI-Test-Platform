# Architecture

Status legend:

- **Implemented** — exists in the codebase today
- **Planned** — designed for, scheduled in upcoming milestones
- **Future/Research** — under consideration, not designed yet

## Current Foundation (Implemented — M1–M17)

```
┌──────────────────────────────────────────────┐
│ browser / curl                                │
│  POST /api/projects/upload   (folder upload)  │
│  POST /api/projects/from-path  (local dir)    │
│  POST /api/projects/{id}/profile              │
│  POST /api/projects/{id}/discover             │
│  POST /api/projects/{id}/plan                 │
│  POST /api/projects/{id}/generate             │
│  POST /api/projects/{id}/execute              │
│  POST /api/projects/{id}/diagnose             │
│  POST /api/projects/{id}/improve              │
│  POST /api/projects/{id}/retest               │
│  POST /api/projects/{id}/evaluate             │
│  GET  /api/projects/{id}                      │
└─────────────────────┬────────────────────────┘
                      │ HTTP
┌─────────────────────┴────────────────────────┐
│ backend/                                      │  FastAPI + Uvicorn
│  app/main.py          GET /health, static UI  │
│  app/api/projects.py   project endpoints      │
│  app/core/config.py    limits & thresholds    │
│  app/models/                                    │
│    project.py          Pydantic schemas (M2)  │
│    codemap.py          Code map schemas (M3)  │
│    test_plan.py        Test plan schemas (M4) │
│    test_generation.py  Generated test schemas  │
│    execution.py        Execution result schemas│
│    diagnosis.py        Diagnosis schemas (M7) │
│    improvement.py      Improvement schemas (M8)│
│    retest.py           Re-test schemas (M9)   │
│    evaluation.py       Evaluation schemas (M10)│
│  app/services/                                 │
│    project_ingestion.py  upload + path mgmt   │
│    project_profiler.py   deterministic scan   │
│    code_analyzer.py      Python ast analysis  │
│    test_discovery.py     test func extraction │
│    project_discovery.py  discovery orchestrator│
│    call_graph.py        function-level calls   │
│    risk_scorer.py       target risk scoring   │
│    test_planner.py      plan generation       │
│    test_generator.py    scaffold generation   │
│    improvement.py       deterministic improve│
│    retest.py            deterministic re-test│
│  app/execution/                                 │
│    runner.py            Docker sandbox runner  │
│  app/agents/                                   │
│    diagnose.py          deterministic diagnosis│
│    llm.py               optional AI boundary   │
│  app/evaluation/                                │
│    sandbox.py           M6-security sandbox    │
│    coverage.py          dynamic coverage (M10) │
│    mutation.py          bounded mutation (M10) │
│    benchmark.py         CPU/GPU bench (M10)    │
│    orchestrator.py      evaluation orchestration│
│  app/code_intelligence/  future               │
│  workspace/          ingested project copies  │
│ docker/                                        │
│    Dockerfile.testrunner  test runner image    │
└───────────────────────────────────────────────┘
```

### Milestone 16-B — Containerization & Topology (Implemented)

Production topology: `browser → frontend/nginx → FastAPI backend → Docker socket → dynamic testrunner containers`.

- **Compose topology (`compose.yaml`)** — three services: `backend`, `frontend`, and a build-only `testrunner` profile. Only the frontend is host-published (`${ATP_FRONTEND_PORT:-8080}:80`); the backend publish port 8000 is never exposed to the host. Frontend depends on backend `service_healthy` (readiness gate = `/ready`).
- **nginx (`frontend/nginx.conf`)** — serves the compiled React SPA with history-mode fallback; proxies `/api/*`, `/health`, `/ready` same-origin to `backend:8000`. **`POST /api/projects/from-path` is excluded (404) at the proxy** because it can register arbitrary existing container-filesystem paths; it remains available for bare-metal/local development only (see `docs/deployment.md`).
- **Backend image** — pinned `python:3.14.6-slim` (M16-A runtime), pinned Docker CLI (`docker:29.6.1-cli`), runtime requirements only, non-root UID 1000, single uvicorn worker, `--host/--port` wired from the M16-A `ATP_BACKEND_HOST/PORT` variables. Contains `/app/docker/Dockerfile.testrunner` (frozen M16-A file) so the existing runtime image-build fallback still works.
- **Workspace** — identical-path bind mount `host:/var/lib/ai-test-platform/workspace` ↔ `container:/var/lib/ai-test-platform/workspace`, with `TMPDIR` under it, because the sandbox runner passes absolute temp paths as bind mounts to the host daemon. Named volumes cannot satisfy this identity requirement.
- **Docker socket** — mounted only into the backend; app user runs non-root and uses the host Docker group GID (`group_add: ${ATP_DOCKER_GID:-999}`). **This is host-root-equivalent access by design**; the sandboxed testrunner flags (`--network none`, `--read-only`, tmpfs, resource limits, non-root) are unchanged.
- Single worker only — per-project in-process pipeline locks and the inline pipeline do not support multiple workers. No auth/TLS/CORS redesign in this milestone.

Implemented components (Milestone 9 & 10):

- **Deterministic test improvement** — consumes a `DiagnosisResult` plus the project's CodeMap, TestPlan, and generated tests; locates `NotImplementedError` scaffold placeholders and replaces them with evidence-based import-and-invoke bodies
- **Placeholder regeneration** — a deterministic body (correct module import plus invocation with literals taken only from the M4 TestPlan's explicit edge-case evidence) written into the matching generated-test function; sibling edge-case helpers untouched
- **No fabricated behavior** — never invents inputs (no `add(0, 0)`), never asserts a behavioral result, never suppresses failures; reports `blocked`/`no_change` with an explicit reason when evidence is insufficient (no plan-pinned input, unresolvable target, class/method instantiation, non-`NotImplementedError` categories)
- **Sandboxed writes** — only under `workspace/{id}/generated_tests/`, `*.py` only, path-guarded, size-limited, atomic; `source/` and `.meta/` never written
- **Improvement persistence** — structured results under `.meta/improvement.json`
- **Improvement API** — POST /{id}/improve and improvement on GET /{id}; does not trigger a re-test loop (Re-test is implemented as M9; source code repair remains human-gated and out of scope)

- **Deterministic re-test verification** — consumes M8 `ImprovementResult` (improved tests), M7 `DiagnosisResult`, and previous M6 `TestExecutionResult`; re-tests only `status == "improved"` tests in the M6 Docker sandbox
- **M6 Docker sandbox reuse** — reuses the existing `execute_tests` runner; no second execution mechanism; M6 security model intact (`--network none`, `--read-only`, `--tmpfs /tmp:size=64m`, `--memory`, `--cpus`, `--rm`, source read-only copy, timeout, output limits)
- **Baseline comparison** — correlates re-test file statuses against M6 prior execution and M7 diagnosed function failures; derives per-test verdicts: `fixed`, `still_failing`, `regression`, `passed`, `blocked`, `unavailable`
- **No source repair** — never modifies original source code; writes only `.meta/retest.json`; no improvement loop, no autonomous repair, no AI inference
- **Retest persistence** — structured results under `.meta/retest.json`
- **Retest API** — POST /{id}/retest and retest on GET /{id}

Milestone 10 (also implemented):

- **Evaluation orchestrator** — consumes the M9 re-test context and the project's source + generated tests, runs three independent components, and packs them into a single `EvaluationResult` persisted under `.meta/evaluation.json`
- **Dynamic Python execution coverage** — runtime measurement of which source lines/branches the generated tests actually exercise, measured with the established `coverage` package **inside the M6 Docker sandbox** (installed in the sandbox image only; the backend never imports it). Separate from the M3 static `CoverageSummary`. Reports per-file executable/covered lines, missing lines, and line/branch percentages; branch data reported only when the tool produces it (never fabricated)
- **Bounded Python mutation testing** — AST-based operator/comparison/boolean/augmented-assign mutations applied to isolated temporary source copies, each executed against the tests in the sandbox, classified `killed`/`survived`/`timeout`/`error`; score = killed / (killed + survived), denominator documented; bounded by `EVALUATION_MAX_MUTANTS`, per-mutant timeout, and an overall wall-clock budget; mutated sources are always removed
- **Bounded CPU/GPU benchmark** — times the sandboxed test-execution workload over bounded warm-up + measured runs, reporting min/mean/median; GPU availability probed honestly (unavailable when no GPU environment exists; no fabricated GPU numbers); measurements are variable by nature and never used as logical IDs
- **M9 → M10 behavior** — evaluation proceeds for every M9 status; `no_op`/`blocked` add explicit warnings; `unavailable` preserves unavailable execution-dependent components; missing optional components never silently become success
- **Security & idempotency** — all executable code runs under the M6 sandbox security model (`--network none`, `--read-only`, `--tmpfs`, `--memory`, `--cpus`, timeout, output caps, `--rm`, cleanup); no host execution, no source modification, no M8/M9 trigger, no leftover mutation artifacts; deterministic static metrics and stable result ordering

- **Deterministic failure diagnosis** — parses M6 execution output into structured findings (what failed, how it failed, category, severity)
- **Failure classification** — deterministic categories: assertion, exception, import_error, timeout, collection_error, syntax_error, unknown
- **Stable failure fingerprinting** — path-normalised SHA-256 signatures for repeatable diagnostics
- **Code map linkage** — read-only resolution of failures to source locations with evidence-based confidence
- **Optional local/private AI boundary** — thin `llm.analyze(context)` interface, off by default, no external calls, no AI infrastructure
- **Diagnosis persistence** — structured results under .meta/diagnosis.json
- **Diagnosis API** — POST /{id}/diagnose and diagnosis on GET /{id}

Milestone 6 (also implemented):

- **Sandboxed test execution** — Docker-based isolated pytest execution with no network access
- **Read-only source bind** — when a project has a `source/` snapshot, a read-only *copy* of it is mounted at `/source` (with `PYTHONPATH=/source`) so improved generated tests (e.g. `from app import add`) can import scanned code; the host source is never mounted directly and cannot be modified by the read-only container
- **Resource limits** — configurable timeout, memory, CPU, and output size
- **Structured results** — per-file pass/fail/error status, stdout/stderr, duration, exit code
- **Automatic cleanup** — temp directories and Docker containers removed after execution
- **Docker-unavailable handling** — graceful degradation when Docker is not running
- **Execution persistence** — results stored under .meta/execution.json

- **Deterministic test scaffold generation** — template-based production of syntactically valid Python test files from the test plan
- **Framework-aware output** — generates pytest-style or unittest-style scaffolds based on detected framework
- **Edge-case test functions** — each TestSpec edge case becomes an individual test function
- **Async target scaffolding** — pytest.mark.asyncio markers for async targets
- **Class-based method scaffolds** — proper setUp and instantiation patterns for method targets
- **Safe placeholders** — NotImplementedError bodies ensure tests fail safely without executing untrusted code
- **Generated test persistence** — files written to workspace, metadata under .meta/test_generation.json

### Milestone 4 (also implemented)

- **Test plan generation** — deterministic, prioritised test specifications derived from code map and profile
- **Risk scoring** — configurable weighted scoring using test coverage, argument count, async, docstrings, public method, project complexity, mapping confidence, and fan-in
- **Function-level call graph** — lightweight AST-based caller/callee analysis for fan-in risk signals
- **Edge-case inference** — parameter-name heuristics suggesting specific edge cases per function argument
- **Test specification assembly** — priority, test type, suggested name, preconditions, related tested targets
- **Test plan persistence** — filesystem-based JSON storage under `.meta/test_plan.json`

### Milestone 3 (also implemented)

- **Code map generation** — deterministic per-file Python ast analysis producing structured source/test metadata
- **Source module analysis** — functions, classes, methods with signatures, decorators, docstrings, line ranges, imports
- **Test function discovery** — test_*/_test extraction with decorators, assertion counts, line ranges
- **Test-to-source mapping** — heuristic name similarity and import analysis with confidence scores
- **Testable target registry** — functions, methods, classes annotated with test coverage info
- **Coverage summary** — aggregate statistics: tested/untested targets, coverage percentage
- **Code map persistence** — filesystem-based JSON storage under `.meta/codemap.json`

### Milestone 2 (also implemented)

- **Project ingestion** — folder upload preserving relative structure; local filesystem path registration (READ-ONLY)
- **Path safety** — traversal prevention, protected-dir rejection, filesystem root blocking, workspace self-analysis guard
- **Resource limits** — configurable max files (20k), max file size (2 MiB), max total size (200 MiB), max depth (20), all in `core/config.py`
- **Language detection** — Python, Java, JavaScript, TypeScript by file extension
- **File metrics** — source/test/doc/config/other classification; line counts; binary exclusion
- **Python AST analysis (aggregate)** — functions, classes, methods via `ast` module
- **Test detection** — name patterns, directory conventions; framework detection (pytest, unittest, JUnit, TestNG, Jest, Vitest, Mocha) from manifest evidence
- **Documentation detection** — markdown, RST, README files
- **Dependency manifest detection** — requirements.txt, pyproject.toml, Pipfile, pom.xml, build.gradle, package.json with basic package counts
- **API route detection** — FastAPI/Flask decorators, Express-style declarations, Spring `@Mapping` annotations
- **Complexity classification** — Small / Medium / Large based on source file count and line count thresholds
- **Profile persistence** — filesystem-based JSON storage (no database)
- **Minimal frontend** — static HTML/JS ingestion UI served at `/`

### Milestone 1 (also implemented)

- Package layout for future subsystems (`agents`, `code_intelligence`, `execution`, `evaluation`)
- Pytest-based health endpoint test
- `.gitignore` for Python, Node.js, IDE, OS, models, workspace

### Milestone 11 — Source Repair (Implemented)

- **Source-code repair with human approval** — consumes M8 `ImprovementResult` and M9 `ReTestResult` to apply targeted fixes to generated test files
- **Deterministic repair** — evidence-based modifications to test scaffolds; never modifies original source code
- **Human approval gate** — repair requires explicit approval before applying changes to the workspace
- **Crash-safe application (Phase 5G)** — multi-file approval writes a durable transaction journal (`.meta/repair_transaction.json`) after staging and before the first replacement. A later approval reconciles an interrupted run: it completes only files still matching the recorded original, fails closed naming the files when current content matches neither recorded state (third-party edits are never overwritten), and re-runs final validation without re-applying when the source is already patched
- **No cross-file atomicity claim** — each file replacement is individually atomic (temp + `os.replace`); the file set is not, so recovery reconciles instead of pretending atomicity
- **Repair persistence** — structured results under `.meta/repair.json`
- **Repair API** — POST /{id}/repair and repair on GET /{id}

### Milestone 14 — Source Resolution (Implemented)

- **Origin-aware source root resolution** — canonical `source_root()` resolver for both upload and path-origin projects
- **Pipeline resume** — surfaced in the UI for failed/unavailable pipelines
- **Results digest alignment** — final-validation outcome correctly maps to pipeline terminal states
- **Cross-origin consistency** — re-test, evaluation, and standalone execute all use the registered source path

### Milestone 15 — Persistence & Recovery (Implemented)

- **Atomic JSON writes** — all `.meta/` persistence uses atomic write patterns
- **Pipeline stuck detection** — pipelines left in `running` beyond `ATP_PIPELINE_STUCK_TIMEOUT_SECONDS` (default 1800s) are recovered to `unavailable`
- **Stale result handling** — orphaned execution/diagnosis/improvement results are cleaned up on recovery
- **Observability** — readiness endpoint (`/ready`) reports workspace and Docker runtime status
- **Project discovery** — automatic discovery of projects in the workspace directory
- **Upload/start failure handling** — graceful degradation when ingestion or pipeline start fails

### Milestone 16 — Configuration, Containerization, CI (Closed — Verified)

**M16-A — Configuration & Reproducibility:**

- **Centralized configuration** — `app/core/config.py` with `ATP_*` environment variable overrides
- **Pinned dependencies** — exact-pinned runtime and dev dependencies in `requirements.txt` and `requirements-dev.txt`
- **Pinned base images** — `python:3.14.6-slim`, `docker:29.6.1-cli`, `node:22.20.0-alpine`, `nginx:1.28.0-alpine`, `python:3.12.14-slim` (testrunner)
- **Python version pinning** — `.python-version` = 3.14, CI uses 3.14.6

**M16-B — Containerization & Topology:**

- **Compose topology** — `browser → frontend/nginx → FastAPI backend → Docker socket → dynamic testrunner containers`
- **Non-root backend** — UID 1000, `setpriv --keep-groups` for Docker socket access
- **Identical-path workspace bind** — host and container share `/var/lib/ai-test-platform/workspace`
- **nginx security boundary** — `from-path` excluded at proxy (404)
- See [M16-B Containerization](../milestones/M16-B-containerization.md) for full details

**M16-C — CI & Release:**

- **CI workflow** — `python -m pytest -q` for backend, `npx vitest run` + typecheck + build for frontend, compose validation, container build
- **Release workflow** — tag-triggered, build-all-then-publish, GHCR publishing with semver/sha/latest tags
- **Published images** — v0.1.0 images on GHCR (backend, frontend, testrunner)
- See [M16-C CI/Release](../milestones/M16-C-ci-release.md) for full details

## M17 — Local AI Inference (Implemented, Disabled by Default)

The platform includes an optional, provider-independent local inference layer. With AI flags off (the default), the deterministic pipeline is unchanged.

- **M17-A — Provider interface:** `app/agents/llm.py` defines the provider protocol, registration, timeout handling, and output validation; no backend is registered unless explicitly configured.
- **M17-B — Ollama sidecar runtime:** loopback-only local model serving; GPU/VRAM probing and verification tooling (`app/inference/gpu.py`, `backend/scripts/llm_verify.py`). Local RTX 5060 partial offload was verified; see [M17-B GPU verification](m17b-gpu-verification.md).
- **M17-C1 — AI-assisted test generation:** validated suggestions rendered into separate `test_ai_*.py` files; raw model text is never written or executed.
- **M17-C2 — AI-assisted diagnosis:** optional, validated findings layered on deterministic diagnosis.
- **M17-C3 — AI-assisted repair candidates:** optional candidates stay inside the human approval workflow; deterministic repair remains available.
- **M17-D / E1–E3 — Evaluation and hardening:** fixture harness, adversarial validation, diagnosis/repair evaluation, and release-readiness checks. See [AI Inference](ai-inference.md) and the evaluation documents under `docs/architecture/`.

The deterministic pipeline remains the default and authoritative path. AI findings and candidates carry provenance and fail safe to deterministic behavior.

## PLANNED — NVIDIA DGX B200 / H200

The following remain planned and are **not integrated**:

- NVIDIA DGX B200 / H200 deployment for larger GPU experiments.
- H200 access confirmation and production GPU infrastructure.
- Larger-scale GPU-aware evaluation and resource scheduling beyond the local workstation setup.

The local RTX 5060 inference path is implemented and previously verified (partial offload). See [M17 DGX B200](../milestones/M17-dgx-b200.md) and [GPU Architecture](gpu-architecture.md).

## Future/Research

- Tree-sitter and code-aware RAG.
- Qdrant vector storage for embeddings.
- Next.js live-agent activity dashboard.
- GitHub repository integration.
- Java, JavaScript, and TypeScript support.
- Advanced mutation strategies beyond the M10 bounded operator set.
- Cloud/distributed benchmarking.
- Authentication/authorization, TLS, and multi-tenant deployment hardening.

## Not Implemented

No RAG, embeddings, vector database, Tree-sitter, Next.js live-agent dashboard, GitHub API integration, authentication/TLS, PostgreSQL, Redis/Celery, Java/JavaScript/TypeScript evaluation, PyTorch/Hugging Face model serving, or DGX B200/H200 integration. Local AI inference via the Ollama sidecar is implemented but optional and off by default; deterministic stages remain the default. Source repair is implemented (M11) and requires explicit human approval. Test execution and evaluation require the Docker sandbox; native Python execution without Docker is not supported.
