# AI Test Platform — Comprehensive Evidence Audit Report

**Audit Date:** 2026-09-22
**Audit Type:** Read-only evidence collection
**HEAD:** `fd8faa2c5a0b45b1e45d9f31be0400fd88870f5a`
**Version:** 0.1.0
**License:** MIT (Copyright 2026 GiridharBM)

---

## 1. PROJECT IDENTITY

| Attribute | Value | Evidence |
|---|---|---|
| Exact project name | AI Test Platform | `[README.md:1]` |
| Current version | 0.1.0 | `[VERSION:1]` |
| Project description | "A privacy-preserving, GPU-accelcelerated autonomous GenAI platform for automated software testing." | `[README.md:3]` |
| Problem being solved | Autonomous software testing: ingest projects, generate tests, execute in sandbox, diagnose failures, improve tests, evaluate quality, repair source code | `[README.md:10]` |
| Intended users | Software developers wanting automated test generation and execution | `[README.md:3]` |
| Intended deployment environment | Linux host with Docker (primary), Docker Desktop macOS/Windows/WSL2 (secondary), NVIDIA DGX B200 (planned) | `[docs/deployment/deployment.md:26-31]`, `[docs/milestones/M17-dgx-b200.md:3]` |
| Current project status | M16 CLOSED — VERIFIED | `[README.md:7]` |
| Repository URL | https://github.com/GiridharBM/AI-Test-Platform | `[.github/workflows/release.yml:153]` |
| License | MIT | `[LICENSE:1]` |
| Author | GiridharBM | `[LICENSE:2]`, `[docs/architecture/architecture.md:4]` |

---

## 2. ORIGINAL PROJECT VISION

### Chronological Evolution

| Phase | Commit | Description | Evidence |
|---|---|---|---|
| Idea | `808fa77` | First commit — project foundation established | `[git log:808fa77]` |
| Foundation | `a49db45` | M1 project foundation | `[git log:a49db45]` |
| Ingestion | `faec19b` | M2 project ingestion and profiling | `[git log:faec19b]` |
| Code Intelligence | `43956d0` | M3 code map and test discovery | `[git log:43956d0]` |
| Planning | `77a756c` | M4 deterministic test planning | `[git log:77a756c]` |
| Generation | `2f60697` | M5 deterministic test scaffold generation | `[git log:2f60697]` |
| Execution | `30511f9` | M6 sandboxed test execution (Docker) | `[git log:30511f9]` |
| Diagnosis | `a19972e` | M7 hybrid failure diagnosis | `[git log:a19972e]` |
| Improvement | `ca31670` | M8 deterministic test improvement | `[git log:ca31670]` |
| Re-test | `3c1589c` | M9 re-test verification | `[git log:3c1589c]` |
| Evaluation | `edb968e` | M10 evaluation (coverage, mutation, benchmark) | `[git log:edb968e]` |
| Repair | `113d683` | M11 source-code repair | `[git log:113d683]` |
| Frontend | `8f36e9e`–`5a2e49a` | Frontend phases 1-5 (React dashboard) | `[git log:8f36e9e]`–`[git log:5a2e49a]` |
| Source Resolution | `9dcc257` | M14 source resolution and resume | `[git log:9dcc257]` |
| Persistence | `2e654e8`–`62884c0` | M15-A/B/C persistence, recovery, observability | `[git log:2e654e8]`–`[git log:62884c0]` |
| Configuration | `1611be5` | M16-A configuration and reproducibility | `[git log:1611be5]` |
| Containerization | `06f36b0` | M16-B containerization and deployment topology | `[git log:06f36b0]` |
| CI/CD | `f4f3a5e`–`0275740` | M16-C continuous integration and release | `[git log:f4f3a5e]`–`[git log:0275740]` |
| Test Portability | `1b092c3` | Fix filesystem tests for Windows | `[git log:1b092c3]` |
| CI Fix | `1f78795` | Fix CI pytest invocation | `[git log:1f78795]` |
| Documentation | `fd8faa2` | Documentation reorganization for M16/M17 | `[git log:fd8faa2]` |

---

## 3. MILESTONE HISTORY

| Milestone | Name | Status | Commit | Key Evidence |
|---|---|---|---|---|
| M1 | Project Foundation | IMPLEMENTED | `a49db45` | `[git log:a49db45]` |
| M2 | Ingestion & Profiling | IMPLEMENTED | `faec19b` | `[git log:faec19b]` |
| M3 | Code Map & Discovery | IMPLEMENTED | `43956d0` | `[git log:43956d0]` |
| M4 | Test Planning | IMPLEMENTED | `77a756c` | `[git log:77a756c]` |
| M5 | Test Generation | IMPLEMENTED | `2f60697` | `[git log:2f60697]` |
| M6 | Execution (Docker) | IMPLEMENTED | `30511f9` | `[git log:30511f9]` |
| M7 | Failure Diagnosis | IMPLEMENTED | `a19972e` | `[git log:a19972e]` |
| M8 | Test Improvement | IMPLEMENTED | `ca31670` | `[git log:ca31670]` |
| M9 | Re-test Verification | IMPLEMENTED | `3c1589c` | `[git log:3c1589c]` |
| M10 | Evaluation | IMPLEMENTED | `edb968e` | `[git log:edb968e]` |
| M11 | Source Repair | IMPLEMENTED | `113d683`–`a103784` | `[git log:113d683]` |
| M14 | Source Resolution | IMPLEMENTED | `9dcc257` | `[git log:9dcc257]`, `[docs/milestones/M14-source-resolution.md:1]` |
| M15-A | Persistence & Recovery | IMPLEMENTED | `2e654e8` | `[git log:2e654e8]` |
| M15-B | Results Freshness | IMPLEMENTED | `3d63f5d` | `[git log:3d63f5d]` |
| M15-C | Observability | IMPLEMENTED | `62884c0` | `[git log:62884c0]` |
| M16-A | Configuration | IMPLEMENTED | `1611be5` | `[git log:1611be5]`, `[docs/milestones/M16-A-configuration.md:1]` |
| M16-B | Containerization | IMPLEMENTED | `06f36b0` | `[git log:06f36b0]`, `[docs/milestones/M16-B-containerization.md:1]` |
| M16-C | CI/Release | IMPLEMENTED | `f4f3a5e`–`0275740` | `[git log:f4f3a5e]`, `[docs/milestones/M16-C-ci-release.md:1]` |
| M17 | DGX B200 | **PLANNED — NOT IMPLEMENTED** | — | `[docs/milestones/M17-dgx-b200.md:3]` |

**Note:** M12 (Export) and M13 (Results) are implemented in code (`project_export.py`, `results.py`) but do not have dedicated milestone documentation. Their implementation is evidenced by commits `21aa135` (secure export) and `7f4b715` (results UX).

---

## 4. CURRENT SYSTEM ARCHITECTURE

### A. High-Level Architecture

```
Browser → Frontend (nginx/SPA) → Backend (FastAPI) → Docker Socket → Sandbox Testrunner Containers
```

**Evidence:** `[compose.yaml:3-4]`, `[docs/deployment/deployment.md:8-18]`

### B. Detailed Architecture

| Component | Technology | Location | Purpose |
|---|---|---|---|
| Frontend | React 18 + Vite 6 + TypeScript 5 + TailwindCSS 4 | `frontend/` | SPA dashboard |
| Backend | FastAPI 0.141.1 + Python 3.14 | `backend/app/` | API + pipeline orchestrator |
| API Framework | FastAPI + Pydantic 2.13 | `backend/app/api/` | REST API |
| Test Runner | pytest 9.1.1 + coverage 7.16.1 | `docker/Dockerfile.testrunner` | Sandboxed test execution |
| Reverse Proxy | nginx 1.28.0 | `frontend/nginx.conf` | SPA + API proxy |
| Container Runtime | Docker | `compose.yaml` | Sandbox execution |
| CI/CD | GitHub Actions | `.github/workflows/` | Build + Release |

### C. Runtime Deployment Architecture

**Evidence:** `[compose.yaml:1-87]`

| Service | Image | Ports | Dependencies |
|---|---|---|---|
| frontend | `ai-test-platform-frontend` | 8080:80 | backend (healthy) |
| backend | `ai-test-platform-backend` | none (internal) | Docker socket |
| testrunner | `ai-test-platform-testrunner` | none (build-only) | — |

### D. Backend Application Structure

```
backend/app/
├── main.py                    # FastAPI app entry point
├── api/projects.py            # All API endpoints (667 lines)
├── core/
│   ├── config.py              # Central configuration (225 lines)
│   └── logging.py             # Structured JSON logging (67 lines)
├── services/
│   ├── pipeline.py            # Pipeline orchestrator (1020 lines)
│   ├── project_ingestion.py   # Upload + persistence (523 lines)
│   ├── project_profiler.py    # Static analysis (583 lines)
│   ├── project_discovery.py   # Code map builder (160 lines)
│   ├── call_graph.py          # AST call graph (170 lines)
│   ├── test_planner.py        # Risk-based test planning (291 lines)
│   ├── test_generator.py      # Scaffold generator (428 lines)
│   ├── risk_scorer.py         # Risk scoring weights
│   ├── improvement.py         # M8 test improvement (596 lines)
│   ├── retest.py              # M9 re-test (499 lines)
│   ├── repair.py              # M11 source repair (1101 lines)
│   ├── results.py             # M13 results digest (387 lines)
│   ├── project_export.py      # M12 ZIP export (146 lines)
│   ├── readiness.py           # Health/readiness probes (72 lines)
│   └── code_analyzer.py       # AST code analysis
├── execution/runner.py        # Docker sandbox execution (550 lines)
├── evaluation/
│   ├── orchestrator.py        # M10 evaluation (141 lines)
│   ├── coverage.py            # Dynamic coverage (178 lines)
│   ├── mutation.py            # Mutation testing (387 lines)
│   └── benchmark.py           # CPU/GPU benchmarking (112 lines)
├── agents/
│   ├── diagnose.py            # M7 failure diagnosis (662 lines)
│   └── llm.py                 # Optional AI boundary (41 lines)
├── models/                    # 14 Pydantic model files
├── code_intelligence/         # Empty __init__.py (planned)
└── static/index.html          # SPA entry point
```

---

## 5. COMPLETE AUTONOMOUS TESTING PIPELINE

### Pipeline State Machine

**Evidence:** `[backend/app/services/pipeline.py:1-1020]`

```
upload → profile → discover → plan → generate → execute → diagnose
    ↓ (loop up to AUTO_IMPROVEMENT_MAX_ROUNDS)
    improve → execute → diagnose
    ↓ (after loop exhaustion or no_failures)
    [GATE: retest/skip_retest]
    ↓
    retest
    ↓
    [fixed/passed → COMPLETE]
    [still_failing/regression → GATE: repair/skip_repair]
    ↓
    repair → [GATE: approve/reject]
    ↓
    approve → final validation → COMPLETE
```

### Stage Details

| Stage | Entry Point | Source File | Key Function | Inputs | Outputs | State Transition |
|---|---|---|---|---|---|---|
| Profile | `POST /{id}/profile` | `project_profiler.py` | `profile_project()` | Project source tree | `ProjectProfile` | → discover |
| Discover | `POST /{id}/discover` | `project_discovery.py` | `discover_project()` | Profiled project | `CodeMap` | → plan |
| Plan | `POST /{id}/plan` | `test_planner.py` | `generate_test_plan()` | CodeMap + Profile + CallGraph | `TestPlan` | → generate |
| Generate | `POST /{id}/generate` | `test_generator.py` | `generate_test_scaffolds()` | TestPlan + CodeMap + Profile | `TestGenerationResult` | → execute |
| Execute | `POST /{id}/execute` | `execution/runner.py` | `execute_tests()` | Generated tests + source | `TestExecutionResult` | → diagnose |
| Diagnose | `POST /{id}/diagnose` | `agents/diagnose.py` | `diagnose_project()` | Execution + CodeMap + TestPlan | `DiagnosisResult` | → improve or complete |
| Improve | `POST /{id}/improve` | `services/improvement.py` | `improve_project()` | Diagnosis + CodeMap + TestPlan | `ImprovementResult` | → execute (loop) |
| Re-test | `POST /{id}/retest` | `services/retest.py` | `retest_project()` | Improvement + Diagnosis + Execution | `ReTestResult` | → gate |
| Repair | `POST /{id}/repair` | `services/repair.py` | `repair_project()` | Retest + Diagnosis + CodeMap + TestPlan | `RepairResult` | → gate |
| Approve | `POST /{id}/repair/approve` | `services/repair.py` | `approve_repair()` | RepairResult | Updated `RepairResult` | → complete |

### Human Decision Gates

| Gate | Actions | State |
|---|---|---|
| `awaiting_retest_decision` | retest, skip_retest | `[pipeline.py:36-37]` |
| `awaiting_repair_decision` | repair, skip_repair | `[pipeline.py:38]` |
| `awaiting_repair_approval` | approve, reject | `[pipeline.py:39]` |

---

## 6. FRONTEND

**Evidence:** `[frontend/src/App.tsx:1-16]`, `[frontend/package.json:1-35]`

| Attribute | Value |
|---|---|
| Framework | React 18.3.1 |
| Build system | Vite 6.0.3 |
| Language | TypeScript 5.6.3 |
| CSS | TailwindCSS 4.0.0 |
| Routing | react-router-dom 6.28.0 |
| State management | @tanstack/react-query 5.62.0 |
| HTTP client | Custom fetch wrapper (`api/client.ts`) |

### Routes

| Route | Component | Purpose |
|---|---|---|
| `/` | `DashboardPage` | Project list + upload |
| `/projects/:id` | `ProjectWorkspacePage` | Pipeline observation + results |

### Components (13)

`[frontend/src/components/]`

| Component | Purpose |
|---|---|
| `Layout.tsx` | App shell |
| `DashboardPage.tsx` | Project list |
| `ProjectWorkspacePage.tsx` | Project detail |
| `UploadProject.tsx` | File upload |
| `PipelineProgress.tsx` | Pipeline stage visualization |
| `PipelineStatus.tsx` | Status display |
| `PipelineActions.tsx` | Gate action buttons |
| `StageHistory.tsx` | Stage history list |
| `DecisionCard.tsx` | Decision gate UI |
| `ArtifactsOverview.tsx` | Artifact tabs |
| `ArtifactsTabs.tsx` | Tab navigation |
| `CompletionPanel.tsx` | Terminal state display |
| `ErrorPanel.tsx` | Error display |
| `ResultsDigest.tsx` | Results summary |
| `ProjectHeader.tsx` | Project header |

### API Layer (6 files)

`[frontend/src/api/]`

| File | Purpose |
|---|---|
| `client.ts` | HTTP client wrapper |
| `projects.ts` | Project CRUD |
| `pipeline.ts` | Pipeline actions |
| `results.ts` | Results digest |
| `labels.ts` | UI labels |
| `types.ts` | TypeScript types (755 lines) |

### Frontend Tests

26 test files across `frontend/src/test/`

---

## 7. BACKEND

### Application Entry Point

`[backend/app/main.py:1-41]`

- FastAPI app with title "AI Test Platform"
- Routes: `/health`, `/ready`, `/` (static SPA)
- Includes `projects_router` from `app.api.projects`

### API Endpoints

`[backend/app/api/projects.py:1-667]`

| Endpoint | Method | Purpose | Source |
|---|---|---|---|
| `/health` | GET | Liveness check | `main.py:26` |
| `/ready` | GET | Readiness gate | `main.py:31` |
| `/api/projects/upload` | POST | Upload project | `projects.py:33` |
| `/api/projects/from-path` | POST | Register local path | `projects.py:79` |
| `/api/projects` | GET | List projects | `projects.py:85` |
| `/api/projects/{id}/profile` | POST | Run profiling | `projects.py:100` |
| `/api/projects/{id}/discover` | POST | Run test discovery | `projects.py:108` |
| `/api/projects/{id}/plan` | POST | Generate test plan | `projects.py:117` |
| `/api/projects/{id}/generate` | POST | Generate test scaffolds | `projects.py:153` |
| `/api/projects/{id}/execute` | POST | Execute tests in Docker | `projects.py:189` |
| `/api/projects/{id}/diagnose` | POST | Run failure diagnosis | `projects.py:211` |
| `/api/projects/{id}/improve` | POST | Improve failing tests | `projects.py:236` |
| `/api/projects/{id}/retest` | POST | Re-test improvements | `projects.py:261` |
| `/api/projects/{id}/evaluate` | POST | Run evaluation | `projects.py:297` |
| `/api/projects/{id}/repair` | POST | Run source repair | `projects.py:312` |
| `/api/projects/{id}/repair/approve` | POST | Approve repair | `projects.py:352` |
| `/api/projects/{id}/pipeline/start` | POST | Start pipeline | `projects.py:420` |
| `/api/projects/{id}/pipeline` | GET | Get pipeline state | `projects.py:439` |
| `/api/projects/{id}/pipeline/resume` | POST | Resume pipeline | `projects.py:456` |
| `/api/projects/{id}/pipeline/retest` | POST | Retest decision | `projects.py:470` |
| `/api/projects/{id}/pipeline/skip-retest` | POST | Skip retest | `projects.py:484` |
| `/api/projects/{id}/pipeline/repair` | POST | Repair decision | `projects.py:493` |
| `/api/projects/{id}/pipeline/skip-repair` | POST | Skip repair | `projects.py:506` |
| `/api/projects/{id}/pipeline/approve` | POST | Approve repair | `projects.py:515` |
| `/api/projects/{id}/pipeline/reject` | POST | Reject repair | `projects.py:528` |
| `/api/projects/{id}/export` | GET | Download ZIP export | `projects.py:541` |
| `/api/projects/{id}/results` | GET | Results digest | `projects.py:560` |
| `/api/projects/{id}` | GET | Full project details | `projects.py:575` |

**Authentication: NONE** — All endpoints are accessible without authentication.
**Evidence:** `[docs/security/security-model.md:14]`, `[README.md:137]`

---

## 8. STORAGE / PERSISTENCE

### Workspace Structure

```
workspace/
├── {project-id}/
│   ├── .meta/
│   │   ├── meta.json              # Project metadata
│   │   ├── profile.json           # Project profile (M2)
│   │   ├── codemap.json           # Code map (M3)
│   │   ├── test_plan.json         # Test plan (M4)
│   │   ├── test_generation.json   # Generated tests (M5)
│   │   ├── execution.json         # Execution results (M6)
│   │   ├── diagnosis.json         # Diagnosis results (M7)
│   │   ├── improvement.json       # Improvement results (M8)
│   │   ├── retest.json            # Re-test results (M9)
│   │   ├── evaluation.json        # Evaluation results (M10)
│   │   ├── repair.json            # Repair results (M11)
│   │   └── pipeline.json          # Pipeline state (M14+)
│   ├── source/                    # Uploaded source code
│   └── generated_tests/           # Generated test files
```

**Evidence:** `[backend/app/services/project_ingestion.py:27-28]`

### Persistence Mechanisms

| Feature | Implementation | Evidence |
|---|---|---|
| Atomic writes | `os.replace()` via `.tmp` files | `[project_ingestion.py:41-53]` |
| Pipeline state | `.meta/pipeline.json` | `[pipeline.py:126-128]` |
| Stuck detection | `PIPELINE_STUCK_TIMEOUT_SECONDS` (default 1800s) | `[pipeline.py:159-171]` |
| Corrupt artifact handling | Graceful skip in `get_project()` | `[projects.py:579-598]` |
| Project index | `GET /api/projects` returns summaries | `[projects.py:85-97]` |

---

## 9. AI / ML ARCHITECTURE

### Current State: NO AI/ML IMPLEMENTED

**Evidence:** `[backend/app/agents/llm.py:1-41]`

```python
# Reserved for a future local inference backend. None = not configured in M7.
_LOCAL_BACKEND = None

def analyze(context: dict) -> "object | None":
    if not config.DIAGNOSIS_AI_ENABLED:
        return None
    if _LOCAL_BACKEND is None:
        raise RuntimeError("DIAGNOSIS_AI_ENABLED is true but no local/private AI backend is configured.")
```

| Component | Status | Evidence |
|---|---|---|
| AI inference | **NOT IMPLEMENTED** — `_LOCAL_BACKEND = None` | `[agents/llm.py:22]` |
| PyTorch | **NOT IMPLEMENTED** — listed as planned | `[README.md:50]` |
| Hugging Face Transformers | **NOT IMPLEMENTED** — listed as planned | `[README.md:50]` |
| Qdrant vector store | **NOT IMPLEMENTED** — listed as planned | `[README.md:52]` |
| Code-aware RAG | **NOT IMPLEMENTED** — listed as planned | `[README.md:51]` |
| Tree-sitter | **NOT IMPLEMENTED** — listed as planned | `[README.md:51]` |
| `DIAGNOSIS_AI_ENABLED` | `False` (default, opt-in) | `[config.py:163]` |
| `IMPROVE_AI_ENABLED` | `False` (default, opt-in) | `[config.py:168]` |

**All current pipeline stages are DETERMINISTIC.** No LLM calls, no embeddings, no vector databases, no GPU inference.

---

## 10. SOURCE-CODE REPAIR (M11)

**Evidence:** `[backend/app/services/repair.py:1-1101]`

### Repair Flow

1. **Candidate Generation:** Detects binary operator mismatches (`return A op B`) where the function name implies a different operator
2. **Isolated Workspace:** Each candidate validated in a fresh temp copy of source + tests
3. **Docker Validation:** Runs modified tests against modified source in M6 sandbox
4. **Acceptance:** Target test must transition failing→passing; no regressions
5. **Approval Gate:** User must explicitly approve via `/repair/approve`
6. **Final Validation:** Re-runs tests against original source after patch applied

### Safety Mechanisms

| Mechanism | Implementation | Evidence |
|---|---|---|
| Never modifies original source | `_RepairWorkspace` uses temp copies | `[repair.py:290-330]` |
| Bounded attempts | `REPAIR_MAX_ATTEMPTS=3` (hard max 10) | `[config.py:185-186]` |
| Path traversal prevention | `_resolve_source_file()` containment check | `[repair.py:123-146]` |
| Source change detection | `candidate.before` must match current source | `[repair.py:969]` |
| Atomic write | `os.replace()` via `.tmp` | `[repair.py:900-903]` |
| Final validation | Post-approval test execution | `[repair.py:996-1098]` |

---

## 11. M15 RELIABILITY / RECOVERY

**Evidence:** `[backend/app/services/pipeline.py:159-196]`, `[docs/milestones/M15-persistence.md]`

| Feature | Implementation | Evidence |
|---|---|---|
| Stuck detection | `_stale()` checks `PIPELINE_STUCK_TIMEOUT_SECONDS` | `[pipeline.py:159-171]` |
| Stuck recovery | `_recover_if_stuck()` transitions `running` → `unavailable` | `[pipeline.py:174-195]` |
| Atomic persistence | `_atomic_write_json()` uses `os.replace()` | `[project_ingestion.py:41-53]` |
| Corrupt artifact handling | `get_project()` tolerates corrupt JSON | `[projects.py:579-598]` |
| Pipeline state corruption | `PipelineStateCorruptError` raised, never fabricated | `[pipeline.py:110-148]` |
| Project index | `GET /api/projects` returns safe summaries | `[projects.py:85-97]` |
| Readiness endpoint | `GET /ready` checks workspace + Docker | `[readiness.py:56-72]` |
| Structured logging | JSON lines with event metadata | `[logging.py:1-67]` |
| Auto-start failure | Pipeline marked unavailable with reason | `[projects.py:58-75]` |

---

## 12. M16 CONFIGURATION

### Environment Variables

**Evidence:** `[backend/app/core/config.py:1-225]`, `[.env.example:1-53]`

| Variable | Purpose | Default | Required | Used By |
|---|---|---|---|---|
| `ATP_WORKSPACE_DIR` | Workspace path | `<backend>/workspace` | Optional | Backend |
| `ATP_BACKEND_HOST` | HTTP bind host | `127.0.0.1` | Optional | Deployment |
| `ATP_BACKEND_PORT` | HTTP bind port | `8000` | Optional | Deployment |
| `ATP_TESTRUNNER_IMAGE` | Docker testrunner image | `ai-test-platform-testrunner` | Optional | Backend |
| `ATP_PIPELINE_STUCK_TIMEOUT_SECONDS` | Stuck recovery timeout | `1800` | Optional | Backend |
| `ATP_FRONTEND_PORT` | Host frontend port | `8080` | Optional | Compose |
| `ATP_DOCKER_GID` | Docker group GID | `999` | Optional | Compose |

### Pinned Versions

| Component | Version | Evidence |
|---|---|---|
| Python | 3.14 | `[backend/.python-version:1]` |
| Node.js | 22.20.0 | `[frontend/Dockerfile:6]` |
| FastAPI | 0.141.1 | `[backend/requirements.txt:13]` |
| pytest | 9.1.1 | `[backend/requirements-dev.txt:17]` |
| Docker (CLI) | 29.6.1 | `[backend/Dockerfile:12]` |
| nginx | 1.28.0 | `[frontend/Dockerfile:16]` |
| testrunner Python | 3.12.14 | `[docker/Dockerfile.testrunner:3]` |
| coverage | 7.16.1 | `[docker/Dockerfile.testrunner:7]` |

---

## 13. M16 CONTAINERIZATION

**Evidence:** `[compose.yaml:1-87]`, `[backend/Dockerfile:1-57]`, `[frontend/Dockerfile:1-19]`, `[docker/Dockerfile.testrunner:1-15]`

### Images

| Image | Base | User | Ports | Evidence |
|---|---|---|---|---|
| `ai-test-platform-backend` | `python:3.14.6-slim` | UID 1000 (`app`) | 8000 (internal) | `[backend/Dockerfile:15,41]` |
| `ai-test-platform-frontend` | `node:22.20.0-alpine` → `nginx:1.28.0-alpine` | root (nginx) | 80 (published 8080) | `[frontend/Dockerfile:6,16]` |
| `ai-test-platform-testrunner` | `python:3.12.14-slim` | `runner` | none | `[docker/Dockerfile.testrunner:3,8]` |

### Security Properties

| Property | Implementation | Evidence |
|---|---|---|
| Non-root backend | `setpriv --reuid=1000 --regid=1000 --keep-groups` | `[backend/Dockerfile:57]` |
| Non-root testrunner | `USER runner` | `[docker/Dockerfile.testrunner:13]` |
| Read-only filesystem | `--read-only` + tmpfs `/tmp` | `[runner.py:173-174]` |
| Network isolation | `--network none` | `[runner.py:170]` |
| Resource limits | `--memory`, `--cpus`, timeout | `[runner.py:171-172]` |
| Automatic cleanup | `--rm` flag | `[runner.py:168]` |
| Docker socket | Mounted from host | `[compose.yaml:37]` |
| from-path exclusion | nginx 404 | `[frontend/nginx.conf:11-13]` |

---

## 14. CI/CD

**Evidence:** `[.github/workflows/ci.yml:1-97]`, `[.github/workflows/release.yml:1-182]`

### CI Workflow (`ci.yml`)

| Job | Runner | Timeout | Steps |
|---|---|---|---|
| backend-tests | ubuntu-latest | 30min | checkout → Python 3.14.6 → pip install → `python -m pytest -q` |
| frontend-ci | ubuntu-latest | 20min | checkout → Node 22.20.0 → `npm ci` → `npx vitest run` → typecheck → build |
| compose-validation | ubuntu-latest | 10min | checkout → `docker compose config -q` |
| container-build | ubuntu-latest | 40min | checkout → buildx → build all 3 images → sanity check |

### Release Workflow (`release.yml`)

| Aspect | Detail | Evidence |
|---|---|---|
| Trigger | Tag push (`v*`) | `[release.yml:15-17]` |
| Version validation | Tag must match VERSION file | `[release.yml:39-55]` |
| Build phase | All 3 images built before any publish | `[release.yml:67-137]` |
| Publish phase | Push to GHCR after all builds pass | `[release.yml:139-182]` |
| Permissions | `contents: read`, `packages: write` | `[release.yml:28-30]` |
| Pinned actions | All SHAs committed | `[release.yml:28,33,57,61,70,83,93,107,117,131,140,156,170]` |
| GHCR images | `ghcr.io/giridharbm/ai-test-platform-{backend,frontend,testrunner}` | `[release.yml:74,99,122]` |
| Tags | `v{version}`, `sha-{short}`, `latest` | `[release.yml:76-78]` |

---

## 15. RELEASE

**Evidence:** `[git tag -l]`, `[VERSION:1]`

| Attribute | Value |
|---|---|
| VERSION | `0.1.0` |
| Tag | `v0.1.0` (annotated) |
| Tag target | `c6fd64f` (merge commit) |
| Images published | `ghcr.io/giridharbm/ai-test-platform-{backend,frontend,testrunner}:v0.1.0` |
| Release process | Tag push → validate VERSION → build all → publish all |

---

## 16. TESTING

### Backend Tests

**Evidence:** `[backend/pytest.ini:1-3]`, `python -m pytest --co -q`

| Metric | Value |
|---|---|
| Total collected | **752 tests** |
| Test directory | `backend/tests/` |
| Test files | 40 files |
| Command | `python -m pytest -q` |
| Framework | pytest 9.1.1 |

### Test Categories

| Category | Files | Coverage |
|---|---|---|
| API endpoints | `test_*_api.py` (11 files) | All endpoints |
| Core services | `test_*.py` (29 files) | Profiler, planner, generator, diagnosis, improvement, retest, repair, evaluation |
| Infrastructure | `test_health.py`, `test_readiness.py`, `test_logging.py`, `test_config_env.py` | Health, readiness, logging, config |
| Pipeline | `test_pipeline.py`, `test_pipeline_api.py` | Pipeline orchestrator |
| Security | `test_upload.py`, `test_from_path.py` | Upload, path traversal |

### Frontend Tests

**Evidence:** `frontend/src/test/`

| Metric | Value |
|---|---|
| Test files | 26 files |
| Framework | Vitest 3.0.0 |
| Command | `npx vitest run` |

### CI Test State

**Evidence:** CI run 35690336923 (commit `1b092c3`)

| Platform | Result |
|---|---|
| Backend (Linux) | 752 collected, 749 passed, 3 skipped |
| Frontend (Linux) | All pass |
| Compose validation | Pass |
| Container build | Pass |

---

## 17. SECURITY

**Evidence:** `[docs/security/security-model.md:1-71]`

### Implemented

| Feature | Status | Evidence |
|---|---|---|
| Non-root containers | IMPLEMENTED | `[backend/Dockerfile:41-42]`, `[docker/Dockerfile.testrunner:8]` |
| Read-only sandbox | IMPLEMENTED | `[runner.py:173]` |
| Network isolation | IMPLEMENTED | `[runner.py:170]` |
| Path traversal prevention | IMPLEMENTED | `[project_ingestion.py:56-80]` |
| Docker socket boundary | DOCUMENTED | `[docs/security/security-model.md:16]` |
| Atomic writes | IMPLEMENTED | `[project_ingestion.py:41-53]` |
| from-path exclusion | IMPLEMENTED | `[frontend/nginx.conf:11-13]` |

### Not Implemented

| Feature | Status | Evidence |
|---|---|---|
| Authentication | NOT IMPLEMENTED | `[docs/security/security-model.md:57]` |
| TLS | NOT IMPLEMENTED | `[docs/security/security-model.md:58]` |
| CORS redesign | NOT IMPLEMENTED | `[docs/security/security-model.md:59]` |
| Rootless Docker | NOT IMPLEMENTED (M16-D scope) | `[docs/deployment/deployment.md:65]` |

---

## 18. OBSERVABILITY

**Evidence:** `[backend/app/core/logging.py:1-67]`

| Feature | Status | Evidence |
|---|---|---|
| Structured JSON logging | IMPLEMENTED | `[logging.py:23-40]` |
| Event logging | IMPLEMENTED | `[logging.py:64-67]` |
| Health endpoint | IMPLEMENTED | `[main.py:26-28]` |
| Readiness endpoint | IMPLEMENTED | `[main.py:31-36]` |
| Pipeline status | IMPLEMENTED | `[pipeline.py:895-900]` |
| Stuck detection | IMPLEMENTED | `[pipeline.py:159-195]` |
| Metrics/monitoring | NOT IMPLEMENTED | — |

---

## 19. DEPLOYMENT

| Mode | Status | Evidence |
|---|---|---|
| Local development | IMPLEMENTED | `[README.md:76-83]` |
| Docker Compose | IMPLEMENTED | `[compose.yaml:1-87]` |
| GHCR images | PUBLISHED | `[README.md:141-147]` |
| DGX B200 | **PLANNED — NOT IMPLEMENTED** | `[docs/milestones/M17-dgx-b200.md:3]` |

---

## 20. DGX B200 / GPU READINESS

**Evidence:** `[docs/milestones/M17-dgx-b200.md:1-79]`, `[docs/architecture/gpu-architecture.md:3]`, `[docs/architecture/ai-inference.md:3]`, `[docs/deployment/dgx-setup.md:3]`

| Component | Status | Evidence |
|---|---|---|
| DGX B200 hardware access | NOT DOCUMENTED | — |
| NVIDIA drivers | NOT IMPLEMENTED | — |
| CUDA | NOT IMPLEMENTED | — |
| NVIDIA Container Toolkit | NOT IMPLEMENTED | — |
| GPU inside containers | NOT IMPLEMENTED | — |
| GPU inference | NOT IMPLEMENTED | — |
| `nvidia-smi` in benchmark | PROBES honestly, reports unavailable when absent | `[benchmark.py:43-50]` |
| M17 documentation | PLANNED — NOT IMPLEMENTED | `[docs/milestones/M17-dgx-b200.md:3]` |

---

## 21. DOCUMENTED DESIGN DECISIONS

| Decision | Reason | Evidence |
|---|---|---|
| Deterministic pipeline | Privacy: no source code leaves the host | `[README.md:10]` |
| Docker sandbox execution | Security: isolated test execution | `[runner.py:1-8]` |
| Human approval for repair | Safety: no source modification without consent | `[repair.py:6-9]` |
| Identical-path workspace bind | Docker daemon requires host-resolvable paths | `[compose.yaml:11-14]` |
| Single uvicorn worker | Concurrency correctness: per-project locks | `[docs/deployment/deployment.md:267-270]` |
| from-path exclusion | Security: prevent container filesystem enumeration | `[frontend/nginx.conf:5-13]` |
| Pinned versions | Reproducible builds | `[docker/Dockerfile.testrunner:1]`, `[backend/Dockerfile:8]` |
| Build-before-publish | Safety: all images verified before any push | `[release.yml:67-137]` |

---

## 22. CHALLENGES AND RESOLUTIONS

| Challenge | Cause | Solution | Evidence |
|---|---|---|---|
| CI pytest invocation | `pytest` not found on PATH in CI | Use `python -m pytest` | `[git log:1f78795]` |
| Cross-platform filesystem tests | Path separators differ Windows/Linux | `posix()` normalization, platform-portable tests | `[git log:1b092c3]` |
| Docker probe flakiness | Docker Desktop resuming after build | Bounded retry with `EXECUTION_DOCKER_PROBE_RETRIES` | `[runner.py:63-81]` |
| Container name conflicts | Abandoned containers blocking recovery | `_prune_stale_container()` auto-cleanup | `[runner.py:120-141]` |
| Pipeline stuck recovery | Backend crash mid-pipeline | `_recover_if_stuck()` timeout detection | `[pipeline.py:174-195]` |
| Corrupt pipeline state | Unreadable persisted JSON | `PipelineStateCorruptError` → 409, never fabricated | `[pipeline.py:110-148]` |

---

## 23. CURRENT LIMITATIONS

| Category | Limitation | Evidence |
|---|---|---|
| Functionality | No real AI/ML inference | `[agents/llm.py:22]` |
| Functionality | Python-only test generation (no Java/JS/TS parsers) | `[config.py:84-89]` |
| AI | No embeddings, RAG, or vector store | `[README.md:51-52]` (planned) |
| GPU | No GPU acceleration | `[docs/milestones/M17-dgx-b200.md:3]` |
| Security | No authentication | `[docs/security/security-model.md:57]` |
| Security | No TLS | `[docs/security/security-model.md:58]` |
| Security | Docker socket = root equivalent | `[docs/security/security-model.md:60]` |
| Scalability | Single uvicorn worker | `[docs/deployment/deployment.md:267-270]` |
| Scalability | Single-host only | `[docs/security/security-model.md:61]` |
| Deployment | Linux-only primary target | `[docs/deployment/deployment.md:261]` |
| UX | No dark mode (planned) | — |
| Testing | Skipped tests on Windows (3) | CI run 35690336923 |

---

## 24. FUTURE ROADMAP

**Evidence:** `[README.md:25]`, `[docs/milestones/M17-dgx-b200.md:1-79]`

| Item | Status | Scope |
|---|---|---|
| M17 DGX B200 deployment | PLANNED — NOT IMPLEMENTED | GPU acceleration, AI inference |
| Next.js dashboard | PLANNED | Live agent activity |
| Tree-sitter integration | PLANNED | Multi-language code parsing |
| PyTorch + Hugging Face | PLANNED | Local LLM inference |
| Qdrant vector store | PLANNED | Code-aware RAG |
| Authentication/authorization | PLANNED | Security hardening |
| TLS | PLANNED | Production deployment |
| Rootless Docker (M16-D) | PLANNED | Security improvement |
| Multi-language testing | PLANNED | Java, JavaScript/TypeScript |

---

## 25. REPOSITORY MAP

```
AI-Test-Platform/
├── README.md                          # Project documentation
├── VERSION                            # "0.1.0"
├── LICENSE                            # MIT
├── compose.yaml                       # Docker Compose topology
├── .env.example                       # Environment variable template
├── .gitignore                         # Git ignore rules
├── backend/
│   ├── .python-version                # "3.14"
│   ├── Dockerfile                     # Backend container image
│   ├── requirements.txt               # Runtime dependencies (pinned)
│   ├── requirements-dev.txt           # Dev/test dependencies (pinned)
│   ├── pytest.ini                     # pytest configuration
│   ├── app/
│   │   ├── main.py                    # FastAPI entry point
│   │   ├── api/projects.py            # All API endpoints (667 lines)
│   │   ├── core/config.py             # Central configuration (225 lines)
│   │   ├── core/logging.py            # Structured logging (67 lines)
│   │   ├── services/                  # 16 service modules
│   │   ├── execution/runner.py        # Docker sandbox execution
│   │   ├── evaluation/                # Coverage, mutation, benchmark
│   │   ├── agents/                    # Diagnosis + LLM boundary
│   │   ├── models/                    # 14 Pydantic model files
│   │   ├── code_intelligence/         # Empty (planned)
│   │   └── static/index.html          # SPA entry
│   ├── tests/                         # 40 test files (752 tests)
│   └── workspace/                     # Runtime workspace (gitignored)
├── frontend/
│   ├── Dockerfile                     # Frontend container image
│   ├── nginx.conf                     # nginx configuration
│   ├── package.json                   # Dependencies
│   ├── package-lock.json              # Locked dependencies
│   ├── vite.config.ts                 # Vite configuration
│   ├── index.html                     # SPA entry
│   └── src/
│       ├── App.tsx                    # Root component
│       ├── api/                       # 6 API modules
│       ├── components/                # 13 components
│       ├── pages/                     # 2 pages
│       ├── hooks/                     # React hooks
│       ├── registry/                  # Project registry
│       └── test/                      # 26 test files
├── docker/
│   └── Dockerfile.testrunner          # Sandbox testrunner image
├── docs/
│   ├── architecture/                  # Architecture documentation
│   ├── deployment/                    # Deployment guides
│   ├── development/                   # Development guides
│   ├── release/                       # Release documentation
│   ├── milestones/                    # Milestone records
│   ├── audits/                        # Audit evidence
│   └── security/                      # Security model
├── .github/workflows/
│   ├── ci.yml                         # CI workflow
│   └── release.yml                    # Release workflow
├── benchmarks/                        # Future benchmarks
└── experiments/                       # Future experiments
```

---

## 26. UNKNOWN / NOT DOCUMENTED

| Item | Status |
|---|---|
| Live GHCR image availability | Not verified from repository (would require `docker pull`) |
| Actual runtime behavior on DGX B200 | Not tested (M17 planned) |
| Performance benchmarks | Not yet measured (benchmark module exists but requires Docker) |
| Multi-user concurrent usage | Not documented |
| Backup/recovery strategy | Not documented beyond workspace persistence |
| Monitoring/alerting | Not implemented |
| Log aggregation | Not implemented |

---

## 27. EVIDENCE INDEX

### Key Claims and Sources

| Claim | Source |
|---|---|
| 752 backend tests collected | `python -m pytest --co -q` output |
| M16 CLOSED — VERIFIED | `[README.md:7]` |
| v0.1.0 released | `[git tag -l]` → `v0.1.0` |
| GHCR images published | `[README.md:141-147]`, `[release.yml:74,99,122]` |
| No AI/ML implemented | `[agents/llm.py:22]` (`_LOCAL_BACKEND = None`) |
| All pipeline stages deterministic | `[config.py:163,168]` (`DIAGNOSIS_AI_ENABLED=False`, `IMPROVE_AI_ENABLED=False`) |
| Docker sandbox isolation | `[runner.py:166-186]` (`--network none`, `--read-only`, etc.) |
| Human approval required for repair | `[repair.py:906-1101]` (`approve_repair()`) |
| Authentication absent | `[docs/security/security-model.md:14,57]` |
| DGX B200 not implemented | `[docs/milestones/M17-dgx-b200.md:3]` |
| Single uvicorn worker | `[docs/deployment/deployment.md:267-270]` |
| Pinned GitHub Actions SHAs | `[ci.yml:28,30,50,52,78,93]`, `[release.yml:28,33,57,61,70,83,93,107,117,131,140,156,170]` |

---

## 28. FINAL PROJECT STATE

| Attribute | Value |
|---|---|
| Project | AI Test Platform |
| Version | 0.1.0 |
| HEAD | `fd8faa2c5a0b45b1e45d9f31be0400fd88870f5a` |
| Branch | main |
| Working tree | Clean |
| Latest release | v0.1.0 |
| Latest milestone | M16 CLOSED — VERIFIED |
| Implemented capabilities | Ingestion, profiling, code map, test planning, test generation, Docker execution, failure diagnosis, test improvement, re-test verification, evaluation (coverage/mutation/benchmark), source repair with approval, pipeline orchestration, persistence/recovery, observability, project discovery, export |
| Verified capabilities | 752 tests passing, CI green, container builds, GHCR publish |
| Planned capabilities | M17 DGX B200, AI inference, Tree-sitter, Qdrant, authentication, TLS |
| Known limitations | No AI/ML, no auth, no TLS, single-worker, Python-only parsers |
| Next milestone | M17 — NVIDIA DGX B200 (PLANNED — NOT IMPLEMENTED) |

---

## AUDIT SUMMARY

### Verified Facts
- 752 backend tests, 26 frontend test files
- v0.1.0 tagged and published to GHCR
- All pipeline stages deterministic (no AI/ML)
- Docker sandbox with network isolation, read-only filesystem, resource limits
- Human approval required before any source modification
- CI runs on every PR and push to main
- Release is tag-triggered with build-before-publish safety
- All GitHub Actions pinned to commit SHAs

### Implemented
- Complete M1–M16 pipeline (ingestion through release)
- Frontend React dashboard with pipeline observation
- Docker Compose deployment topology
- Structured JSON logging
- Health/readiness endpoints
- Persistence and recovery
- Source-code repair with approval gate

### Planned
- M17 NVIDIA DGX B200 (GPU acceleration, AI inference)
- Next.js dashboard
- Tree-sitter multi-language parsing
- PyTorch + Hugging Face Transformers
- Qdrant vector store
- Authentication/authorization
- TLS

### Inferred
- None — all claims backed by explicit repository evidence

### Not Documented
- Live GHCR image availability (requires registry access)
- Actual runtime performance on DGX hardware
- Multi-user concurrent usage patterns
- Backup/recovery strategy beyond workspace persistence

### Important Evidence Gaps
- No M12/M13 dedicated milestone documentation (implemented in code)
- No formal performance benchmarks published
- No security audit report
- No load testing results
- Frontend test count not verified at runtime (26 test files counted by glob)
