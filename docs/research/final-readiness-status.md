# Final Readiness Status (Consolidated)

Status snapshot: **2026-12-15**. This file is the research/readiness companion
to [`../PROJECT_STATUS.md`](../PROJECT_STATUS.md).

> **Important caveat:** the results below come from separately recorded runs
> (targeted hardening, frontend verification, deployment audit, Docker-live
> runs, and a real browser/Docker smoke test). They are not a single
> simultaneous end-to-end run. This document does not claim that the
> repository has no defects; it records what was verified and what remains
> open.

## Recorded results

| Area | Recorded result | Kind |
|---|---|---|
| Backend test suite (Docker ready) | **1760 passed, 0 failed, 0 skipped** (57 warnings) | Test run |
| Frontend test suite | **312 passed, 0 failed, 0 skipped** | Test run |
| TypeScript check | `tsc -b` clean | Verification |
| Frontend production build | `vite build` successful (bundle produced; `dist/` gitignored) | Build run |
| Docker Compose validation | `docker compose config -q` valid | Config check |
| Docker images | `backend`, `frontend`, `testrunner` built locally | Build |
| Docker Compose services | backend + frontend **healthy**; `/health` and `/ready` HTTP 200 | Deployment audit |
| Lighthouse | **100 accessibility / 100 best practices / 100 SEO** on dashboard and completed workspace | Browser audit |
| Real Docker/browser smoke test | buggy `subtract` uploaded through Dockerized frontend → repaired `+` → `-` → approved → **completed**; export ZIP downloaded | End-to-end test |
| Additional repair test | `multiply` repaired `+` → `*` → approved → **completed** | End-to-end test |
| Fail-closed repair test | `is_even` (`% 2 == 1`) blocked by repair: no deterministic parity candidate | End-to-end test |
| Evaluation test | `subtract`: coverage completed 40.0%, benchmark completed median 2.545 s, mutation blocked by failing scaffold baseline | Evaluation test |
| Git state | Branch `main` at `7a9ea3d`, synced with `origin/main`; tracked working tree clean; `research-runs/` untracked by design | Observation |

The backend run included the Docker-live tests because Docker was available.
The frontend checks and Docker build/real test were executed as separate
verification runs.

## Known limitations and open items

### Deployment boundary

- **Docker socket access:** the backend mounts the Docker socket to run
  sandbox containers; this is **host-root-equivalent** access and must be
  treated as a documented trust boundary.
- **No authentication or TLS in the current alpha deployment:** the deployment
  target is a trusted local workstation/dev environment. Do not expose it to
  untrusted networks as-is.
- **Host ports:** default `5173` (frontend) and `8000` (backend); override with
  `ATP_FRONTEND_HOST_PORT` / `ATP_BACKEND_HOST_PORT` when busy.

### Deterministic pipeline behavior

- Generated scaffolds remain `NotImplementedError` placeholders when the test
  plan lacks concrete input evidence; improvement refuses all-`None` calls and
  records `blocked` rather than fabricating tests.
- Tolerated incomplete scaffolds are never counted as passing. A pipeline can
  finish `completed` after a real behavioral repair while initial execution and
  re-test artifacts still show failures.
- Deterministic source repair covers supported operator/name patterns; other
  bugs (for example `is_even` parity) end `blocked` until a supported repair
  rule or a human edit exists.
- Mutation evaluation is blocked when the baseline test run has failing
  generated scaffolds.

### AI inference boundary

- Local AI inference is optional and **off by default**; the loopback Ollama
  sidecar is used only when configured.
- Local RTX 5060 partial offload was previously verified; **DGX B200/H200 is
  not integrated** and H200 access is unconfirmed.
- AI provenance and per-call telemetry gaps remain (model identity is recorded
  only for diagnosis findings; prompts, token counts, and per-call latency are
  not persisted by the application).
- Driving source snippets to a remote service requires a formal privacy
  revision and approval; external/cloud AI calls are not part of the current
  design.

## Research and publication status

- **Publication preparation is complete locally** in the untracked
  `research-runs/` workspace: finalized manuscript, venue research, EASE 2027
  package, JSS draft/checklist, IEEE TSE assessment, and ICST next-cycle plan.
- **No submission has been made.** Venue selection, author metadata,
  declarations, copyright/license choices, and registration remain author
  decisions. The leading conference candidate's deadlines are in January 2027.
- **The research artifacts are intentionally not in GitHub.** They contain the
  quarantined `FX-GUARD` fixture pack and double-anonymous publication drafts.
  See [`publication-handling.md`](publication-handling.md).
- **The separate RQ1–RQ3 experiment plan in `experiment-plan.md` has not been
  executed**; H200 access is not confirmed. The local publication study is
  distinct from that plan.

## Recommended next steps

1. Review the current status and decide whether any platform work is still
   required; stopped services can be restarted from the README.
2. For the publication: choose a venue/track, supply the missing author
   metadata and declarations, and authorize submission separately.
3. If larger GPU experiments are still intended, confirm H200/DGX access and
   execute the experiments in `experiment-plan.md`.
4. Optional platform hardening: authentication/TLS, stronger deterministic
   improvement/repair evidence handling, and H200 integration.

## Scope guardrails

- This status consolidates reports; it does not re-execute them.
- Nothing here asserts production certification, an independent security
  audit, H200 integration, or submission/publication of the manuscript.
- `research-runs/` must remain untracked until a sanitized, non-anonymous
  publication package is approved.
