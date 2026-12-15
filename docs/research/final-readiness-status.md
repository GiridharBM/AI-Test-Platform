# Final Readiness Status (Consolidated)

Status snapshot consolidated from separately recorded verification runs.

> **Important caveat:** the results below come from **separate runs at
> different times** (targeted hardening, frontend verification, deployment
> audit, Docker-live test run). They are **not a single simultaneous
> end-to-end test run**. Treat the sections as independently recorded
> evidence.
>
> This document does **not** claim that the repository has no defects. It
> records what was verified, what was found, and what remains open.
> The H200 is **not integrated**, and no research experiments have been
> completed.

---

## Recorded results (separate runs)

| Area | Recorded result | Kind |
|---|---|---|
| Phase 5G final review | **READY WITH CONCERNS**; no confirmed defects in the static review | Review finding |
| C1 + C2 targeted hardening | Reported implemented (recovery-message validation retry; repair journal schema-version rejection) | Changed in working tree (uncommitted) |
| Backend test suite after hardening | **1496 passed, 3 skipped, 2 deselected, 0 failed** | Test run |
| Frontend test suite | **312 passed, 0 failed, 0 skipped** | Test run |
| TypeScript check | Zero diagnostics (`tsc -b` exit 0) | Verification |
| Frontend production build | Successful (production bundle produced; `dist/` is gitignored) | Build run |
| Docker backend and frontend services | **Healthy** in the recorded deployment audit | Deployment audit |
| Health / readiness endpoints | HTTP 200 (`/health`, `/ready`, directly and via the frontend proxy) | Smoke check |
| Frontend-to-backend routing | Verified — including the intentional `from-path` exclusion returning 404 | Deployment audit |
| Docker-live tests | **2 passed** in the dedicated run (`test_live_second_execution_of_improved_artifacts`, `test_live_uploaded_folder_project_executes_user_behavioral_test`) | Test run |
| Git state at audit time | Branch `main` at `fd8faa2`, 71 modified + 48 untracked files, **nothing staged** | Observation |

Additional recorded evidence relevant to research planning (historical, not
re-run): GPU/inference verification notes (`docs/architecture/m17b-gpu-verification.md`)
and the evaluation documents (`m17d-evaluation.md`, `e1-evaluation.md`,
`e3-diagnosis-repair-evaluation.md`). The AI inference documentation
(`docs/architecture/ai-inference.md`) documents the implemented AI stages
(M17-B…E1), while its header and the GPU/B200 planning docs still carry
“PLANNED — NOT IMPLEMENTED” wording — a documentation inconsistency flagged
in the audit, not a functional claim.

---

## Remaining limitations and open items

### Known review items (not addressed in the C1/C2 hardening)

- **C3:** recovery-message wording (clarity/consistency of recovery guidance
  shown to users).
- **C4:** external-process TOCTOU — the pipeline documents and relies on a
  **single-process assumption** for workspace integrity; concurrent
  external modification of workspace files is not fully defended against.
- **C5:** journal file-set/candidate consistency hardening — cross-file
  consistency of repair journal bookkeeping is not yet fully validated.

### Deployment boundary

- **Docker socket access:** the backend mounts the Docker socket to run
  sandbox containers; this is **host-root-equivalent** access and must be
  treated as a documented trust boundary.
- **No authentication or TLS in the current alpha deployment:** the
  deployment target is a trusted local workstation/dev environment.
  Do not expose it to untrusted networks as-is.

### AI inference boundary

- **H200 access method remains unconfirmed.** No faculty/IT confirmation has
  been obtained; see `h200-integration-guide.md` section F.
- **AI provenance and per-call telemetry gaps:** model identity is recorded
  only for diagnosis findings; generated test files and repair candidates
  carry no model identifier; prompts, token counts, and per-call latency are
  not persisted by the application. See `experiment-plan.md` →
  “Reproducibility gaps”.
- The local privacy framing is **local-only** (loopback provider). Driving
  source snippets to any remote service requires a formal privacy revision
  and approval first.

### Test-suite routine configuration

- `pytest.ini` does **not** configure the two Docker-live tests to be
  deselected; no markers or deselection hooks exist for them.
- The two tests **can run when Docker is available** and **self-skip when
  Docker is unavailable** (Docker-readiness probe in `test_pipeline.py`).
- They were **explicitly deselected** in the particular recorded full-suite
  run that reported "2 deselected" — that run's backend numbers reflect
  that explicit choice.
- They **did pass in the dedicated run** recorded above. Treat the live
  results as a separately executed check, not part of the routine run.

---

## Recommended next steps

1. **Review the three research documents** (`h200-integration-guide.md`,
   `experiment-plan.md`, this file) and agree on their accuracy.
2. **Confirm H200 access with faculty/IT** — answer every question in the
   integration guide's section F before any technical work.
3. **Decide on an approved inference path** — Option 1 (tunnel, no code
   change, bare-metal only) versus Option 2 (remote provider adapter).
4. **Improve research reproducibility only where necessary** — e.g. record
   model identity/params in run records; do not build telemetry unless the
   experiment plan shows it is required.
5. **Run controlled experiments** per `experiment-plan.md` (RQ1/RQ2 locally
   first; RQ3 only after H200 access is confirmed).
6. **Prepare the final research analysis** from the archived run records.

---

## Scope guardrails

- This status consolidates reports; it does not re-execute them.
- Nothing in this document asserts that H200 integration, research
  experiments, or a full-suite simultaneous end-to-end verification have
  been completed.
- The working tree remains uncommitted; Git state is reported in the task's
  final verification and must be preserved.
