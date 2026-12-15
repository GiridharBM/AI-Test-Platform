# Changelog

All notable changes to the AI Test Platform will be documented in this file.

## Unreleased — UI modernization and verification

### Frontend

- Modernized the visual system: sticky glass header, warm lab-console palette, card-based dashboard and workspace, responsive project grid, hover/focus states, and consistent chips/buttons/inputs.
- Dashboard now shows project counts, a searchable/capped project grid (12 cards at a time with "Show more"), and clearer empty states.
- Workspace sections are grouped into cards; pipeline progress uses a compact stage list with clear done/active/pending/attention/failed states.
- Added a meta description, theme color, and `public/robots.txt`.
- API requests now use `cache: 'no-store'` so stale proxy responses cannot mask a restarted backend.
- Added an optional `ATP_API_TARGET` override for the Vite dev proxy (default remains `http://127.0.0.1:8000`).

### Backend

- Mutation classification now strips ANSI escape sequences before parsing pytest output, so results do not depend on `FORCE_COLOR`/terminal settings.
- The mutation and offline F2 test harnesses force plain pytest output for stable assertions.

### Verification

- Backend: 1760 passed, 0 failed, 0 skipped (with Docker ready).
- Frontend: 312 passed; `npm run build` (TypeScript + Vite) succeeds.
- Lighthouse: 100 accessibility / 100 best practices / 100 SEO on the dashboard and a completed project workspace.
- `docker compose config -q` succeeds; `/health` and `/ready` return healthy/ready.
- Docker images rebuilt (`backend`, `frontend`, `testrunner`) and the compose stack verified healthy.
- Real browser smoke test through the Dockerized frontend (`nginx → backend container → Docker testrunner`): uploaded a two-file buggy project, ran the full automatic pipeline, approved the validated repair candidate, and reached `completed`; `calc.py` was changed from `a + b` to `a - b` and final validation passed.

### Docker

- Host ports are configurable: `ATP_FRONTEND_HOST_PORT` (default `5173`) and `ATP_BACKEND_HOST_PORT` (default `8000`).

## v0.1.0 — First Release

Release: v0.1.0
Tag: v0.1.0
Status: Released and verified

### Autonomous Testing Pipeline

- **M1–M6:** Core autonomous testing pipeline — ingestion, profiling, code map, test planning, generation, sandboxed execution
- **M7:** Deterministic failure diagnosis with optional local/private AI boundary
- **M8:** Deterministic test improvement (scaffold regeneration)
- **M9:** Re-test verification (improved tests vs baseline)
- **M10:** Evaluation — dynamic Python execution coverage, bounded mutation testing, bounded CPU/GPU benchmarking
- **M11:** Source-code repair with human approval

### Infrastructure

- **M14:** Source resolution, results semantics, pipeline resume
- **M15:** Persistence, recovery, observability, project discovery
- **M16-A:** Configuration and reproducibility — pinned dependencies, environment variables
- **M16-B:** Containerization — Docker Compose topology (nginx → FastAPI → Docker socket → testrunner)
- **M16-C:** CI and release machinery — GitHub Actions CI, GHCR publishing

### Published Images

| Image | Tag |
|---|---|
| `ghcr.io/giridharbm/ai-test-platform-backend` | v0.1.0 |
| `ghcr.io/giridharbm/ai-test-platform-frontend` | v0.1.0 |
| `ghcr.io/giridharbm/ai-test-platform-testrunner` | v0.1.0 |

### Known Limitations

- Single uvicorn worker (no horizontal scaling)
- No authentication/authorization
- No TLS/CORS redesign
- Docker socket access is host-root-equivalent
- Python-only evaluation (no Java/JS/TS)
- No LLM inference or AI model serving
- No GPU acceleration (planned for M17)
