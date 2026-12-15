# Frontend Colour Redesign Report

> **Historical snapshot.** Current platform status and verification counts: [Project Status](../PROJECT_STATUS.md) and [Final Readiness Status](../research/final-readiness-status.md).

## Chosen direction and rationale

**Bench paper**: a warm-paper light theme for the established run-ledger
identity (paper test logs, bench notebooks — subject-derived, not a
default). Rejected during review: cream+terracotta-serif (skill default
cluster; kept grotesk stacks instead), dark+acid, GitHub-dark retint.
Distinctiveness comes from paper-vs-ink contrast, the petrol interactive
accent, and dark instrument slabs for code — not from new hues for
semantics, which stay stable.

Base palette: paper `#F7F5EF`, surface `#FFFDF8`, field `#FFFFFF`, line
`#E3DED0` / strong `#D4CCB6`, ink `#1B2430`, bench teal `#0F766E`
(deep `#0B4F49`). Semantics keep their families at light-theme shades:
green `#047857`/`#065F46`, red `#B91C1C`/`#991B1B`, amber
`#92400E`, blue `#0369A1`. Previous palette: slate-950/900/800 surfaces
with 300-level text and translucent washes throughout.

## Semantic token mapping

Central tokens in `index.css` `@theme`: `paper, surface, field, line,
linestrong, ink, accent, accent-deep` (utilities `bg-paper`,
`text-ink`, `border-line`, …). Status meaning lives in tone maps
(`ui.tsx` Badge, `StageHistory`, `PipelineProgress`, `ResultsDigest`,
`ArtifactsOverview`) using light tints (`-50` backgrounds, `-200`
borders, `-800`-level text). Dark slabs deliberately kept for code
readouts (`CodeBlock`, diff panes, failing-test rows): instrument
contrast, full readability preserved.

## Files changed

`index.css`, `ui.tsx`, `Layout`, `DashboardPage`,
`ProjectWorkspacePage`, `PipelineStatus`, `PipelineProgress`,
`StageHistory`, `ResultsDigest`, `HypothesesPanel`, `ArtifactsTabs`,
`ArtifactsOverview`, `DiffView`, `CompletionPanel`, `ErrorPanel`,
`ProjectHeader`, `UploadProject`, `DecisionCard`,
`ArtifactsTabs.test` (2 class assertions). New: this report.
No backend, API, logic, or routing changes.

## Contrast / accessibility verification (computed, WCAG 2.2 AA)

18/18 pairs pass: ink/paper 14.4, secondary 9.5–6.9, tinted texts
6.8–7.6, white-on-action 4.6–10.4, accent 5.0, dots/markers 3.4–4.6
(≥3.0 graphics), code slabs 10.6–16.4. Two proactive fixes from the
table: faint `slate-500` text → `slate-600` on paper; amber markers →
`amber-700`. Text input uses a `slate-500` border (4.8:1); button
borders rely on fill+text redundancy (documented judgment).
Status never color-alone (text labels + shape markers kept);
focus ring teal 5.0:1; reduced-motion guard untouched; all aria/roles
preserved. Responsive verified by code inspection (stacking grids,
wrapping headers/dialogs, `overflow-x-auto` code, truncating flex rows)
at 360–1440 widths; no fixed-width overflow found.

## Test results

- Before: 28 files / 287 passed. After: **28 / 287 passed, 0 failed.**
- `tsc -b` clean; `vite build` succeeds (gitignored `dist/`).
- Two test assertions updated (`border-red-800/50`→`border-red-200`,
  `border-amber-700/50`→`border-amber-200`): tone-to-class mappings only;
  behavioral assertions (which rows get error/warn tones) preserved.
  No tests weakened or skipped.

## Screenshots

BLOCKED — no browser tooling in this environment. No screenshots taken;
no visual claim beyond code review. Before/after locations: run
`npm run dev` (backend on :8000) and visit `/` and `/projects/:id`.

## Known limitations

- Hairline ledger rules sit below 3:1 (standard practice; structural
  aids, duplicated by text labels).
- Dark code slabs retain their original slate text ratios (unchanged,
  verified passing).
- Palette change is untested against user color-vision diversity beyond
  computed ratios; shape+text redundancy is the mitigation.
- No dark/light toggle (none existed; out of scope).

## Reproduction

```
cd frontend && npm ci
npx vitest run      # 287 passed
npm run typecheck && npm run build
```

## Final Git state

Branch `main`, HEAD `fd8faa2`, nothing staged/committed/pushed. All
prior uncommitted work preserved; colour changes are exactly the files
above plus this report. Backend tree untouched by this task.
