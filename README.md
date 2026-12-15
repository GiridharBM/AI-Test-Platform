# AI Test Platform

A privacy-preserving, GPU-accelcelerated autonomous GenAI platform for automated software testing.

## Current Status

> **Milestone 16 — CLOSED — VERIFIED**
> Release: **v0.1.0** (published to GHCR)

The platform can ingest and profile projects, produce a structured code map, generate prioritised test plans, produce deterministic test scaffolds, and execute them in an isolated Docker sandbox. It diagnoses test failures deterministically, improves generated tests deterministically, verifies improvements via deterministic re-testing, and evaluates the testing pipeline: dynamic Python execution coverage, bounded mutation testing, and bounded CPU/GPU benchmarking, all run inside the Docker sandbox. The pipeline supports source-code repair with human approval, persistence and recovery, observability, and project discovery. All stages are deterministic by default and private. Optional local AI assistance (test generation, diagnosis, repair suggestions via a loopback Ollama sidecar) is disabled by default and fails safe to deterministic behavior. No source code is modified without approval. No external/cloud calls.

## Milestones

| Milestone | Status | Scope |
|---|---|---|
| M1–M6 | Implemented | Core autonomous testing pipeline: ingestion, profiling, code map, test planning, generation, execution |
| M7 | Implemented | Deterministic failure diagnosis with optional local/private AI boundary |
| M8 | Implemented | Deterministic test improvement (scaffold regeneration) |
| M9 | Implemented | Re-test verification (improved tests vs baseline) |
| M10 | Implemented | Evaluation: dynamic coverage, bounded mutation testing, CPU/GPU benchmarking |
| M11 | Implemented | Source-code repair with human approval |
| M14 | Implemented | Source resolution, results semantics, pipeline resume |
| M15 | Implemented | Persistence, recovery, observability, project discovery |
| M16 | **CLOSED — VERIFIED** | Configuration, containerization, CI, release machinery |
| M17-A/B/C | Implemented | Provider-independent local inference (Ollama sidecar), AI-assisted test generation, diagnosis, and repair candidates — all disabled by default |
| M17-D/E1–E3 | Implemented | Evaluation harness and fixtures, adversarial validation, diagnosis/repair evaluation |
| DGX B200 | **PLANNED** | NVIDIA DGX B200 deployment for larger GPU experiments (inference validated on local RTX 5060 only) |

## Long-Term Vision

The platform autonomously tests software projects through a continuous loop:

```
Analyze → Plan → Generate → Execute → Diagnose → Improve → Re-test → Evaluate
```

1. **Analyze** — repository-level code understanding via code-aware RAG
2. **Plan** — risk-based and requirements-based test planning
3. **Generate** — autonomous generation of unit, integration, API, edge-case, security-oriented, and regression tests
4. **Execute** — sandboxed test runs in Docker containers
5. **Diagnose** — AI-driven failure analysis and potential bug detection
6. **Improve** — test regeneration and sandboxed code repair (human approval required before modifying the original project)
7. **Re-test** — verify M8 improvements fixed diagnosed failures
8. **Evaluate** — coverage analysis, mutation testing, and CPU/GPU benchmarking

## Planned Technology Areas

These are planned, not yet implemented:

- **Frontend:** React, Vite, TypeScript, Tailwind CSS (current stack; planned Next.js dashboard for live agent activity)
- **Backend:** FastAPI, Python
- **AI/ML:** PyTorch, Hugging Face Transformers, open-source coding LLMs
- **Code intelligence:** Tree-sitter, code-aware RAG
- **Vector store:** Qdrant
- **Execution:** Docker sandboxed test execution
- **Acceleration:** NVIDIA GPU inference — local RTX 5060 verified (partial offload); NVIDIA DGX B200 for larger experiments — **PLANNED** (see [M17 — DGX B200](docs/milestones/M17-dgx-b200.md); local AI inference status in [AI Inference](docs/architecture/ai-inference.md))
- **Language coverage:** Python, Java, JavaScript/TypeScript testing

## Development Principle

This project is implemented incrementally. Each milestone is verified before the next one begins. See [docs/architecture/architecture.md](docs/architecture/architecture.md) for the current architecture state.

## Repository Layout

```
frontend/    React/Vite/TypeScript dashboard
backend/     FastAPI application
docker/      Sandbox execution configs
benchmarks/  CPU/GPU benchmarking (future)
experiments/ Research experiments (future)
docs/        Architecture, deployment, release, milestones, audits
```

## Quick Start

### Local Development

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate        # Windows
source .venv/bin/activate     # Linux/macOS
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

Open `http://localhost:8000` for the project-ingestion UI, or use the API directly:

| Endpoint | Method | Description |
|---|---|---|
| `/health` | GET | Service health check |
| `/ready` | GET | Readiness gate (workspace + Docker) |
| `/api/projects/upload` | POST | Upload a project folder (multipart) |
| `/api/projects/from-path` | POST | Register a local directory for profiling |
| `/api/projects/{id}/profile` | POST | Run deterministic profiling |
| `/api/projects/{id}/discover` | POST | Run test discovery and build code map |
| `/api/projects/{id}/plan` | POST | Generate prioritised test plan |
| `/api/projects/{id}/generate` | POST | Generate deterministic test scaffolds |
| `/api/projects/{id}/execute` | POST | Execute tests in Docker sandbox |
| `/api/projects/{id}/diagnose` | POST | Run deterministic failure diagnosis |
| `/api/projects/{id}/improve` | POST | Improve failing generated tests deterministically |
| `/api/projects/{id}/retest` | POST | Re-test M8 improvements and compare against baseline |
| `/api/projects/{id}/evaluate` | POST | Run coverage, mutation, and benchmark evaluation |
| `/api/projects/{id}` | GET | Retrieve metadata, profile, code map, test plan, generated tests, execution, diagnosis, improvement, retest, and evaluation results |

Run tests:

```bash
pytest          # 1760 tests — ingestion, profiling, discovery, planning, generation, execution, diagnosis, improvement, retest, evaluation, API, security, AI inference
```

### Frontend Development

```bash
cd frontend
npm install
npm test -- --run     # 312 Vitest tests
npm run build         # TypeScript check + production bundle
npm run dev           # Vite dev server on http://127.0.0.1:5173
```

The dev server proxies `/api` and `/health` to `http://127.0.0.1:8000` by
default. If the backend runs on another port, set `ATP_API_TARGET` (PowerShell:
`$env:ATP_API_TARGET='http://127.0.0.1:8010'; npm run dev`; bash:
`ATP_API_TARGET=http://127.0.0.1:8010 npm run dev`).

### Container Deployment (Docker Compose)

Full production topology for the whole platform (browser → nginx/SPA → FastAPI
backend → Docker socket → dynamic testrunner containers). Runs on Linux hosts
and Windows with Docker Desktop; see
[docs/deployment/deployment.md](docs/deployment/deployment.md) for Docker GID
setup, workspace bind requirements (including the Windows Docker Desktop
path scheme), and security notes.

Host ports (defaults): **frontend http://localhost:5173**, **backend
http://localhost:8000** (`/health`, `/ready`, `/docs`). Override them with
`ATP_FRONTEND_HOST_PORT` / `ATP_BACKEND_HOST_PORT` if a port is already in use.
The frontend proxies `/api` and `/health` to `backend:8000` over the compose
network.

```bash
# 1. Machine-specific settings go in `.env` next to compose.yaml (gitignored;
#    see .env.example). Windows Docker Desktop example:
#      ATP_WORKSPACE_HOST_PATH='D:\Projects\AI Test Platform\backend\workspace'
#      ATP_WORKSPACE_CONTAINER_PATH=/run/desktop/mnt/host/d/Projects/AI Test Platform/backend/workspace
#      ATP_DOCKER_GID=0
#    Linux defaults hold when unset (identical-path /var/lib/ai-test-platform/workspace).

# 2. Build (first run / after code changes; also refreshes the sandbox image).
docker compose --profile testrunner build

# 3. Start the stack.
docker compose up -d

# 4. Status / logs / stop.
docker compose ps
docker compose logs -f backend frontend
docker compose down            # containers + network; workspace data is kept
```

Verify:

```bash
curl http://localhost:8000/health   # backend
curl http://localhost:8000/ready
curl http://localhost:5173/health   # via nginx proxy (same handler)
```

Notes:

- Both services publish host ports (5173 frontend, 8000 backend). The backend
  port exposes the API/dashboard directly; `/api/projects/from-path` is
  excluded at the nginx proxy only (available on the direct backend port).
- The backend requires the Docker socket for sandboxed execution; mounting it
  grants host-root-equivalent Docker control — restrict this deployment to a
  trusted host. The socket is never exposed over TCP.
- The workspace is a bind mount of the repo's `backend/workspace` on Windows
  (see `.env` above) and an identical-path bind mount at
  `/var/lib/ai-test-platform/workspace` on Linux (do not use a named volume).
  Uploads and artifacts persist across `docker compose down`/`up`.

### Published Images (v0.1.0)

| Image | Registry |
|---|---|
| `ghcr.io/giridharbm/ai-test-platform-backend:v0.1.0` | GHCR |
| `ghcr.io/giridharbm/ai-test-platform-frontend:v0.1.0` | GHCR |
| `ghcr.io/giridharbm/ai-test-platform-testrunner:v0.1.0` | GHCR |

See [docs/release/release.md](docs/release/release.md) for the release process.
See [docs/release/CHANGELOG.md](docs/release/CHANGELOG.md) for the changelog.

## Documentation

| Document | Description |
|---|---|
| [Architecture](docs/architecture/architecture.md) | System architecture, all milestones |
| [Deployment](docs/deployment/deployment.md) | Docker Compose deployment guide |
| [Release](docs/release/release.md) | Release process and GHCR publishing |
| [CHANGELOG](docs/release/CHANGELOG.md) | Release history |
| [Security Model](docs/security/security-model.md) | Security boundaries and trust model |
| [Setup](docs/development/setup.md) | Development environment setup |
| [Testing](docs/development/testing.md) | Test suite guide |
| [Contributing](docs/development/CONTRIBUTING.md) | Contribution guidelines |

## Milestone Documentation

| Document | Description |
|---|---|
| [M15 — Persistence](docs/milestones/M15-persistence.md) | Persistence, recovery, observability |
| [M16-A — Configuration](docs/milestones/M16-A-configuration.md) | Configuration and reproducibility |
| [M16-B — Containerization](docs/milestones/M16-B-containerization.md) | Docker Compose topology |
| [M16-C — CI/Release](docs/milestones/M16-C-ci-release.md) | CI workflow and release machinery |
| [M17 — DGX B200](docs/milestones/M17-dgx-b200.md) | **PLANNED** — NVIDIA DGX B200 (local AI inference implemented separately; see [AI Inference](docs/architecture/ai-inference.md)) |

## License

MIT
