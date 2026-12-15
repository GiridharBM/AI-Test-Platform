# Final Release Audit (read-only)

> **Historical snapshot.** Current platform status and verification counts: [Project Status](../PROJECT_STATUS.md) and [Final Readiness Status](../research/final-readiness-status.md).

Date (UTC): 2026-10-14. Mode: **read-only** — no commands other than
inspection were run, no tests were re-executed, nothing was modified
except creating this file as instructed. All results below are
cross-checks of existing reports and the working tree, not fresh
measurements.

## 1. Actual Git state

- Branch: `main`. HEAD: `fd8faa2c5a0b45b1e45d9f31be0400fd88870f5a`.
  Matches the reported value — not stale.
- Staging area: empty. No stash entries. No reset/clean/stash/revert/
  commit/push performed during this audit.
- Working tree: 75 status entries (38 modified tracked files, 37
  untracked paths), consistent with the F5 end state plus this report
  pending. F5 changes present and intact: `ai_testgen.py`
  (raise-constructor fix), both README count fixes, `test_f4`
  regression extension, `f4` + `f5` evaluation reports.

## 2. Documentation consistency

- Metric chain reconciles exactly across reports: F1 **1187/3** →
  F2 **1203/3** → F3 **1222/3** → F4/F5 **1241/3**; each delta equals
  the test files added that phase. READMEs (root + backend) state
  **1244 collected / 1241 passed / 3 skipped** — consistent.
- All eight `GENERATE_AI_MAX_*` knobs cited in F1–F4 docs exist in
  `app/core/config.py` with matching values (500/3/100/100/1000/
  2000/8000/9).
- E1–E4 reports present; E4 verdict (READY WITH DOCUMENTED
  LIMITATIONS) preserved as historical context for F5's identical
  verdict on broader evidence. No historical result was rewritten.
- Setup/testing docs give working commands (`uvicorn`, `pytest`,
  `vitest`, `tsc -b`, `vite build`).
- **One stale count found:** `docs/development/testing.md` still
  states "Frontend baseline: 26 files / 283 tests" vs the verified
  28 files / 293 tests. Low severity; reported, not changed (audit
  is read-only; fix belongs to a follow-up touch-up).

## 3. Claim support (without rerunning)

- F5's backend/frontend/build/pipeline/eval claims each trace to an
  in-repo artifact: suite Attendance via committed test files (counts
  reconcile), `f5_alleval`/`f4_after`-era JSON procedures documented
  with commands, m17 det/ai fixtures present in `scripts/m17_eval.py`.
- The F5-noted sequencing caveat (all-eval JSON predates the
  raise-constructor fix; f0 re-verified separately) is recorded in
  the F5 report itself — transparent, no action needed.

## 4. Limitations remain explicit

The F5 report explicitly carries: model-side generation errors,
zero spontaneous abstention (system withholding only), style-
dependent injection obedience with sandbox containment, validator +
sandbox as the boundary (not prompts), manual browser validation
BLOCKED, no production certification, H200 and multi-language
validation out of scope. Nothing was softened since F2–F4.

## 5. Secrets / artifacts / unintended changes

- Secret-pattern scan over README/`.env.example`/config: no keys,
  tokens, or passwords (one false-positive English word).
- No `dist/`, `*.pyc`, `.venv/`, or `node_modules` entries in git
  status; all covered by `.gitignore`. No generated artifacts
  pollute the tree. Nothing deleted.
- No unexpected modifications vs the F5 end state; frontend
  styling untouched throughout.

## 6. Unresolved risks

1. Model-behaviour ceilings (raises-invention, composition tracing,
   threshold intermittency, injection obedience variance) — contained,
   not fixed; every future model/version change re-opens them.
2. Manual browser validation never performed — sole BLOCKED item.
3. Run-to-run LLM variance (temperature-0 nondeterminism under
   partial offload) bounds how strongly any rate generalises.
4. `testing.md` stale frontend count (trivial follow-up).

## 7. Release readiness

**READY WITH DOCUMENTED LIMITATIONS** — concur with F5. Deterministic
platform fully verified; AI path evidence-backed with contained
residuals; security boundary (validator + sandbox + approval) intact
and unweakened; no release-blocking defect demonstrated in the tree
as it stands.

## 8. Exact next steps

1. Optional one-line follow-up: update `testing.md` "26 files /
   283 tests" → "28 files / 293 tests" (requires a normal edit
   session, not this audit).
2. Optional: single manual browser pass to clear the BLOCKED item.
3. Controlled release per E4/F5 terms; re-run `f2_eval --set all`
   after any model, prompt, or validator change.
4. Do not begin H200 integration or frontend redesign without a new
   phase brief.
