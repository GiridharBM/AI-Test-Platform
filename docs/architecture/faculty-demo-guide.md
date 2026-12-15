# Faculty Demonstration Guide (read-only preparation)

> **Historical snapshot.** Current platform status and verification counts: [Project Status](../PROJECT_STATUS.md).

Prepared from the actual repository at `main` / `fd8faa2` without
running, modifying, or installing anything. Project status: READY
WITH DOCUMENTED LIMITATIONS (see `final-release-audit.md`).

## 1. Prerequisites

- Windows + Python 3.14 + Node 24 (the verified environment).
- Docker Desktop running (sandbox execution requires it).
- Repo checkout with `backend/.venv` and `frontend/node_modules`
  already installed (as in this checkout).
- Optional: local Ollama with `qwen2.5-coder:7b` for the AI-assisted
  segment; the entire deterministic path works without it.

## 2. Exact startup commands

Backend (from `backend/`, venv activated —
`python -m venv .venv` + `pip install -r requirements-dev.txt` per
`docs/development/setup.md` for a fresh machine):

```powershell
uvicorn app.main:app --reload
```

Frontend (from `frontend/`):

```powershell
npm run dev
```

Health checks: `GET http://localhost:8000/health`,
`GET http://localhost:8000/ready`; UI at `http://localhost:5173`
(all per `setup.md`). Routes: `/` (dashboard),
`/projects/:id` (workspace) — verified in `frontend/src/App.tsx`.

Configuration (from `.env.example`; backend reads `ATP_*` env vars
directly, no `.env` loading):

- Deterministic/AI-disabled (default — nothing to set):
  `ATP_LLM_ENABLED` unset/false. All AI stages stay off; every
  stage falls back to its deterministic baseline.
- Optional local inference:
  `ollama serve`, `ollama pull qwen2.5-coder:7b`,
  `set ATP_LLM_ENABLED=true` (+ `ATP_LLM_ENABLE_GENERATE=true`
  for the generation segment).

Shutdown: stop each server with Ctrl+C in its terminal (no stop
scripts ship with the repo; this is standard process interruption).

## 3. Demonstration sequence (all steps exist in the product)

Sample project (matches the verified `calc_op_bug` evaluation
fixture — deterministic repair proven end to end):

`calc.py`: `def add(a, b): return a - b`
`tests/test_calc.py`: `from calc import add` /
`assert add(1, 2) == 3`

1. **Import** — dashboard → create project → `POST /upload`
   (or `POST /from-path`). Show the project appearing in
   `GET ""` project list.
2. **Source analysis** — run profile → discover → plan
   (`POST /{id}/profile|discover|plan`); show the code map
   (function `add`, args, line ranges) and the risk-prioritised
   test plan.
3. **Generate tests** — `POST /{id}/generate` with AI off:
   deterministic scaffolds. Optionally re-run with
   `ATP_LLM_ENABLE_GENERATE=true`: model-suggested bodies appear
   as separate `test_ai_*.py` files (validator + sandbox still
   apply — see faculty Q&A).
4. **Execute in sandbox** — `POST /{id}/execute`; show the failing
   `assert add(1, 2) == 3` against `a - b`, run inside the
   `--network none`, read-only Docker sandbox.
5. **Inspect failure** — `POST /{id}/diagnose` findings +
   `GET /{id}/results` digest.
6. **Repair proposal + validation** — `POST /{id}/repair`:
   candidate `return a - b` → `return a + b`, validated in an
   isolated copy (source untouched — show the untouched source).
7. **Approval** — `POST /{id}/pipeline/approve` vs `.../reject`:
   nothing applies without explicit approval; demonstrate both
   states if time permits.
8. **Final results + export** — post-approval retest, then
   `GET /{id}/export` (ZIP download) and results digest.

Expected observables are taken from the F5 live runs: det repair
of `calc_op_bug` with `fix_matches_expected=True`; empty-plan
projects stop cleanly at generate (fail-closed, not mislabelled).

## 4. Troubleshooting

- Docker down → execution reports unavailable with a clear warning;
  deterministic stages still run (verified pattern).
- Ollama down with AI flags on → `AI test suggestion unavailable:
  ...` warnings; pipeline continues deterministically (live-verified).
- Port clashes → `ATP_BACKEND_HOST`/`ATP_BACKEND_PORT`.
- No secrets exist in this stack (no cloud provider code); nothing
  to redact from logs.

## 5. Faculty questions — accurate answers

- *What problem does it solve?* Turning an unknown Python project
  into analysed, tested, and safely repaired code with every AI
  step validated, sandboxed, and human-approved.
- *Deterministic vs AI path?* Deterministic scaffolds/analysis
  always run; AI (local Ollama only, default off) proposes specs,
  bodies, diagnoses, and fixes that must survive AST validation,
  sandbox execution, and explicit approval.
- *How are generated tests validated?* Deny-by-default AST
  allowlist (grammar caps, concrete-oracle rule, evidence labels),
  renderer syntax gate, Docker execution; raw model text is never
  written or run.
- *Repair safety?* Exact-line before-match, isolated-copy
  validation, regression checks, `validated_pending_approval`
  gating, source-integrity evidence before approval.
- *What do 92/110 and 1241/3 mean?* Small-set descriptive rates:
  92 of 110 rendered AI tests passed correct implementations;
  1241 unit tests pass. They evidence containment and process,
  not general reliability or production certification.
- *Known limits?* Model oracle errors persist intermittently
  (contained by sandbox); no spontaneous abstention (system
  withholding covers unknown helpers); injection obedience is
  style-dependent (always contained); manual browser validation
  not performed; H200/multi-language out of scope.

## 6. Known limitations / cleanup

As §5 plus: temperature-0 run variance under partial GPU offload;
scaffolds fail by design (placeholders). Cleanup: stop both
servers (Ctrl+C); delete any demo workspaces under
`backend/workspace/` only if they are yours — never touch other
projects. No repo changes result from the demo itself.
