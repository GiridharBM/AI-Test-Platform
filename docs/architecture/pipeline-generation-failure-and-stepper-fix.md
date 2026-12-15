# Pipeline Generate Failure — Root Cause, Error Visibility, Stepper Fix

## Initial Git state

Branch `main`, HEAD `fd8faa2`, 18 modified + prior untracked files (all
M1–M17/E1–E4/frontend work), nothing staged. User logs unavailable, so
all findings below come from repository code plus the local workspace.

## Root cause, with evidence — PASS

The user's message comes verbatim from `pipeline.py::_stop_from_status`
(`f"{stage} failed."`), the pipeline-level summary. The stage-level
record carries the specific reason; the user's own workspace proves it:

- 3 projects show `generate failed.` with stage reason *"Test generation
  produced no executable test files (empty test plan); …"* (retried up
  to 7× via Resume — same outcome every time, as designed).
- Their artifacts show **0 plan specs despite 2 testable targets**:
  the planner skips targets with ≥2 mapped tests, so well-tested
  projects yield empty plans and generation fails closed **by design**
  (pinned by `test_generate_empty_result_fails_closed`).
- Ruled out with evidence: AI path (provably cannot fail the stage —
  double-wrapped fallback, plus flags default off with no env overrides
  set); config; sandbox (generate never touches Docker); crashes on
  ordinary inputs (empty/normal/class-only/long-name/duplicate-basename
  fixtures all behave per contract).
- Related findings, not causes: a stale `IMPROVE_BLOCKED` NameError in
  two September workspaces predates the orchestrator file itself
  (created Sept 12, runs Sept 11 — uncommitted-draft artifact, already
  fixed in-tree); a `retest failed` record is a legitimate missing-
  prerequisite message; execute-stage errors are environmental.

No backend behavior change: the fail-closed design is intentional,
tested, and correct. Fixing the *complaint* (opaque "generate failed.")
is a visibility task, done below.

## Whether the original failure was reproduced — PASS

Live through the real HTTP stack (temporary backend on :8124, isolated
notes-only fixture, temp project deleted afterwards): upload →
auto-pipeline → profile/discover/plan success → generate failed with
pipeline reason `"generate failed."` and the specific stage reason.
Later stages correctly absent (never falsely completed).

## Files changed and why

- `frontend/src/components/ErrorPanel.tsx` — failed terminal states now
  show a "Failed stage: {label}" block with the stage record's reason
  (deduped when identical to the pipeline reason). Same backend strings
  already shown in Stage History: no new exposure class, no API change.
- `frontend/src/components/PipelineProgress.tsx` — failed/blocked/etc.
  stages now render from an optional `stageStatuses` prop (backward
  compatible); labels fixed from `text-slate-200` (1.13:1, effectively
  invisible — the reported faintness) to ink/slate-700 (14.4/9.5:1).
- `frontend/src/pages/ProjectWorkspacePage.tsx` — passes stage history
  into the stepper.
- `frontend/src/test/components/ErrorPanel.test.tsx` (+3),
  `PipelineProgress.test.tsx` (+3) — new behavior covered.
- `backend/tests/test_ai_testgen.py` (+1) — empty plan fails closed
  identically with AI enabled (locks the AI-innocence finding).

## Regression tests added

Backend: empty-plan-with-AI-on fail-closed. Frontend: failed-stage
block with/without/absent reason; stepper failed + blocked states and
the label-readability lock. One pre-existing test needed a
getAllByText adjustment (duplicate string now correctly shown twice);
one assertion strengthened. Nothing weakened or skipped.

## Backend test results

Relevant suites pass; full backend suite: **1111 passed, 3 skipped
(environmental), 0 failed** (baseline 1110/3 + 1 new).

## Frontend results

**293 passed** (287 + 6 new), `tsc -b` clean, `vite build` succeeds.
No backend files modified by the UI work.

## Before/after error reporting

Before: failed pipeline showed only "generate failed." (specific reason
one scroll away in Stage History). After: the error panel leads with
"Failed stage: Generate" plus the stage's own explanation, falling back
to the generic message when no detail exists. Same strings, no new
endpoints, no secrets/paths beyond what Stage History already renders.

## Stepper readability changes

Labels 1.13:1 → 14.4 (done/active) and 9.5 (pending); failed pill 7.6
with red marker; blocked-family states amber with true status words;
numbers stay secondary mono; failed stages no longer masquerade as
pending. Gate diamond, order, wrapping, focus, and reduced-motion
behavior unchanged.

## Manual validation

API-level reproduction performed live (above); temp project removed.
Browser walkthrough BLOCKED (no browser tooling) — journeys covered by
MSW-backed tests instead. The user's original projects were never
resumed or modified.

## Remaining limitations

- Well-tested projects (all targets ≥2 mapped tests) always fail
  generate by design; remediation is operator guidance (use standalone
  execute/diagnose for tested code), not code.
- Duplicate-basename projects (`a/calc.py` + `b/calc.py`) silently
  overwrite `test_calc.py` — observed, out of scope, flagged follow-up.
- Exception-derived stage reasons can embed host paths (pre-existing
  verbatim-rendering precedent); sanitizing them would change API
  strings — follow-up, not done here.
- Screenshots unavailable (no browser tooling).

## Final Git state

Branch `main`, HEAD `fd8faa2`, nothing staged/committed/pushed. Prior
work preserved; this task touched 3 frontend components, 1 page,
3 frontend test files, 1 backend test file, plus this report.
