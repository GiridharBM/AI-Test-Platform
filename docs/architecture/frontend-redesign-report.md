# Frontend Redesign Report

> **Historical snapshot.** Current platform status and verification counts: [Project Status](../PROJECT_STATUS.md) and [Final Readiness Status](../research/final-readiness-status.md).

## Initial design assessment

A competent dark-slate dashboard (React 18, Vite 6, Tailwind v4, Router 6,
TanStack Query 5): 2 routes, 13 components, full loading/error/empty/retry
coverage, focus-trapped dialogs, roving-tabindex tabs. Visually generic —
identical rounded cards, slate-everywhere, uppercase micro-labels,
middle-dot metadata strings, no distinctive identity, no diff view for the
critical repair-review workflow.

## Skill usage confirmation

Anthropic `frontend-design` skill loaded (ID `frontend-design`) and followed
end to end: subject-grounding, two-pass plan→review→build, restraint rules
(no gradients, no glassmorphism, no purple AI branding, no fabricated data,
sentence case, motion discipline, Chanel's-mirror pass).

## Design direction and rationale

**Run ledger for a verification bench.** Subject-derived choices for
engineers supervising automated testing: a ruled, left-aligned ledger
instead of card soup; monospace as the machine's voice (IDs, paths, test
names, stages); numbered stepper (a true sequence, numbering justified);
gate diamonds for human decision points; filled-vs-outlined **provenance
marks** distinguishing measured deterministic evidence from unverified AI
hypotheses (shape differs as well as color); a side-by-side repair
**diff viewer** as the single memorable element. Palette deliberately
unchanged (dark slate + existing semantic colors — encoded in tests and
suited to long sessions); boldness spent on the stepper, diff viewer, and
provenance language only. Plan reviewed against the brief's banned list
before building; dropped a dotted-grid texture and a new accent hue in
review.

## Pages and components redesigned

- Shell (`Layout`): mono ATP mark, active-nav underline state, breadcrumb
  support, approval-invariant footer.
- Dashboard: project cards → ruled ledger rows (same text/behavior).
- Workspace: breadcrumb, decision-first ordering when a gate is open,
  ruled section titles.
- Stepper (`PipelineProgress`): vertical ruled timeline with state dots,
  gate-diamond row, sentence-case states; all aria-labels and note copy
  preserved verbatim.
- Results (`ResultsDigest`): provenance marks + legend on measured
  findings; new `HypothesesPanel` (model, confidence, source; "unverified"
  caption) rendered only from real `potential_bugs`.
- Repair review: new `DiffView` (file header, Before/After panes, line
  numbers, stacks on mobile) used for candidates and attempts; approval
  confirm dialog and workflow untouched.
- Upload: dropzone treatment, added true locality microcopy; contract
  and logic untouched. Decision card: gate-diamond heading marker only.

## Files changed

Modified (10): `index.css` (theme stacks, focus ring, reduced-motion
guard), `Layout`, `DashboardPage`, `ProjectWorkspacePage`,
`PipelineProgress`, `ResultsDigest`, `ArtifactsTabs` (DiffView wiring),
`DecisionCard`, `UploadProject`, `StageHistory` (2 copy separators).
New: `components/ui.tsx`, `components/DiffView.tsx`,
`components/HypothesesPanel.tsx`, tests for the latter two, this report.

## API/backend changes

**None.** Backend diff is byte-identical to the pre-redesign state (all
entries are prior M1–M17/E1–E4 work). No endpoint, schema, or behavior
touched; no backend tests re-run required. Two test-only copy adjustments
were deliberately *not* made (`M10 · Evaluation` note,
artifact-summary separators) because existing tests encode them.

## Accessibility and responsive checks

Code-verified (no browser tooling available — screenshots BLOCKED):
360/768/1280/1440 layouts — vertical stepper, stacking diff grid,
wrapping headers/dialogs, `overflow-x-auto` code panes, no fixed widths;
keyboard — native controls, preserved tablist/focus-trap/Escape, new
global `:focus-visible` ring; semantic headings/sections/regions kept;
form labels intact; icon buttons labeled; status never color-only
(text + shape markers); `prefers-reduced-motion` global guard; contrast
unchanged from the audited palette. Pre-existing a11y work preserved.

## Test results

- Before: 26 files / 283 passed. After: **28 files / 287 passed**
  (+DiffView, +HypothesesPanel). Two transient failures during the work
  (text-node splits from restructuring) were fixed by restoring exact
  text boundaries — **no test was weakened or skipped**.
- `tsc -b` clean; `vite build` succeeds (gitignored `dist/`).
- Backend suite not re-run (zero backend changes).

## User journeys (verified via MSW-backed tests, not by hand)

Upload → workspace → pipeline poll → gates (retest/repair/approve-reject
+ skips) → completion/export → artifacts/tabs → error/retry/empty
states: all covered by passing tests. Manual browser walkthrough:
**BLOCKED** (no browser tooling in this environment).

## Known limitations

- Palette kept (test-encoded + session-appropriate); visual change is
  structural/typographic rather than chromatic.
- Repair status timeline not added as a separate component — state text
  already distinguishes all seven states; a duplicate timeline risked
  inconsistency.
- No visual screenshots; verification is test + build + code review.

## Commands

```
cd frontend
npm ci
npx vitest run        # 287 passed
npm run typecheck
npm run build
npm run dev           # http://localhost:5173 (needs backend on :8000)
```

## Actual final Git state

Branch `main`, HEAD `fd8faa2`, nothing staged/committed/pushed. All
pre-existing uncommitted work preserved; frontend changes are exactly
the files listed above plus two new test files. Backend tree untouched
by this redesign.
