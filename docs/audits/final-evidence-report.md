# AI Test Platform v0.1.0 — Final Evidence Extraction Report

> **Historical snapshot.** Current platform status and verification counts: [Project Status](../PROJECT_STATUS.md) and [Final Readiness Status](../research/final-readiness-status.md).

**Prepared for:** Technical Writer Handoff
**Repository:** `D:\Projects\AI Test Platform`
**Remote:** `https://github.com/GiridharBM/AI-Test-Platform`
**HEAD:** `fd8faa2c5a0b45b1e45d9f31be0400fd88870f5a`
**Version:** `0.1.0`
**Date:** 2026-09-21

---

## SECTION 1 — API INVENTORY

**Status:** IMPLEMENTED
**Evidence:** `backend/app/api/projects.py` (667 lines), `backend/app/main.py` (41 lines)

The API layer is a single FastAPI `APIRouter` mounted at `/api/projects` (line 30 of `projects.py`) plus two top-level health endpoints on the FastAPI app directly (`main.py:26-36`). There is **no authentication, no authorization, no CORS middleware, and no TLS termination** at the application level.

### A. Health/Readiness (2 endpoints)

| # | Method | Route | Source | Function | Purpose | Request Body | Response Model | Status Codes | State Mutation | Auth |
|---|--------|-------|--------|----------|---------|--------------|----------------|-------------|----------------|------|
| 1 | `GET` | `/health` | `main.py:26-28` | `health()` | Liveness probe; returns `{"status":"ok","service":"ai-test-platform"}` | None | `dict` | 200 | None | None |
| 2 | `GET` | `/ready` | `main.py:31-36` | `ready()` | Readiness probe; checks workspace writable + Docker reachable. Returns 503 when not ready. | None | `ReadinessReport` | 200, 503 | None | None |

### B. Project Lifecycle (3 endpoints)

| # | Method | Route | Source | Function | Purpose | Path Params | Query Params | Request Body/Model | Response Model | Status Codes | State Mutation | Pipeline Interaction | Auth |
|---|--------|-------|--------|----------|---------|-------------|--------------|-------------------|----------------|-------------|----------------|---------------------|------|
| 3 | `POST` | `/api/projects/upload` | `projects.py:33-76` | `upload_project()` | Upload project folder (multipart). Auto-starts pipeline. | None | None | `files: list[UploadFile]`, `paths: Optional[list[str]]` (Form) | `ProjectMeta` | 200, 400, 413 | Creates project dir + `.meta/meta.json` | Auto-starts pipeline | None |
| 4 | `POST` | `/api/projects/from-path` | `projects.py:79-82` | `add_local_project()` | Register local directory for READ-ONLY profiling. **Blocked by nginx in containerized mode.** | None | None | `LocalPathRequest` (`path: str`) | `ProjectMeta` | 200, 400 | Creates `.meta/meta.json` | None | None |
| 5 | `GET` | `/api/projects` | `projects.py:85-97` | `list_projects()` | List all registered projects (summary only; no paths). | None | None | None | `list[ProjectSummary]` | 200 | None | None | None |

### C. Profiling/Discovery/Planning (3 endpoints)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Pipeline Interaction | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|---------------------|------|
| 6 | `POST` | `/api/projects/{project_id}/profile` | `projects.py:100-105` | `profile_existing_project()` | Deterministic project profiling. | `project_id` | `ProjectProfile` | 200, 404 | Saves `.meta/profile.json` | None |
| 7 | `POST` | `/api/projects/{project_id}/discover` | `projects.py:108-114` | `discover_project()` | AST-based code discovery, returns CodeMap. | `project_id` | `CodeMap` | 200, 404 | Saves `.meta/codemap.json` | None |
| 8 | `POST` | `/api/projects/{project_id}/plan` | `projects.py:117-150` | `plan_project()` | Risk-scored test plan generation. Requires profile + codemap. | `project_id` | `TestPlan` | 200, 404 | Saves `.meta/test_plan.json` | None |

### D. Test Generation/Execution (2 endpoints)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Pipeline Interaction | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|---------------------|------|
| 9 | `POST` | `/api/projects/{project_id}/generate` | `projects.py:153-186` | `generate_project()` | Generate test scaffolds from plan. Requires plan + codemap + profile. | `project_id` | `TestGenerationResult` | 200, 404 | Saves `.meta/test_generation.json` + writes `generated_tests/` | None |
| 10 | `POST` | `/api/projects/{project_id}/execute` | `projects.py:189-208` | `execute_project()` | Docker sandbox test execution. | `project_id` | `TestExecutionResult` | 200, 404 | Saves `.meta/execution.json` | None |

### E. Diagnosis/Improvement (2 endpoints)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Pipeline Interaction | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|---------------------|------|
| 11 | `POST` | `/api/projects/{project_id}/diagnose` | `projects.py:211-233` | `diagnose_project()` | Deterministic failure diagnosis. | `project_id` | `DiagnosisResult` | 200, 404, 422 | Saves `.meta/diagnosis.json` | None |
| 12 | `POST` | `/api/projects/{project_id}/improve` | `projects.py:236-258` | `improve_project()` | Improve failing test scaffolds from diagnosis. | `project_id` | `ImprovementResult` | 200, 404, 422 | Saves `.meta/improvement.json` | None |

### F. Retest (1 endpoint)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Pipeline Interaction | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|---------------------|------|
| 13 | `POST` | `/api/projects/{project_id}/retest` | `projects.py:261-294` | `retest_project()` | Re-test improved tests. Orchestrator-aware: routes through pipeline when pipeline state exists. | `project_id` | `ReTestResult` or `PipelineState` | 200, 404, 409, 422 | Saves `.meta/retest.json` or advances pipeline | None |

### G. Evaluation (1 endpoint)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Pipeline Interaction | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|---------------------|------|
| 14 | `POST` | `/api/projects/{project_id}/evaluate` | `projects.py:297-309` | `evaluate_project()` | Coverage + mutation + benchmark evaluation. Runs in Docker sandbox. | `project_id` | `EvaluationResult` | 200, 404 | Saves `.meta/evaluation.json` | None |

### H. Repair (3 endpoints)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Pipeline Interaction | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|---------------------|------|
| 15 | `POST` | `/api/projects/{project_id}/repair` | `projects.py:312-349` | `repair_project()` | Bounded source repair candidate generation + validation. Orchestrator-aware. | `project_id` | `RepairResult` or `PipelineState` | 200, 404, 409, 422 | Saves `.meta/repair.json` or advances pipeline | None |
| 16 | `POST` | `/api/projects/{project_id}/repair/approve` | `projects.py:352-386` | `repair_approve()` | Explicit human approval to apply validated repair. Orchestrator-aware. | `project_id` | `RepairResult` or `PipelineState` | 200, 404, 409, 422 | Modifies source files, saves `.meta/repair.json` | None |

### I. Pipeline Control/Recovery (8 endpoints)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|------|
| 17 | `POST` | `/api/projects/{project_id}/pipeline/start` | `projects.py:420-436` | `pipeline_start()` | Create or return existing pipeline. Idempotent. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 18 | `GET` | `/api/projects/{project_id}/pipeline` | `projects.py:439-453` | `pipeline_get()` | Return persisted pipeline state. 409 for corrupt state. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 19 | `POST` | `/api/projects/{project_id}/pipeline/resume` | `projects.py:456-467` | `pipeline_resume()` | Retry failed/unavailable stage then continue chain. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 20 | `POST` | `/api/projects/{project_id}/pipeline/retest` | `projects.py:470-481` | `pipeline_retest()` | User decision: run re-test at `awaiting_retest_decision` gate. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 21 | `POST` | `/api/projects/{project_id}/pipeline/skip-retest` | `projects.py:484-490` | `pipeline_skip_retest()` | User decision: skip re-test, proceed to repair gate. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 22 | `POST` | `/api/projects/{project_id}/pipeline/repair` | `projects.py:493-503` | `pipeline_repair()` | User decision: run bounded repair at `awaiting_repair_decision`. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 23 | `POST` | `/api/projects/{project_id}/pipeline/skip-repair` | `projects.py:506-512` | `pipeline_skip_repair()` | User decision: skip repair, pipeline completes. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 24 | `POST` | `/api/projects/{project_id}/pipeline/approve` | `projects.py:515-525` | `pipeline_approve()` | User approval: apply validated repair candidate. | `project_id` | `PipelineState` | 200, 404, 409 | None |
| 25 | `POST` | `/api/projects/{project_id}/pipeline/reject` | `projects.py:528-538` | `pipeline_reject()` | User rejection: source unchanged, pipeline stops. | `project_id` | `PipelineState` | 200, 404, 409 | None |

### J. Results/Export (3 endpoints)

| # | Method | Route | Source | Function | Purpose | Path Params | Response Model | Status Codes | Auth |
|---|--------|-------|--------|----------|---------|-------------|----------------|-------------|------|
| 26 | `GET` | `/api/projects/{project_id}/results` | `projects.py:560-572` | `get_project_results()` | Read-only results digest derived from `.meta/` artifacts. | `project_id` | `ResultsDigest` | 200, 404 | None |
| 27 | `GET` | `/api/projects/{project_id}/export` | `projects.py:541-557` | `export_project()` | Download completed project as ZIP. Upload-origin only, pipeline must be `completed`. | `project_id` | ZIP `FileResponse` | 200, 400, 404, 409 | None |
| 28 | `GET` | `/api/projects/{project_id}` | `projects.py:575-667` | `get_project()` | Full project details with all artifacts. Corrupt artifacts reported. | `project_id` | `ProjectDetails` | 200, 404 | None |

**Total: 28 endpoints** (2 health + 26 project-prefixed)

---

## SECTION 2 — PERSISTENCE AND DATA MODEL

**Status:** IMPLEMENTED (filesystem-based)
**Evidence:** `backend/app/services/project_ingestion.py` (523 lines), `backend/app/models/*.py`

### Storage Backend

| Property | Value | Evidence |
|----------|-------|----------|
| SQL database | **NOT IMPLEMENTED** | No SQL imports, no ORM, no migration files |
| NoSQL database | **NOT IMPLEMENTED** | No database drivers |
| Vector database | **NOT DOCUMENTED** | No vector DB references |
| Object storage | **NOT IMPLEMENTED** | No S3/GCS/Azure references |
| Filesystem persistence | **IMPLEMENTED** | All state in `.meta/*.json` under workspace |

### Directory Layout

```
{ATP_WORKSPACE_DIR}/                         # Default: backend/workspace (dev) or /var/lib/ai-test-platform/workspace (Docker)
  {project_id}/                              # UUID hex, created per upload/registration
    source/                                  # Uploaded files (upload-origin) or symlink target
    generated_tests/                         # Scaffold .py files + pytest.ini + merged user_*.py files
      pytest.ini                             # Extends collection to user_*.py
      test_*.py                              # Generated scaffold files
      user_*.py                              # Merged user test files
    .meta/
      meta.json                              # ProjectMeta (identity, origin, paths)
      profile.json                           # ProjectProfile (languages, metrics, complexity)
      codemap.json                           # CodeMap (modules, functions, classes, test mappings)
      test_plan.json                         # TestPlan (specs, risk scores, edge cases)
      test_generation.json                   # TestGenerationResult (files, summary)
      execution.json                         # TestExecutionResult (pass/fail/timeout/unavailable)
      diagnosis.json                         # DiagnosisResult (findings, categories, severities)
      improvement.json                       # ImprovementResult (changes applied to scaffolds)
      retest.json                            # ReTestResult (fixed/still_failing/regression/passed)
      pipeline.json                          # PipelineState (state machine, history, gates)
      evaluation.json                        # EvaluationResult (coverage, mutation, benchmark)
      repair.json                            # RepairResult (candidates, approval, final validation)
```

### `.meta/` Artifact Inventory

| Filename | Purpose | Producer | Consumer | Lifecycle Stage | Optional/Required | Atomic Write | Corruption Handling |
|----------|---------|----------|----------|-----------------|-------------------|-------------|-------------------|
| `meta.json` | Project identity and registration | `save_upload()`, `register_local_project()` | All services, API list/detail | Upload/registration | Required | `os.replace()` (atomic) | 409 with "corrupt" detail |
| `profile.json` | Language analysis, complexity, metrics | `profiler.profile_project()` | Pipeline (plan), API detail | Profile stage | Optional | `os.replace()` | Skipped in `get_project()`, logged warning |
| `codemap.json` | AST-extracted modules, functions, classes, test mappings | `discovery.discover_project()` | Pipeline (plan, generate), API detail | Discover stage | Optional | `os.replace()` | Skipped in `get_project()`, logged warning |
| `test_plan.json` | Risk-scored test specifications | `generate_test_plan()` | Pipeline (generate), API detail | Plan stage | Optional | `os.replace()` | Skipped in `get_project()` |
| `test_generation.json` | Generated test file metadata | `generate_test_scaffolds()` | Pipeline (execute), API detail | Generate stage | Optional | `os.replace()` | Skipped in `get_project()` |
| `execution.json` | Test execution results (pass/fail/timeout) | `execute_tests()` | Pipeline (diagnose), retest, API detail | Execute stage | Optional | `os.replace()` | Skipped in `get_project()` |
| `diagnosis.json` | Failure classification and source linkage | `diagnose_project()` | Pipeline (improve loop), API detail | Diagnose stage | Optional | `os.replace()` | Skipped in `get_project()` |
| `improvement.json` | Scaffold modifications applied | `improve_project()` | Pipeline (retest), API detail | Improve stage | Optional | `os.replace()` | Skipped in `get_project()` |
| `retest.json` | Re-test comparison results | `retest_project()` | Pipeline (repair gate), API detail | Retest stage | Optional | `os.replace()` | Skipped in `get_project()` |
| `pipeline.json` | Full state machine state + history | `pipeline.py` orchestrator | Pipeline (all transitions), API pipeline endpoints | All stages | Optional (created on pipeline start) | `os.replace()` | 409 with "corrupt" detail; pipeline cannot advance |
| `evaluation.json` | Coverage, mutation, benchmark results | `evaluate_project()` orchestrator | API detail, results digest | Evaluate stage | Optional | `os.replace()` | Skipped in `get_project()` |
| `repair.json` | Repair candidates, approval, final validation | `repair_project()`, `approve_repair()` | Pipeline (approval gate), API detail | Repair/approve stage | Optional | `os.replace()` | Skipped; corrupt triggers PIPELINE_UNAVAILABLE |

### Key Persistence Behaviors

- **Atomic writes:** All `.meta/` writes use `_atomic_write_json()` which writes to a temp file then calls `os.replace()` (`project_ingestion.py:156-159`)
- **Corruption recovery:** Corrupt `.meta/` files are reported as `corrupt_artifacts` in `ProjectDetails` and logged; pipeline state corruption raises `PipelineStateCorruptError` (409) and blocks advancement
- **No backup/restore mechanism** — NOT DOCUMENTED
- **No database migrations** — NOT APPLICABLE (filesystem only)

---

## SECTION 3 — PIPELINE STATE MACHINE

**Status:** IMPLEMENTED
**Evidence:** `backend/app/models/pipeline.py` (78 lines), `backend/app/services/pipeline.py` (1020 lines)

### A. Pipeline States (Overall)

| Constant | Value | Meaning |
|----------|-------|---------|
| `PIPELINE_RUNNING` | `"running"` | Pipeline actively executing stages |
| `PIPELINE_WAITING_USER` | `"waiting_for_user"` | Paused at retest/repair human decision gate |
| `PIPELINE_WAITING_APPROVAL` | `"waiting_for_approval"` | Paused at repair approval human gate |
| `PIPELINE_COMPLETED` | `"completed"` | Terminal: pipeline finished successfully |
| `PIPELINE_FAILED` | `"failed"` | Terminal: a stage failed |
| `PIPELINE_BLOCKED` | `"blocked"` | Terminal: a stage blocked (no action possible) |
| `PIPELINE_UNAVAILABLE` | `"unavailable"` | Terminal: resource unavailable (Docker, corrupt state) |
| `PIPELINE_REJECTED` | `"rejected"` | Terminal: user rejected repair approval |

### B. Per-Stage Status (History Records)

| Constant | Value | Meaning |
|----------|-------|---------|
| `STAGE_SUCCESS` | `"success"` | Stage completed successfully |
| `STAGE_FAILED` | `"failed"` | Stage failed |
| `STAGE_BLOCKED` | `"blocked"` | Stage blocked (no evidence-supported action) |
| `STAGE_UNAVAILABLE` | `"unavailable"` | Resource unavailable |
| `STAGE_SKIPPED` | `"skipped"` | User chose to skip |
| `STAGE_APPROVED` | `"approved"` | User approved repair |
| `STAGE_REJECTED` | `"rejected"` | User rejected repair |
| `STAGE_EXHAUSTED` | `"exhausted"` | Improvement loop exhausted (no change) |
| `STAGE_IN_PROGRESS` | `"in_progress"` | Stage actively executing |

### C. Stage Sequence

The pipeline follows this strict sequential order with three human gates:

```
upload → profile → discover → plan → generate → execute → diagnose
                                                              ↓
                                                    [failures diagnosed?]
                                                     ↓ YES          ↓ NO (no_failures)
                                                  improve          [improvement ran?]
                                                     ↓               ↓ YES → GATE_RETEST
                                               [improved?]
                                          ↓ YES        ↓ NO/exhausted
                                        execute     GATE_RETEST
                                           ↓
                                        diagnose
                                           ↓
                                      [loop back to improve if rounds remain]
                                           ↓ (rounds exhausted or no_failures after improve)
                                      GATE_RETEST
                                           ↓
                                    retest (or skip_retest)
                                           ↓
                                   [fixed/passed?]    [still_failing/regression/no_op?]
                                      ↓                    ↓
                                  COMPLETE           GATE_REPAIR
                                                        ↓
                                                  repair (or skip_repair)
                                                        ↓
                                                  [validated candidate?]
                                                     ↓ YES        ↓ NO/blocked
                                              GATE_APPROVAL     COMPLETE (skip)
                                                        ↓
                                                  approve (or reject)
                                                        ↓
                                                [final validation passed?]
                                                   ↓ YES         ↓ NO
                                               COMPLETE       FAILED/UNAVAILABLE
```

### D. Complete Transition Table

| Current Stage | Stage Result | Next Action | Condition |
|---------------|-------------|-------------|-----------|
| (empty history) | — | Run `profile` | Pipeline just started |
| `upload` | `STAGE_SUCCESS` | Run `profile` | — |
| `upload` | Any other | Stop `PIPELINE_FAILED` | — |
| `profile` | `STAGE_SUCCESS` | Run `discover` | — |
| `profile` | Any other | Stop (failed/blocked/unavailable) | — |
| `discover` | `STAGE_SUCCESS` | Run `plan` | — |
| `discover` | Any other | Stop (failed/blocked/unavailable) | — |
| `plan` | `STAGE_SUCCESS` | Run `generate` | — |
| `plan` | Any other | Stop (failed/blocked/unavailable) | — |
| `generate` | `STAGE_SUCCESS` | Run `execute` | — |
| `generate` | Any other | Stop (failed/blocked/unavailable) | — |
| `execute` | `STAGE_SUCCESS` | Run `diagnose` | — |
| `execute` | Any other | Stop (failed/blocked/unavailable) | — |
| `diagnose` | `STAGE_SUCCESS` + `no_failures` + no prior improve | **COMPLETE** | First diagnosis, no failures |
| `diagnose` | `STAGE_SUCCESS` + `no_failures` + prior improve exists | **GATE_RETEST** | Improved tests pass |
| `diagnose` | `STAGE_SUCCESS` + `failures_diagnosed` + rounds < max | Run `improve` | Improvement loop continues |
| `diagnose` | `STAGE_SUCCESS` + `failures_diagnosed` + rounds ≥ max | **GATE_RETEST** | Loop exhausted |
| `diagnose` | Any other | Stop `PIPELINE_BLOCKED` | Diagnosis unusable |
| `improve` | `STAGE_EXHAUSTED` | **GATE_RETEST** | No changes made |
| `improve` | `STAGE_SUCCESS` | Run `execute` | Improvements applied, re-execute |
| `improve` | `STAGE_BLOCKED` | Stop `PIPELINE_BLOCKED` | No evidence-supported changes |
| `improve` | Any other | Stop (failed) | — |
| `retest` | `STAGE_SUCCESS` + `fixed`/`passed` | **COMPLETE** | Improvements verified |
| `retest` | `STAGE_SUCCESS` + `still_failing`/`regression`/`no_op` | **GATE_REPAIR** | Source repair needed |
| `retest` | `STAGE_SKIPPED` | **GATE_REPAIR** | User skipped retest |
| `retest` | Any other | Stop (failed/blocked/unavailable) | — |
| `repair` | `STAGE_SUCCESS` (validated_pending_approval) | **GATE_APPROVAL** | Candidate awaiting approval |
| `repair` | `STAGE_SKIPPED` | **COMPLETE** | User skipped repair |
| `repair` | Any other | Stop (blocked/unavailable/failed) | — |
| `approve` | `STAGE_APPROVED` + `final_validation=passed` | **COMPLETE** | Repair applied and validated |
| `approve` | `STAGE_APPROVED` + `final_validation=failed` | Stop `PIPELINE_FAILED` | Applied but validation failed |
| `approve` | `STAGE_APPROVED` + `final_validation=unavailable` | Stop `PIPELINE_UNAVAILABLE` | — |
| `approve` | `STAGE_APPROVED` + no final_validation recorded | **COMPLETE** | — |
| `approve` | `STAGE_REJECTED` | Stop `PIPELINE_REJECTED` | User rejected, source unchanged |

### E. Terminal States

`PIPELINE_COMPLETED`, `PIPELINE_FAILED`, `PIPELINE_BLOCKED`, `PIPELINE_UNAVAILABLE`, `PIPELINE_REJECTED`

### F. Human Gates

| Gate Constant | Value | Overall Status | Allowed Actions |
|--------------|-------|----------------|-----------------|
| `GATE_RETEST` | `"awaiting_retest_decision"` | `PIPELINE_WAITING_USER` | `("retest", "skip_retest")` |
| `GATE_REPAIR` | `"awaiting_repair_decision"` | `PIPELINE_WAITING_USER` | `("repair", "skip_repair")` |
| `GATE_APPROVAL` | `"awaiting_repair_approval"` | `PIPELINE_WAITING_APPROVAL` | `("approve", "reject")` |

### G. Improvement Loop

- Configurable via `AUTO_IMPROVEMENT_MAX_ROUNDS` (default: 3)
- Hard-capped at `AUTO_IMPROVEMENT_MAX_ROUNDS_HARD_MAX` (10)
- Each round: `improve → execute → diagnose`
- Loop exits on: `improve` returns `no_change`/`blocked`, or rounds exhausted
- After loop: routes to `GATE_RETEST`

### H. Retest Decision Logic

- `RETEST_FIXED` / `RETEST_PASSED` → **COMPLETE** (improvements verified)
- `RETEST_STILL_FAILING` / `RETEST_REGRESSION` / `RETEST_NO_OP` → **GATE_REPAIR**
- `RETEST_BLOCKED` → Stop `PIPELINE_BLOCKED`
- `RETEST_UNAVAILABLE` → Stop `PIPELINE_UNAVAILABLE`

### I. Repair Decision Logic

- `REPAIR_VALIDATED_PENDING_APPROVAL` → **GATE_APPROVAL**
- `REPAIR_BLOCKED` / `REPAIR_REJECTED` → Stop `PIPELINE_BLOCKED`
- `REPAIR_UNAVAILABLE` → Stop `PIPELINE_UNAVAILABLE`
- `REPAIR_FAILED` → Stop `PIPELINE_FAILED`

### J. Repair Approval Logic

- `approve_repair` applies the exact validated candidate to original source
- Runs final validation after applying
- Source verification: original must match expected `before` content
- `FINAL_VALIDATION_PASSED` → **COMPLETE**
- `FINAL_VALIDATION_FAILED` → Stop `PIPELINE_FAILED`
- `FINAL_VALIDATION_UNAVAILABLE` → Stop `PIPELINE_UNAVAILABLE`

### K. Stuck Detection

- **IMPLEMENTED** (`pipeline.py:159-195`)
- `PIPELINE_STUCK_TIMEOUT_SECONDS` default: 1800 (30 minutes), env-overridable
- `_stale()` checks: `(now - max(stage_started_at, updated_at)).total_seconds() > timeout`
- `_recover_if_stuck()`: transitions stale `running` → `PIPELINE_UNAVAILABLE` with safe reason
- Idempotent: after recovery, state is no longer `running`

### L. Resume Behavior

- `resume_pipeline()` retries the last failed/unavailable stage, then calls `_advance()`
- No-op at human gates (`WAITING_USER`, `WAITING_APPROVAL`) and terminal states (`COMPLETED`, `REJECTED`)
- Not resumable from a human gate or terminal state

### M. Per-Project Concurrency

- **IMPLEMENTED** (`pipeline.py:273-279`)
- `_locks: dict[str, threading.Lock]` — one `threading.Lock` per `project_id`
- `_guard = threading.Lock()` — protects the lock dictionary
- All pipeline mutations acquire `_project_lock(project_id)` before state transitions
- `start_pipeline`, `get_pipeline`, `resume_pipeline`, `decide_*` all hold the lock

---

## SECTION 4 — FRONTEND WORKFLOW

**Status:** IMPLEMENTED
**Evidence:** `frontend/src/` (React SPA), `frontend/package.json`, `frontend/src/App.tsx`

### React Architecture

| Component | Version/Detail | Evidence |
|-----------|---------------|----------|
| React | `^18.3.1` | `package.json:15` |
| React DOM | `^18.3.1` | `package.json:16` |
| React Router | `^6.28.0` (`react-router-dom`) | `package.json:17` |
| TanStack React Query | `^5.62.0` | `package.json:14` |
| TypeScript | `^5.6.3` | `package.json:32` |
| Vite | `^6.0.3` | `package.json:33` |
| Vitest | `^3.0.0` | `package.json:34` |
| Tailwind CSS | `^4.0.0` | `package.json:30` |
| Testing Library | React `^16.1.0`, jest-dom `^6.6.0`, user-event `^14.5.2` | `package.json:22-24` |
| MSW (Mock Service Worker) | `^2.7.0` | `package.json:29` |
| jsdom | `^25.0.1` | `package.json:28` |

### Routes

| Route | Component | Source |
|-------|-----------|--------|
| `/` | `DashboardPage` | `App.tsx:12` |
| `/projects/:id` | `ProjectWorkspacePage` | `App.tsx:13` |

### API Layer (`frontend/src/api/`)

| File | Purpose |
|------|---------|
| `client.ts` | Fetch wrapper: `get<T>()`, `post<T>()`, `postForm<T>()`, `getBlob()`. `ApiError` class with status/detail. |
| `types.ts` | Full TypeScript type definitions for all backend models (755 lines) |
| `projects.ts` | Project API calls (upload, list, get details) |
| `pipeline.ts` | Pipeline API calls (get, start, resume, retest, skip_retest, repair, skip_repair, approve, reject) |
| `results.ts` | Results digest API calls |
| `labels.ts` | Status display labels and terminal-error detection |

### DashboardPage (`DashboardPage.tsx`, 291 lines)

- **Upload:** `<UploadProject>` component → `POST /api/projects/upload` → auto-navigates to project workspace
- **Project list:** Merges browser-local saved references (`useProjectRegistry`) with backend project list (`useBackendProjects` → `GET /api/projects`)
- **Search:** Client-side filter by project name
- **Clear saved list:** Browser-local only; does not affect backend projects
- **Open Project:** Links to `/projects/{id}`

### ProjectWorkspacePage (`ProjectWorkspacePage.tsx`, 209 lines)

- **Project header:** `ProjectHeader` — shows name, pipeline status, decision indicators
- **Pipeline section:**
  - `PipelineStatus` — current pipeline state display
  - `ErrorPanel` — shown on terminal error statuses
  - `CompletionPanel` — shown on `completed` status
  - `DecisionCard` — human gate action buttons (retest/skip_retest, repair/skip_repair, approve/reject)
  - `PipelineProgress` — stage progress visualization
- **Results section:** `ResultsDigest` — read-only test outcome summary
- **Artifacts section:** `ArtifactsTabs` — tabbed view of all `.meta/` artifacts
- **Stage history:** `StageHistory` — chronological stage records
- **Error handling:** 404 detection for missing projects/pipelines, retry buttons, back-to-dashboard links
- **Loading states:** `aria-busy="true"` indicators for pending queries
- **Auto-refresh:** React Query `isFetching` polling on pipeline state

### Frontend Backend API Mapping

| UI Action | Backend API |
|-----------|------------|
| Upload project | `POST /api/projects/upload` |
| List projects | `GET /api/projects` |
| Get project details | `GET /api/projects/{id}` |
| Get pipeline state | `GET /api/projects/{id}/pipeline` |
| Start pipeline | `POST /api/projects/{id}/pipeline/start` |
| Resume pipeline | `POST /api/projects/{id}/pipeline/resume` |
| Retest (decision) | `POST /api/projects/{id}/pipeline/retest` |
| Skip retest | `POST /api/projects/{id}/pipeline/skip-retest` |
| Repair (decision) | `POST /api/projects/{id}/pipeline/repair` |
| Skip repair | `POST /api/projects/{id}/pipeline/skip-repair` |
| Approve repair | `POST /api/projects/{id}/pipeline/approve` |
| Reject repair | `POST /api/projects/{id}/pipeline/reject` |
| Get results | `GET /api/projects/{id}/results` |
| Export project | `GET /api/projects/{id}/export` |

---

## SECTION 5 — CONTAINER TOPOLOGY

**Status:** IMPLEMENTED
**Evidence:** `backend/Dockerfile` (57 lines), `frontend/Dockerfile` (19 lines), `docker/Dockerfile.testrunner` (15 lines), `compose.yaml` (87 lines)

### Backend Container

| Property | Value | Evidence |
|----------|-------|----------|
| Build base | `docker:29.6.1-cli` (Docker CLI stage) | `backend/Dockerfile:12` |
| Runtime base | `python:3.14.6-slim` | `backend/Dockerfile:15` |
| User | UID 1000 (`app`), non-root via `setpriv --reuid=1000 --regid=1000 --keep-groups --no-new-privs` | `backend/Dockerfile:41-57` |
| Port | 8000 (not host-published in compose) | `backend/Dockerfile:50` |
| Workspace volume | `/var/lib/ai-test-platform/workspace` (bind mount, same path host+container) | `compose.yaml:36` |
| Docker socket | `/var/run/docker.sock` (host-root-equivalent access) | `compose.yaml:37` |
| Docker socket group | `group_add: ["${ATP_DOCKER_GID:-999}"]` | `compose.yaml:41-42` |
| Health check | `python -c "import urllib.request; ... /ready"` — 20s start_period, 15s interval, 10s timeout, 10 retries | `compose.yaml:44-49` |
| Entrypoint | `sh -c "mkdir -p ... && chown ... && exec setpriv ... uvicorn app.main:app ..."` | `backend/Dockerfile:57` |
| Testrunner image | Baked into image at `/app/docker/Dockerfile.testrunner` | `backend/Dockerfile:30` |

### Frontend Container

| Property | Value | Evidence |
|----------|-------|----------|
| Build stage | `node:22.20.0-alpine` | `frontend/Dockerfile:6` |
| Build command | `npm ci && npm run build` (tsc -b && vite build) | `frontend/Dockerfile:10-13` |
| Runtime stage | `nginx:1.28.0-alpine` | `frontend/Dockerfile:16` |
| Port mapping | `${ATP_FRONTEND_PORT:-8080}:80` (host-published) | `compose.yaml:59` |
| Nginx config | Proxies `/api/` to backend:8000, blocks `/from-path`, SPA fallback | `frontend/nginx.conf` |
| Health check | `wget -q -O /dev/null http://127.0.0.1/` — 5s start, 15s interval, 5s timeout, 5 retries | `compose.yaml:64-69` |

### Test Runner Container

| Property | Value | Evidence |
|----------|-------|----------|
| Base image | `python:3.12.14-slim` | `docker/Dockerfile.testrunner:3` |
| User | `runner` (non-root) | `docker/Dockerfile.testrunner:8` |
| Installed tools | `pytest==9.1.1`, `coverage==7.16.1` | `docker/Dockerfile.testrunner:7` |
| Entrypoint | `pytest` | `docker/Dockerfile.testrunner:15` |
| Network | `--network none` | `runner.py:170` |
| Memory limit | `--memory 512m` (configurable via `EXECUTION_MEMORY_LIMIT_MB`) | `runner.py:171` |
| CPU limit | `--cpus 1.0` (configurable via `EXECUTION_CPU_LIMIT`) | `runner.py:172` |
| Read-only root | `--read-only` | `runner.py:173` |
| tmpfs /tmp | `--tmpfs /tmp:size=64m` | `runner.py:174` |
| Test mount | `-v {test_path}:/tests:ro` (read-only) | `runner.py:175` |
| Source mount | `-v {source_path}:/source:ro` (read-only) + `PYTHONPATH=/source` | `runner.py:179-182` |
| Cleanup | `--rm` (automatic) | `runner.py:169` |

### Compose Services

| Service | Build Context | Profiles | Dependencies | Restart |
|---------|--------------|----------|-------------|---------|
| `backend` | `backend/Dockerfile` + `testrunner` additional context | default | — | `unless-stopped` |
| `frontend` | `frontend/Dockerfile` | default | `backend` (service_healthy) | `unless-stopped` |
| `testrunner` | `docker/Dockerfile.testrunner` | `["testrunner"]` (build-only) | — | `no` |

### Network

| Property | Value |
|----------|-------|
| Name | `ai-test-platform` |
| Type | Default bridge (single network) |

### Logical Topology

```
Browser (host:8080)
  ↓ HTTP
Nginx (frontend container:80)
  ↓ proxy_pass /api/ → backend:8000
  ↓ SPA fallback → /index.html
FastAPI (backend container:8000)
  ↓ Docker SDK (via /var/run/docker.sock)
Docker Engine (host daemon)
  ↓ docker run --network none --memory 512m --cpus 1.0 --read-only
Sandboxed Test Runner (ephemeral container)
  ↓ mounts /tests:ro, /source:ro
pytest + coverage
```

### DGX/GPU

**NOT IMPLEMENTED.** No GPU-related configuration in Dockerfiles, compose, or application code. `gpu_available()` in `benchmark.py:43-59` probes `nvidia-smi` and marks GPU as unavailable when absent. No DGX B200 configuration exists.

---

## SECTION 6 — CI/CD

**Status:** IMPLEMENTED
**Evidence:** `.github/workflows/ci.yml` (97 lines), `.github/workflows/release.yml` (182 lines)

### CI Workflow (`ci.yml`)

| Property | Value |
|----------|-------|
| Trigger | `pull_request` + `push` to `main` |
| Concurrency | `ci-${{ github.ref }}`, cancel-in-progress: true |
| Permissions | `contents: read` (all jobs) |

| Job | Runner | Timeout | Steps |
|-----|--------|---------|-------|
| `backend-tests` | `ubuntu-latest` | 30m | Checkout → Python 3.14.6 → `pip install -r requirements-dev.txt` → `pytest -q` |
| `frontend-ci` | `ubuntu-latest` | 20m | Checkout → Node 22.20.0 → `npm ci` → `vitest run` → `tsc -b` → `npm run build` |
| `compose-validation` | `ubuntu-latest` | 10m | Checkout → `docker compose --profile testrunner config -q` |
| `container-build` | `ubuntu-latest` | 40m | Checkout → Buildx → `docker compose build testrunner backend frontend` → `docker run --rm --entrypoint python ai-test-platform-backend -c "import app.main"` |

### Release Workflow (`release.yml`)

| Property | Value |
|----------|-------|
| Trigger | `push` tags matching `v*` |
| Concurrency | `release-${{ github.ref }}`, cancel-in-progress: false |
| Permissions | `contents: read`, `packages: write` |

**Phase 1 — Build (all images, no push):**
- Backend: `ghcr.io/giridharbm/ai-test-platform-backend`
- Frontend: `ghcr.io/giridharbm/ai-test-platform-frontend`
- Testrunner: `ghcr.io/giridharbm/ai-test-platform-testrunner`
- All built with `push: false` into GHA cache

**Phase 2 — Publish (after ALL builds succeed):**
- All three images pushed to GHCR with `push: true`

**Tag Validation:**
- Tag must match `vMAJOR.MINOR.PATCH`
- `VERSION` file must match tag exactly
- Version format validated with regex

**Image Tags (per image):**
- `v{version}` (semver)
- `sha-{short_sha}` (12-char)
- `latest` (flavor, disabled by default)

**Published Images (v0.1.0):**
- `ghcr.io/giridharbm/ai-test-platform-backend:v0.1.0`
- `ghcr.io/giridharbm/ai-test-platform-frontend:v0.1.0`
- `ghcr.io/giridharbm/ai-test-platform-testrunner:v0.1.0`

**Pinned GitHub Action SHAs:**
- `actions/checkout@11d5960a326750d5838078e36cf38b85af677262` (v4)
- `actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065` (v5)
- `actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020` (v4)
- `docker/setup-buildx-action@8d2750c68a42422c14e847fe6c8ac0403b4cbd6f` (v3)
- `docker/login-action@c94ce9fb468520275223c153574b00df6fe4bcc9` (v3)
- `docker/metadata-action@c299e40c65443455700f0fdfc63efafe5b349051` (v5)
- `docker/build-push-action@10e90e3645eae34f1e60eeb005ba3a3d33f178e8` (v6)

---

## SECTION 7 — CONFIGURATION

**Status:** IMPLEMENTED
**Evidence:** `backend/app/core/config.py` (225 lines)

### Environment Variables (ATP_*)

| Variable | Default | Type | Purpose | Component | Status |
|----------|---------|------|---------|-----------|--------|
| `ATP_WORKSPACE_DIR` | `{BACKEND_DIR}/workspace` | Path | Root workspace directory | Backend | IMPLEMENTED |
| `ATP_BACKEND_HOST` | `127.0.0.1` | Str | HTTP bind host | Backend | IMPLEMENTED |
| `ATP_BACKEND_PORT` | `8000` | Int (1-65535) | HTTP bind port | Backend | IMPLEMENTED |
| `ATP_TESTRUNNER_IMAGE` | `ai-test-platform-testrunner` | Str | Docker image name for sandbox | Execution | IMPLEMENTED |
| `ATP_FRONTEND_PORT` | `8080` | Int | Host port for frontend nginx | Frontend | IMPLEMENTED |
| `ATP_DOCKER_GID` | `999` | Int | Docker socket group GID | Compose | IMPLEMENTED |
| `ATP_PIPELINE_STUCK_TIMEOUT_SECONDS` | `1800` | Int (≥1) | Stuck pipeline detection timeout | Pipeline | IMPLEMENTED |

### Python Constants

| Constant | Default | Type | Purpose | Component |
|----------|---------|------|---------|-----------|
| `MAX_UPLOAD_FILES` | 5,000 | Int | Max files per upload request | Ingestion |
| `MAX_FILES` | 20,000 | Int | Max files scanned per project | Ingestion |
| `MAX_FILE_SIZE_BYTES` | 2,097,152 (2 MiB) | Int | Per-file content limit | Ingestion |
| `MAX_TOTAL_SIZE_BYTES` | 209,715,200 (200 MiB) | Int | Cumulative upload/scan limit | Ingestion |
| `MAX_DEPTH` | 20 | Int | Directory traversal depth | Ingestion |
| `UPLOAD_CHUNK_SIZE` | 1,048,576 (1 MiB) | Int | Streaming upload chunk | Ingestion |
| `MAX_REL_PATH_LENGTH` | 1,024 | Int | Sanitized relative path length | Ingestion |
| `MAX_PROFILE_FILE_LIST` | 500 | Int | Include file list cap | Profiler |
| `MAX_ENDPOINTS` | 500 | Int | Cap on detected API endpoints | Profiler |
| `MAX_TESTABLE_TARGETS` | 5,000 | Int | Functions/methods/classes in codemap | Discovery |
| `MAX_TEST_FUNCTIONS` | 5,000 | Int | Test functions discovered per project | Discovery |
| `MAX_MAPPING_ENTRIES` | 10,000 | Int | Test-to-source mapping entries | Discovery |
| `MAX_TEST_SPECS` | 10,000 | Int | Test plan specifications | Planner |
| `MAX_GENERATED_FILES` | 1,000 | Int | Generated test files | Generator |
| `MAX_GENERATED_FUNCTIONS` | 10,000 | Int | Generated test functions | Generator |
| `MAX_SCAFFOLD_CONTENT_BYTES` | 524,288 (512 KiB) | Int | Per generated file byte limit | Generator |
| `MAX_EDGE_CASE_TESTS_PER_TARGET` | 20 | Int | Edge case tests per target | Generator |
| `EXECUTION_TIMEOUT_SECONDS` | 120 | Int | Max seconds per execution run | Execution |
| `EXECUTION_MEMORY_LIMIT_MB` | 512 | Int | Docker `--memory` | Execution |
| `EXECUTION_CPU_LIMIT` | 1.0 | Float | Docker `--cpus` | Execution |
| `EXECUTION_MAX_OUTPUT_BYTES` | 1,048,576 (1 MiB) | Int | stdout/stderr capture limit | Execution |
| `EXECUTION_DOCKER_PROBE_RETRIES` | 2 | Int | Extra probes before unavailable | Execution |
| `EXECUTION_DOCKER_PROBE_RETRY_DELAY` | 1.0 | Float | Seconds between retries | Execution |
| `DIAGNOSIS_AI_ENABLED` | `False` | Bool | AI diagnosis opt-in | Diagnosis |
| `DIAGNOSIS_MAX_FINDINGS` | 100 | Int | Cap on findings per run | Diagnosis |
| `DIAGNOSIS_MAX_TRACEBACK_BYTES` | 32,768 | Int | Truncate stored tracebacks | Diagnosis |
| `IMPROVE_AI_ENABLED` | `False` | Bool | AI improvement opt-in | Improvement |
| `IMPROVE_MAX_CHANGES` | 100 | Int | Cap on changes per run | Improvement |
| `IMPROVE_MAX_TEST_FILES` | 1,000 | Int | Cap on files improved | Improvement |
| `IMPROVE_MAX_TEST_BYTES` | 524,288 (512 KiB) | Int | Per improved file byte limit | Improvement |
| `AUTO_IMPROVEMENT_MAX_ROUNDS` | 3 | Int | Max improve→execute→diagnose loops | Pipeline |
| `AUTO_IMPROVEMENT_MAX_ROUNDS_HARD_MAX` | 10 | Int | Hard cap on improvement rounds | Pipeline |
| `REPAIR_MAX_ATTEMPTS` | 3 | Int | Max repair candidates validated | Repair |
| `REPAIR_MAX_ATTEMPTS_HARD_MAX` | 10 | Int | Hard cap on repair attempts | Repair |
| `EVALUATION_MAX_MUTANTS` | 20 | Int | Max mutants per evaluation | Evaluation |
| `MUTATION_TIMEOUT_SECONDS` | 30 | Int | Per-mutant timeout | Evaluation |
| `EVALUATION_TOTAL_TIMEOUT_SECONDS` | 300 | Int | Overall evaluation budget | Evaluation |
| `COVERAGE_TIMEOUT_SECONDS` | 120 | Int | Coverage measurement timeout | Evaluation |
| `BENCHMARK_WARMUP_RUNS` | 2 | Int | Warm-up runs excluded from stats | Evaluation |
| `BENCHMARK_MEASURED_RUNS` | 5 | Int | Measured runs for min/mean/median | Evaluation |
| `BENCHMARK_TIMEOUT_SECONDS` | 120 | Int | Per benchmark run timeout | Evaluation |
| `COMPLEXITY_LARGE_SOURCE_FILES` | 100 | Int | Large project file threshold | Profiler |
| `COMPLEXITY_LARGE_SOURCE_LINES` | 30,000 | Int | Large project line threshold | Profiler |
| `COMPLEXITY_SMALL_SOURCE_FILES` | 20 | Int | Small project file threshold | Profiler |
| `COMPLEXITY_SMALL_SOURCE_LINES` | 4,000 | Int | Small project line threshold | Profiler |

### Risk Scoring Weights

| Weight | Value | Purpose |
|--------|-------|---------|
| `RISK_WEIGHT_NO_TESTS` | 0.40 | No existing tests |
| `RISK_WEIGHT_ARG_COUNT` | 0.15 | Number of arguments |
| `RISK_WEIGHT_ASYNC` | 0.05 | Async function |
| `RISK_WEIGHT_NO_DOCSTRING` | 0.05 | Missing docstring |
| `RISK_WEIGHT_PUBLIC_METHOD` | 0.10 | Public method |
| `RISK_WEIGHT_HIGH_COMPLEXITY` | 0.15 | High complexity |
| `RISK_WEIGHT_LOW_CONFIDENCE_MAP` | 0.10 | Low test mapping confidence |

### Ignored Directories

`.git`, `node_modules`, `__pycache__`, `.pytest_cache`, `.venv`, `venv`, `env`, `dist`, `build`, `target`, `.next`, `coverage`, `htmlcov`, `.idea`, `.vscode`

### Source Language Extensions

`.py` → Python, `.java` → Java, `.js/.jsx/.mjs/.cjs` → JavaScript, `.ts/.tsx` → TypeScript

---

## SECTION 8 — SECURITY BOUNDARIES

**Status:** Partially Implemented
**Evidence:** `backend/Dockerfile`, `runner.py`, `compose.yaml`, `nginx.conf`, `config.py`

| Property | Status | Evidence |
|----------|--------|----------|
| Non-root execution (backend) | **IMPLEMENTED** | `backend/Dockerfile:41-42` — UID 1000 via `setpriv` |
| Non-root execution (sandbox) | **IMPLEMENTED** | `docker/Dockerfile.testrunner:8` — `runner` user |
| Docker sandbox | **IMPLEMENTED** | `runner.py:166-185` — `docker run` with isolation flags |
| Read-only root (sandbox) | **IMPLEMENTED** | `runner.py:173` — `--read-only` |
| Read-only source mount | **IMPLEMENTED** | `runner.py:181` — `-v {source}:/source:ro` |
| Read-only test mount | **IMPLEMENTED** | `runner.py:175` — `-v {tests}:/tests:ro` |
| Network isolation | **IMPLEMENTED** | `runner.py:170` — `--network none` |
| CPU limit | **IMPLEMENTED** | `runner.py:172` — `--cpus 1.0` |
| Memory limit | **IMPLEMENTED** | `runner.py:171` — `--memory 512m` |
| Execution timeout | **IMPLEMENTED** | `config.py:150` — 120s default |
| Temporary filesystem | **IMPLEMENTED** | `runner.py:174` — `--tmpfs /tmp:size=64m` |
| Path containment | **IMPLEMENTED** | `project_ingestion.py:73-87` — traversal prevention, component length check |
| Traversal prevention | **IMPLEMENTED** | `runner.py:322-341` — `_resolve_contained_source()` with `os.path.realpath` containment check |
| Source verification (repair) | **IMPLEMENTED** | `repair.py` — original source must match expected `before` content before apply |
| Atomic writes | **IMPLEMENTED** | `project_ingestion.py:156-159` — `os.replace()` |
| Isolated repair workspace | **IMPLEMENTED** | `repair.py` — candidate validated in temp copy, never original |
| Human approval | **IMPLEMENTED** | `pipeline.py:988-1019` — explicit approve/reject gates |
| `/from-path` blocked in container | **IMPLEMENTED** | `nginx.conf:11-13` — `return 404` for regex match |
| Docker socket access | **IMPLEMENTED** (risk) | `compose.yaml:37` — `/var/run/docker.sock` mounted; host-root-equivalent |
| Authentication | **NOT IMPLEMENTED** | No auth middleware, no JWT, no API keys |
| Authorization | **NOT IMPLEMENTED** | No role/permission system |
| TLS | **NOT IMPLEMENTED** | Nginx listens on port 80; no TLS config |
| CORS | **NOT DOCUMENTED** | No CORS middleware configured in `main.py` |
| Secrets management | **NOT DOCUMENTED** | No vault, no secrets rotation |
| Multi-user isolation | **NOT IMPLEMENTED** | Single-user design; no user model |
| Backup/recovery | **NOT DOCUMENTED** | No backup mechanism |

---

## SECTION 9 — EVALUATION

**Status:** IMPLEMENTED (infrastructure); NO STORED MEASUREMENTS
**Evidence:** `backend/app/evaluation/coverage.py` (178 lines), `backend/app/evaluation/mutation.py` (387 lines), `backend/app/evaluation/benchmark.py` (112 lines), `backend/app/evaluation/orchestrator.py`

### Coverage

| Property | Detail | Evidence |
|----------|--------|----------|
| Implementation | `coverage` Python package inside Docker sandbox | `coverage.py:1-17` |
| Command | `coverage run --branch --source=/source -m pytest -q` then `coverage json` | `coverage.py:40-46` |
| Branch coverage | **IMPLEMENTED** (`--branch` flag) | `coverage.py:42` |
| Line coverage | **IMPLEMENTED** | `coverage.py:42` |
| Sandbox boundary | Runs inside Docker container with read-only mounts | `coverage.py:33-46` |
| Output | `CoverageResult` with per-file line/branch percentages, missing lines | `coverage.py:56-100` |
| COVERAGE_FILE | Written to `/tmp` (container tmpfs), not read-only mounts | `coverage.py:40` |

### Mutation Testing

| Property | Detail | Evidence |
|----------|--------|----------|
| AST methodology | Python `ast` module; walks `BinOp`, `Compare`, `AugAssign`, `Constant(bool)` | `mutation.py:78-99` |
| Mutation operators | Binary: `add↔sub`, `mult↔div`. Comparison: `eq↔ne`, `lt↔ge`, `gt↔le`. Bool flip. AugAssign variants. | `mutation.py:43-57` |
| Mutant limit | `EVALUATION_MAX_MUTANTS = 20` | `config.py:193` |
| Per-mutant timeout | `MUTATION_TIMEOUT_SECONDS = 30` | `config.py:197` |
| Classification | `MUTANT_KILLED`, `MUTANT_SURVIVED`, `MUTANT_TIMEOUT`, `MUTANT_ERROR` | `mutation.py:33-37` |
| Score formula | `mutation_score = killed / valid_mutants` where `valid_mutants = killed + survived` (timeout/error excluded from denominator) | `mutation.py:17` |
| Original source | Never modified; operates on isolated temp copies | `mutation.py:11-12` |

### Benchmark

| Property | Detail | Evidence |
|----------|--------|----------|
| Warmup runs | `BENCHMARK_WARMUP_RUNS = 2` (excluded from stats) | `config.py:209`, `benchmark.py:84` |
| Measured runs | `BENCHMARK_MEASURED_RUNS = 5` | `config.py:213`, `benchmark.py:84` |
| Latency metrics | `min_seconds`, `mean_seconds`, `median_seconds` (rounded to ms) | `benchmark.py:32-40` |
| CPU behavior | Always reported as `cpu_available=True` when Docker is reachable | `benchmark.py:109` |
| GPU probe | `nvidia-smi` subprocess check; honest probe, never fabricates GPU data | `benchmark.py:43-59` |
| GPU status | `gpu_available: bool`, `gpu_status: EVAL_COMPLETED or EVAL_UNAVAILABLE` | `benchmark.py:96-97,111-112` |

### Orchestration

| Property | Detail | Evidence |
|----------|--------|----------|
| Component independence | Each component (coverage/mutation/benchmark) runs independently; failure of one does not block others | `orchestrator.py` |
| Overall status | Derived from component statuses; `EVAL_COMPLETED` only when all complete | `orchestrator.py` |

### CRITICAL: Evaluation Results

**The repository does NOT contain stored coverage, mutation, or benchmark measurement results.** The evaluation infrastructure exists and can produce measurements when invoked via `POST /api/projects/{id}/evaluate`, but:

- No measurements are stored in the repository
- No baseline measurements exist
- No comparative evaluation results exist
- No benchmark results are recorded
- The repository's own test suite (752 tests) has not been measured through this evaluation pipeline

---

## SECTION 10 — REPAIR AND IMPROVEMENT

**Status:** IMPLEMENTED (bounded)
**Evidence:** `backend/app/services/improvement.py` (596 lines), `backend/app/services/repair.py` (1101 lines)

### Improvement (M8)

| Property | Detail | Evidence |
|----------|--------|----------|
| Input | `DiagnosisResult` (from M7) | `improvement.py` |
| Finding selection | Iterates diagnosis findings; selects actionable findings | `improvement.py` |
| CodeMap resolution | Resolves test functions from CodeMap for context | `improvement.py` |
| Allowed defect class | `NotImplementedError` scaffold placeholders only | `improvement.py` |
| Blocked cases | Non-scaffold findings, non-actionable, unsafe-to-touch paths | `improvement.py` |
| Generated body | Replaces `raise NotImplementedError(...)` with import-and-invoke body using explicit edge-case inputs from TestPlan | `improvement.py` |
| Atomic write | Writes to `generated_tests/` directory; source `.meta/` untouched | `improvement.py` |
| Limits | `IMPROVE_MAX_CHANGES=100`, `IMPROVE_MAX_TEST_FILES=1000`, `IMPROVE_MAX_TEST_BYTES=512KiB` | `config.py:169-171` |
| Statuses | `improved`, `partial`, `no_change`, `blocked` | `improvement.py` |

### Repair (M11)

| Property | Detail | Evidence |
|----------|--------|----------|
| Target resolution | Resolves from diagnosis findings + retest results | `repair.py` |
| Candidate generation | Binary operator substitution: `return a op b` → tries alternative operators | `repair.py` |
| Operator families | Binary: `+↔-`, `*↔/`, `==↔!=`, `<↔>=`, `>↔<=` | `repair.py` |
| Confidence | Per-candidate confidence score | `repair.py` |
| Candidate ordering | Deterministic ordering by file path, line, column, operator | `repair.py` |
| Baseline | Captures execution status before repair attempt | `repair.py` |
| Isolated workspace | Candidate validated in temp copy; original source never modified during validation | `repair.py` |
| Validation | Each candidate runs in Docker sandbox; tests must pass | `repair.py` |
| Target transition | `validated_pending_approval` when candidate passes sandbox validation | `repair.py` |
| Regression check | Re-runs tests to verify no regression | `repair.py` |
| Max attempts | `REPAIR_MAX_ATTEMPTS=3`, hard-capped at `REPAIR_MAX_ATTEMPTS_HARD_MAX=10` | `config.py:185-186` |
| Approval | Explicit human approval required (`approve_repair`) | `pipeline.py:988-1000` |
| Final validation | Runs after approval application; verifies applied source passes tests | `repair.py` |
| Source verification | Original source must match expected `before` content before overwrite | `repair.py` |
| Safety boundaries | Never modifies source without approval; bounded operator set; bounded attempts | `repair.py` |

**Current repair is NOT general-purpose automated program repair.** Current supported repair class is bounded to **binary-operator substitution** in `return a op b` expressions only.

---

## SECTION 11 — RESEARCH EVIDENCE MATRIX

| Research Section | Evidence Available | Exact Source | Missing Evidence | Claimable Now? |
|------------------|-------------------|-------------|-----------------|----------------|
| Abstract | System description matches implementation | README.md, docs/ | None for v0.1.0 scope | Yes |
| Introduction | Problem statement documented | README.md | User studies, motivation data | Partial |
| Problem | Test maintenance burden documented | README.md | Quantified industry data | Partial |
| Related Work | NOT DOCUMENTED | — | Full related work section | No |
| Methodology | Pipeline architecture documented | docs/architecture.md | Formal methodology description | Partial |
| Architecture | 3-tier architecture fully documented | docs/architecture.md, compose.yaml, Dockerfiles | None | Yes |
| Algorithms | 17 algorithms with pseudocode documented | Round 2 audit (this report) | Formal complexity analysis | Partial |
| Implementation | Full codebase with version pinning | All source files | None | Yes |
| Experimental Setup | Docker sandbox documented | runner.py, Dockerfiles | Hardware specifications | Partial |
| Results | 752/749/3/0 test results | CI run 35690336923 | Coverage, mutation, benchmark measurements | Partial |
| Security | Sandboxing boundaries documented | runner.py, Dockerfile, compose.yaml | Penetration testing, formal security audit | Partial |
| Limitations | Documented in this report | Section 12 | None for evidence-based claims | Yes |
| Future Work | M17 DGX B200 + AI integration planned | docs/milestones/ | Implementation evidence | No (planned only) |
| Conclusion | Matches implementation scope | This report | None | Yes |

### Six Evidence-Supported Research Contributions

1. **Deterministic pipeline orchestration:** Sequential gated state machine with human decision gates, stuck detection, and resume capability (`pipeline.py:1020 lines`)
2. **Sandboxed test execution:** Docker-based isolation with network disabled, read-only mounts, bounded resources (`runner.py:550 lines`)
3. **Risk-scored test planning:** Weighted formula `RiskScore = Σ(Wi × Si)` with 7 risk factors (`risk_scorer.py:102 lines`, `test_planner.py:291 lines`)
4. **Bounded source repair:** Binary-operator substitution with isolated validation, human approval gates, final validation (`repair.py:1101 lines`)
5. **Deterministic failure diagnosis:** Category/severity classification with source-location linkage, no AI dependency (`diagnose.py:662 lines`)
6. **Evaluation infrastructure:** Coverage (line+branch), mutation (AST-based), benchmark (latency) — all in sandbox (`evaluation/*.py`)

---

## SECTION 12 — LIMITATIONS AND GAPS

| Limitation | Classification | Evidence |
|-----------|---------------|----------|
| Python-only analysis/generation | IMPLEMENTATION LIMITATION | `config.py:84-89` — only `.py` files parsed by AST; Java/JS/TS extensions detected but not analyzed |
| Heuristic test-to-source mapping | IMPLEMENTATION LIMITATION | `test_discovery.py` — confidence-based, not semantic; `TestMapping.method` limited to `name_similarity`, `import_analysis`, `none` |
| Heuristic risk scoring | IMPLEMENTATION LIMITATION | `risk_scorer.py` — weighted sum formula, not validated against real defect data |
| Scaffold-only test generation | IMPLEMENTATION LIMITATION | `test_generator.py` — generates `NotImplementedError` placeholders; improvement replaces with import-invoke bodies only |
| Limited improvement (scaffold only) | IMPLEMENTATION LIMITATION | `improvement.py` — only targets `NotImplementedError` placeholders; cannot improve non-scaffold tests |
| Limited repair (binary ops only) | IMPLEMENTATION LIMITATION | `repair.py` — only `return a op b` substitution; not general-purpose APR |
| AI features disabled | IMPLEMENTATION LIMITATION | `DIAGNOSIS_AI_ENABLED=False`, `IMPROVE_AI_ENABLED=False`, `_LOCAL_BACKEND=None` — no AI/ML implemented |
| GPU inference absent | IMPLEMENTATION LIMITATION | `benchmark.py:43-59` — GPU probe returns False; no GPU code paths |
| No external benchmark corpus | EVALUATION GAP | All validation is synthetic in-test fixtures; no industry benchmarks |
| Synthetic validation only | EVALUATION GAP | Tests run on platform's own code; no external project validation |
| No stored evaluation measurements | EVALUATION GAP | Evaluation infrastructure produces but does not persist measurements in repo |
| No comparative evaluation | EVALUATION GAP | No comparison against other test generation tools or baselines |
| No scalability study | EVALUATION GAP | No benchmarks on large codebases; limits are configured but not validated |
| No formal complexity analysis | EVALUATION GAP | Algorithms documented but computational complexity not formally analyzed |
| No authentication | IMPLEMENTATION LIMITATION | No auth middleware; all endpoints accessible to any network client |
| No TLS | IMPLEMENTATION LIMITATION | Nginx listens on port 80; TLS must be added externally |
| Docker socket host-root-equivalent | IMPLEMENTATION LIMITATION | `compose.yaml:37` — mount grants full Docker API access; must not be exposed |
| Single-host architecture | IMPLEMENTATION LIMITATION | No distributed execution; single uvicorn worker; single Docker daemon |
| Multi-project concurrency | IMPLEMENTATION LIMITATION | Thread-per-project locks; no distributed locking; no horizontal scaling |
| No monitoring/metrics | NOT DOCUMENTED | No Prometheus, OpenTelemetry, or health metrics beyond `/health` and `/ready` |
| No backup/recovery | NOT DOCUMENTED | Filesystem persistence only; no backup strategy documented |
| Tree-sitter not used | PLANNED FUTURE WORK | Python `ast` used for analysis; Tree-sitter mentioned in docs for future multi-language |
| Multi-language support | PLANNED FUTURE WORK | Extension detection exists for Java/JS/TS but analysis is Python-only |
| DGX B200 hardware | PLANNED FUTURE WORK | No implementation evidence; requires hardware access |

---

## SECTION 13 — CURRENT CAPABILITY STATEMENT

### A. CURRENT IMPLEMENTATION (v0.1.0 at HEAD fd8faa2)

The AI Test Platform v0.1.0 is a **deterministic, privacy-preserving automated test pipeline** for Python projects. It:

1. **Ingests** Python projects via file upload or local path registration
2. **Profiles** project structure (languages, metrics, complexity) via AST analysis
3. **Discovers** source functions/classes and test functions via Python `ast` module
4. **Maps** tests to source targets using heuristic name-similarity and import analysis
5. **Plans** test specifications with risk-scored prioritization (`RiskScore = Σ(Wi × Si)`)
6. **Generates** pytest test scaffolds with `NotImplementedError` placeholders
7. **Executes** tests in Docker sandboxes with network isolation, read-only mounts, bounded resources
8. **Diagnoses** failures deterministically (category, severity, source linkage)
9. **Improves** scaffold tests by replacing `NotImplementedError` with import-and-invoke bodies
10. **Re-tests** improved tests to verify fixes
11. **Repairs** source code via bounded binary-operator substitution (max 3 attempts)
12. **Evaluates** via coverage (line+branch), mutation testing (AST-based), and CPU/GPU benchmarking
13. **Exports** completed projects as ZIP archives
14. **Persists** all state as JSON files in `.meta/` directories (no database)
15. **Orchestrates** via a sequential gated pipeline with human decision points, stuck detection, and resume

All 752 backend tests pass (749 passed, 3 skipped on Windows). CI is green on GitHub Actions. Docker images are published to GHCR.

### B. ORIGINAL PROJECT VISION

The AI Test Platform was conceived as an **AI-powered** automated testing tool that would:

- Use **LLM/AI models** to generate high-quality test cases (currently disabled)
- Support **multiple programming languages** via Tree-sitter (currently Python-only analysis)
- Run on **DGX B200 GPU hardware** for AI inference (not implemented)
- Provide **embeddings/RAG/vector DB** for intelligent test generation (not implemented)
- Achieve **production-grade security** with authentication, TLS, and multi-user isolation (not implemented)

### C. FUTURE / M17

Planned work includes:

- **AI/LLM Integration:** `DIAGNOSIS_AI_ENABLED` and `IMPROVE_AI_ENABLED` flags exist but are `False`; local/private AI backend integration is architecturally prepared
- **GPU Inference:** `gpu_available()` probe exists; GPU-accelerated inference on DGX B200 planned
- **DGX B200:** Hardware-dependent; requires physical access for environment validation
- **Tree-sitter:** Would enable multi-language AST analysis beyond Python's `ast` module
- **Multi-language support:** Extension detection exists for Java/JS/TS but code analysis is Python-only
- **Embeddings/RAG/Vector DB:** NOT DOCUMENTED in implementation; mentioned in project vision
- **Authentication/TLS:** NOT IMPLEMENTED; required for multi-user deployment
- **Monitoring/Metrics:** NOT DOCUMENTED; Prometheus/OpenTelemetry integration planned

---

## FINAL — MASTER EVIDENCE MATRIX

| Capability | Current Status | Evidence | Limitation | Future Work |
|-----------|---------------|----------|-----------|-------------|
| Project upload | IMPLEMENTED | `projects.py:33-76`, `ingestion.py:354-397` | File size/count limits | — |
| Local path registration | IMPLEMENTED | `projects.py:79-82` | Blocked in containerized mode | — |
| Project profiling | IMPLEMENTED | `profiler.py:583 lines` | Python-only analysis | Multi-language via Tree-sitter |
| Code discovery | IMPLEMENTED | `discovery.py`, `code_analyzer.py` | Python AST only | Tree-sitter |
| Test-to-source mapping | IMPLEMENTED | `test_discovery.py:233 lines` | Heuristic, not semantic | LLM-based mapping |
| Risk scoring | IMPLEMENTED | `risk_scorer.py:102 lines` | Heuristic weights, not validated | Validated against defect data |
| Test plan generation | IMPLEMENTED | `test_planner.py:291 lines` | Bounded by risk formula | AI-enhanced planning |
| Test scaffold generation | IMPLEMENTED | `test_generator.py:428 lines` | NotImplementedError placeholders | LLM-generated test bodies |
| Docker sandbox execution | IMPLEMENTED | `runner.py:550 lines` | Single Docker daemon | Distributed execution |
| Failure diagnosis | IMPLEMENTED | `diagnose.py:662 lines` | Deterministic only; AI disabled | AI-enhanced diagnosis |
| Test improvement | IMPLEMENTED | `improvement.py:596 lines` | Scaffold targets only | General test improvement |
| Re-test verification | IMPLEMENTED | `retest.py:499 lines` | — | — |
| Source repair | IMPLEMENTED | `repair.py:1101 lines` | Binary operator substitution only | General APR |
| Coverage evaluation | IMPLEMENTED | `coverage.py:178 lines` | No stored measurements | Persist and compare |
| Mutation testing | IMPLEMENTED | `mutation.py:387 lines` | AST operators only; max 20 mutants | More operators, more mutants |
| Benchmark | IMPLEMENTED | `benchmark.py:112 lines` | CPU only (GPU unavailable) | GPU benchmark on DGX |
| Pipeline orchestration | IMPLEMENTED | `pipeline.py:1020 lines` | Single-host, single-worker | Distributed orchestration |
| Stuck detection | IMPLEMENTED | `pipeline.py:159-195` | Time-based heuristic | Heartbeat-based |
| Resume | IMPLEMENTED | `pipeline.py:903-923` | Retries last failed stage only | Partial resume |
| Concurrency control | IMPLEMENTED | `pipeline.py:273-279` | Thread-per-project locks | Distributed locking |
| Human approval gates | IMPLEMENTED | `pipeline.py:665-672` | — | — |
| Results digest | IMPLEMENTED | `results.py:138 lines` | Derived, not persisted | — |
| Export | IMPLEMENTED | `project_export.py:146 lines` | Upload-origin only | Path-origin export |
| Frontend SPA | IMPLEMENTED | `frontend/src/` (React 18 + Vite + Tailwind) | — | — |
| CI/CD | IMPLEMENTED | `ci.yml`, `release.yml` | — | — |
| Docker containerization | IMPLEMENTED | Dockerfiles, `compose.yaml` | — | — |
| Authentication | NOT IMPLEMENTED | — | No auth | Required for multi-user |
| TLS | NOT IMPLEMENTED | — | No TLS | Required for production |
| Multi-language | NOT IMPLEMENTED | Extension detection only | Python analysis only | Tree-sitter |
| AI/LLM integration | NOT IMPLEMENTED | Flags exist, disabled | No AI backend | M17 |
| GPU inference | NOT IMPLEMENTED | Probe exists | No GPU hardware | DGX B200 |
| Monitoring | NOT DOCUMENTED | — | No metrics | Prometheus/OpenTelemetry |

---

## FINAL — VERIFIED FACTS

```
Project:           AI Test Platform
Version:           0.1.0
HEAD:              fd8faa2c5a0b45b1e45d9f31be0400fd88870f5a
Branch:            main
Release tag:       v0.1.0 (annotated, points to c6fd64f)
Backend tests:     752 collected / 749 passed / 3 skipped / 0 failed (Windows)
                   752 collected / 752 passed / 0 failed (CI Linux)
Frontend test files: frontend/src/**/*.test.ts (Vitest)
Major architecture: Browser → Nginx → FastAPI → Docker → Sandboxed pytest
Current AI status:  DISABLED (DIAGNOSIS_AI_ENABLED=False, IMPROVE_AI_ENABLED=False)
Current GPU status: UNAVAILABLE (no GPU hardware detected)
Current DGX status: NOT IMPLEMENTED (requires hardware access)
Current deployment: Docker Compose (3 containers) + GHCR images
Current persistence: Filesystem (.meta/*.json), no database
Current security model: Docker sandbox isolation, non-root, read-only mounts,
                        no network; NO auth/TLS/CORS/multi-user
Current research evidence: 752/749/3 test results only;
                           no coverage/mutation/benchmark measurements stored
Major experimental gaps: No external benchmark corpus, no comparative evaluation,
                         no stored evaluation measurements, no scalability study
```

---

## FINAL — EVIDENCE CONFIDENCE

| Section | Confidence | Basis |
|---------|-----------|-------|
| Section 1 — API Inventory | **HIGH** | Directly verified in `projects.py` and `main.py` source |
| Section 2 — Persistence | **HIGH** | Directly verified in `project_ingestion.py` and model files |
| Section 3 — Pipeline State Machine | **HIGH** | Directly verified in `pipeline.py` (model + service, 1098 lines) |
| Section 4 — Frontend Workflow | **HIGH** | Directly verified in React source, API types, package.json |
| Section 5 — Container Topology | **HIGH** | Directly verified in Dockerfiles and compose.yaml |
| Section 6 — CI/CD | **HIGH** | Directly verified in GitHub Actions workflow files |
| Section 7 — Configuration | **HIGH** | Directly verified in `config.py` (225 lines) |
| Section 8 — Security Boundaries | **HIGH** | Directly verified in runner.py, Dockerfile, compose.yaml |
| Section 9 — Evaluation | **HIGH** | Directly verified in evaluation/*.py; gap (no stored results) verified by absence |
| Section 10 — Repair/Improvement | **HIGH** | Directly verified in repair.py and improvement.py |
| Section 11 — Research Evidence | **MEDIUM** | Synthesized from codebase; some claims require external validation |
| Section 12 — Limitations | **HIGH** | Evidence-based; each limitation traced to specific code/config |
| Section 13 — Capability Statement | **HIGH** | Directly verified against implementation |

---

*Report compiled from repository source code, tests, configuration, Docker/CI files, existing documentation, and Round 1-3 audit evidence. All claims cite explicit repository evidence. No technologies, APIs, algorithms, metrics, or capabilities are invented.*
