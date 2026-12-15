# Testing Guide

## Backend Tests

```bash
cd backend
pytest
```

**Verified baseline (2026-12-15, Docker ready):** **1760 passed / 0 failed / 0 skipped** (57 warnings).

The Docker-live tests run when Docker is available and self-skip when it is unavailable.

Run a specific test:

```bash
pytest tests/test_health.py -v
```

## Frontend Tests

```bash
cd frontend
npx vitest run
```

Run in watch mode:

```bash
npx vitest
```

Frontend baseline: **28 files / 312 tests passing**, plus `npm run typecheck` and `npm run build` clean.

## Typecheck

```bash
cd frontend
npm run typecheck
```

## Production Build

```bash
cd frontend
npm run build
```

## CI-Equivalent Validation

To replicate the CI workflow locally:

```bash
# Backend
cd backend
python -m pytest -q

# Frontend
cd frontend
npx vitest run
npm run typecheck
npm run build

# Compose validation
docker compose --profile testrunner config -q

# Container build
docker compose --profile testrunner build testrunner backend frontend
```

## Test Structure

Backend tests are organized by feature:

| Test File | Coverage |
|---|---|
| `test_projects_api.py` | Project CRUD, upload, from-path |
| `test_pipeline.py` | Pipeline state machine |
| `test_execution.py` | Docker sandbox execution |
| `test_diagnosis.py` | Failure diagnosis |
| `test_improvement.py` | Test improvement |
| `test_retest.py` | Re-test verification |
| `test_evaluation.py` | Coverage, mutation, benchmark |
| `test_repair.py` | Source-code repair |
| `test_readiness.py` | Health/readiness endpoints |
| `test_config_env.py` | Environment variable configuration |
| `test_ai_testgen.py` / `test_ai_testbodies.py` | AI-assisted test generation and body validation |
| `test_ai_diagnose.py` | AI-assisted diagnosis gating and validation |
| `test_ai_repair.py` | AI repair candidates in the M11 workflow |
| `test_llm_provider.py` / `test_ollama_backend.py` | Provider interface, sidecar client, GPU detection |
| `test_e2_adversarial.py` | Adversarial validator and mocked-provider tests |

## Docker Sandbox Tests

Some tests require Docker. If Docker is unavailable, these tests are skipped or fail gracefully. The sandbox tests verify:

- Isolated pytest execution with `--network none`
- Read-only source mounting
- Resource limits (memory, CPU, timeout)
- Automatic cleanup
