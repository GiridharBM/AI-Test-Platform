# Project Status

**Status date:** 2026-12-15  
**Repository:** `D:\Projects\AI Test Platform`  
**Git commit:** `7a9ea3d` on `main`, synced with `origin/main`

## 1. Is the project complete?

**Yes — for the currently scoped platform.** The implementation covers M1–M16,
M17-A/B/C (provider interface, Ollama sidecar, AI-assisted test generation,
diagnosis, and repair candidates), and M17-D/E1–E3 evaluation and validation.
The frontend is implemented and modernized, and the full Docker Compose stack
(backend + frontend + testrunner) is built and verified.

**Not complete / still planned:**

- NVIDIA DGX B200 / H200 integration and larger GPU experiments.
- Authentication/authorization and TLS for untrusted networks.
- RAG, embeddings, vector database, Tree-sitter, GitHub API integration,
  Next.js live-agent dashboard, and Java/JavaScript/TypeScript support.
- Publication submission: prepared locally, **not submitted**.

## 2. Current verification snapshot

Results below are separately recorded runs, not one atomic run.

| Area | Result |
|---|---|
| Backend tests (`pytest -q`, Docker ready) | **1760 passed, 0 failed, 0 skipped** |
| Frontend tests (`npx vitest run`) | **312 passed** (28 files) |
| Frontend typecheck + production build | `tsc -b && vite build` **passed** |
| Docker images | `backend`, `frontend`, `testrunner` built locally |
| Docker Compose stack | backend + frontend **healthy**; `/health` and `/ready` HTTP 200 |
| Lighthouse | **100 accessibility / 100 best practices / 100 SEO** on Dashboard and Project Workspace |
| Real Docker/browser smoke test | buggy `subtract` project uploaded via Dockerized frontend, repaired `+` → `-`, approved, **completed**; source verified and export ZIP downloaded |
| Additional repair test | `multiply` project repaired `+` → `*`, approved, **completed** |
| Fail-closed repair test | `is_even` project (`% 2 == 1`) ended **blocked** with no deterministic parity candidate |
| Evaluation test | `subtract` project: coverage completed 40.0%, benchmark completed median 2.545 s, mutation blocked by failing scaffold baseline |

Generated scaffolds that have no deterministic input evidence remain
`NotImplementedError`; the pipeline tolerates them but never counts them as
passing. `Improvement`, `Re-test`, `Evaluation`, and `repair` may therefore
honestly report `blocked` / `still_failing` while a real behavioral bug is
still fixed and the final pipeline state is `completed`.

## 3. Running and stopping

Host ports are configurable with `ATP_FRONTEND_HOST_PORT` (default `5173`) and
`ATP_BACKEND_HOST_PORT` (default `8000`). On this machine the container stack
was validated on `5174` (frontend) and `8011` (backend) because port 8000 was
occupied by another application.

### Stop

```bash
# Container stack (run from the repo root)
docker compose down

# Local dev services: stop the uvicorn and Vite processes (Ctrl+C in their
# terminals, or stop the processes listening on 8010 / 5173).
```

Stopping is safe: the workspace (`backend/workspace/`) and Docker images
persist. Restart with `docker compose up -d` (with the desired host-port
environment variables), or run the local backend/frontend commands from the
README.

## 4. Research and publication status

- **Publication preparation:** complete in the local research workspace
  (`research-runs/`). It includes the finalized manuscript, venue analysis,
  EASE 2027 submission package, JSS journal draft/checklist, IEEE TSE
  assessment, and ICST next-cycle plan.
- **Submission:** **not submitted.** A venue/track has not been selected by the
  author; author metadata, declarations, and submission remain the author's
  decisions. The leading conference candidate's deadlines are in January 2027.
- **Public repository:** `research-runs/` is intentionally **not committed or
  pushed**. It contains the quarantined `FX-GUARD` fixture pack and
  double-anonymous publication drafts; uploading it would violate the artifact
  restriction and could break anonymous review.
- **Experiment plan:** the separate RQ1–RQ3 plan in
  [`docs/research/experiment-plan.md`](research/experiment-plan.md) has not been
  executed; H200 access is not confirmed. The publication study is separate
  from that plan and was executed on the local frozen corpus.

See [`docs/research/publication-handling.md`](research/publication-handling.md)
for the handling rules.

## 5. Known limitations and boundaries

- No authentication, authorization, or TLS; intended for a trusted local
  workstation/dev environment.
- Backend mounts the Docker socket, which is host-root-equivalent access.
- Local AI inference is optional and off by default (loopback Ollama sidecar).
- H200/DGX B200 integration is not implemented; local RTX 5060 partial offload
  was previously verified.
- Deterministic improvement requires concrete test-plan evidence; all-`None`
  inputs are refused to avoid fabricated tests.
- Deterministic repair covers supported operator/name patterns only; unsupported
  bugs (for example parity changes) end `blocked`.
- Evaluation mutation is blocked when the baseline test run has failing
  generated scaffolds.
- No production certification, independent security audit, or formal
  verification is claimed.

## 6. Documentation map

| Document | Purpose |
|---|---|
| [`README.md`](../README.md) | Quick start, status, tests, deployment |
| [`docs/architecture/architecture.md`](architecture/architecture.md) | Architecture and milestone capabilities |
| [`docs/architecture/ai-inference.md`](architecture/ai-inference.md) | Local AI inference (implemented, disabled by default) |
| [`docs/architecture/gpu-architecture.md`](architecture/gpu-architecture.md) | Local GPU status and future DGX/H200 plan |
| [`docs/deployment/deployment.md`](deployment/deployment.md) | Docker Compose deployment and host ports |
| [`docs/development/testing.md`](development/testing.md) | Test commands and current baselines |
| [`docs/release/CHANGELOG.md`](release/CHANGELOG.md) | Changes and verification history |
| [`docs/research/final-readiness-status.md`](research/final-readiness-status.md) | Consolidated readiness and research status |
| [`docs/research/publication-handling.md`](research/publication-handling.md) | Why publication artifacts stay local |

Older point-in-time reports (for example `f5-release-candidate-validation.md`,
`final-release-audit.md`, frontend redesign reports) remain in the repository
as historical evidence; where their counts or status differ from this file,
this file and `docs/research/final-readiness-status.md` are authoritative.
