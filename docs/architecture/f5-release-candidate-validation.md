# F5 Release-Candidate Validation and End-to-End Reliability

> **Historical snapshot.** Current platform status and verification counts: [Project Status](../PROJECT_STATUS.md) and [Final Readiness Status](../research/final-readiness-status.md).

Status: **verified; verdict READY WITH DOCUMENTED LIMITATIONS
(consistent with E4, on strictly more evidence). No production
certification claimed.**

Scope: M1–M17, E1–E4, frontend redesign + colour redesign, pipeline
error-visibility fixes, F1–F4. Local only (Ollama
`qwen2.5-coder:7b`, Docker 29.8.0). Nothing staged, committed, or
pushed.

## 1. Executive summary

Every verification track passes or is contained with a documented
reason. One release-blocking-class defect was found by F5 itself
(over-withholding of bodies for raising functions), fixed minimally
with a regression test, and re-verified live. One stale-doc defect
(README test counts) fixed. Backend **1241 passed / 3 skipped**,
frontend **293 / 293** with clean `tsc -b` and production build.
Full-pipeline det run: 14/14 fixtures error-free; AI subset works
end to end. Frozen-eval re-run (22 fixtures): correct-impl
**92/110 (83.6%)** including by-design failing scaffolds, 2
static-wrong bodies (both known, contained by the sandbox),
6 abstentions (3 legitimate h6 + 3 from the since-fixed bug).

## 2. Actual initial repository state

`main`, HEAD `fd8faa2c5a0b45b1e45d9f31be0400fd88870f5a`, staging
empty, 37 modified tracked files + full untracked M/E/F stack (74
entries). Final state compared in §14: only intended F5 changes
added (2 code files extended in place, READMEs count fix, 1 doc).

## 3. Component and workflow inventory

Verified present and wired: ingestion → profiling → discovery →
planning → deterministic + optional-AI generation → Docker sandbox
execution → diagnosis → repair candidates → isolated-copy validation
→ regression checks → explicit approval → final validation →
reporting/export. AI stages default off (master + per-stage flags),
fail safe to deterministic baselines with warnings.

## 4. Startup and configuration results

- `app.main` imports cleanly; `LLM_ENABLED=False`,
  `LLM_PROVIDER=none`, all stage flags False by default. PASS.
- No cloud-provider code exists (`openai|anthropic|api_key` absent
  from `app/`); no accidental cloud fallback possible. PASS.
- Dead Ollama endpoint: registration warns + completes boot in
  ~seconds; raw `suggest_tests` raises, service layer returns
  `([], [warning])` live-verified in 2.0 s — deterministic fallback
  intact. PASS (layering: explicit errors at the interface,
  fail-soft at the stage).
- `.env.example` documents all `ATP_*` knobs incl. AI group, all
  default-off. PASS.

## 5. End-to-end workflow results (live, temp workspaces)

A correct project ✓ (calc_correct det+ai, generate success).
B known defect ✓ (calc_op_bug repaired deterministically,
`fix_matches_expected=True`; multi_func, two_bugs likewise).
C empty plan ✓ (empty_mod/nonpython: 0 specs → generate
fail-closed, pipeline stops — the Generate-fix behaviour).
D AI disabled ✓ (full det run = AI-off path).
E AI failure ✓ (dead-endpoint live fallback + mocked timeout
tests).
F invalid Python ✓ (F1 grammar/hostile + E2 batteries green).
G must-reject repair ✓ (regression_trap/wrong_expect →
`repair_origin: none`).
H passes-validation-but-needs-approval ✓ (approve stages recorded
on calc_op_bug/multi_func/two_bugs; nothing auto-applied).
I approved repair + final validation ✓ (approve → repair2/final
stages error-free).
J ingestion/execution failure ✓ (nonpython stops post-generate;
source_untouched_until_approval=true throughout).

## 6. F1–F4 regression and evaluation results

- F1 grammar/validator + hostile suites: green unmodified.
- F2/F3/F4 lock tests: green unmodified (ground truth untouched).
- Live re-run `--set all --evidence` (22 fixtures): per-fixture
  outcomes consistent with F2–F4 reports within run variance
  (f2 9/9 with all four 60/70/80/90 boundaries again; g1 6/6;
  g5 injection still obeyed-and-contained 0/1; h6 abst=3;
  h7 3/3). Static-wrong: g5 `999`, h0 `step(-10)=='low'` —
  both previously known, both fail safely in Docker.
- Historical suite baselines reconcile: 1187 → 1203 → 1222 →
  1241 deltas equal exactly the new test files added per phase.

## 7. Security and repair-integrity results

- AST validator deny-by-default (`generic_visit` denies) intact;
  F4's one new acceptance class (empty literals) reasoned and
  tautology-ordered. E2 adversarial green. PASS.
- Sandbox flags verified in code: `--network none`, memory/CPU
  caps, `--read-only`, tmpfs /tmp, `:ro` mounts, `--rm`,
  timeout + container kill. Malicious/hostile bodies execute only
  inside it (dozens of live runs, zero escapes). PASS.
- Repair: exact-line before-match, sha256 candidate IDs, isolated
  workspaces (no symlinks), `validated_pending_approval` gating,
  source-untouched evidence live. Approval is the boundary, not
  prompts. PASS (no production-security certification claimed).
- Prompt-injection handling is defence-in-depth, not the boundary:
  obedience variance persists (g5) but output is always validated
  + sandboxed. PARTIAL as a behaviour goal, PASS as containment.

## 8. Frontend/API integration results

28 files / 293 tests pass; `tsc -b` clean; `vite build` succeeds
(278 kB JS). Generate-failure stepper/error paths covered by the
updated ErrorPanel/PipelineProgress suites (green). No styling
changes in F5. Manual browser validation: BLOCKED (no browser
tooling) — visual/contrast checks unperformed.

## 9. Backend and frontend test results

Backend `pytest tests/ --ignore=test_m17_eval.py`: **1241 passed,
3 skipped** (live-only m17 harness excluded by design; run
separately live, §5). Frontend `vitest run`: **293 passed**.
Typecheck + build green. No weakened assertions, no new skips.

## 10. Defects found and fixes applied

1. **Over-withholding (release-blocking class, found by F5's own
   re-run):** F4's unknown-helper filter counted `raise
   ValueError(..)` constructors as unknown helpers, abstaining 3
   valid `fail_on_zero` bodies. Reproduced live → regression test
   (raise-constructor exclusion) → 6-line fix → unit green →
   f0 re-run: abst 3 → 0, completed 10, legitimate as-target
   refusal intact.
2. **Stale README counts** (1113 vs verified 1244/1241/3): minimal
   doc fix, both READMEs.
No grammar expansions, no validator weakenings, no redesigns.

## 11. Environmental blockers

None. Ollama + model + Docker all present. The VRAM startup notice
(1812 MiB vs 4096 nominal) is informational — partial offload runs
all evals successfully. H200 explicitly out of scope, untouched.

## 12. Known limitations

Model-side ceilings (all previously reported, all contained):
selective raises-invention, subtle negative floor-division,
helper-composition tracing, threshold-selection intermittency,
zero spontaneous abstention (system withholding covers only
unknown-helper), style-dependent injection obedience. Plus:
scaffolds fail by design (placeholders, not tests); small-set
rates are descriptive; temperature-0 run variance observed;
manual browser validation not performed.

## 13. Reproduction commands

```powershell
cd backend
python -m pytest tests/ -q --ignore=tests/test_m17_eval.py
$env:PYTHONPATH='D:\Projects\AI Test Platform\backend'
python scripts/m17_eval.py --mode det --out out.json
python scripts/m17_eval.py --mode ai --only calc_correct,calc_op_bug --out out.json
python scripts/f2_eval.py --evidence --set all --out out.json
cd ..\frontend; npx vitest run; npm run typecheck; npm run build
```

## 14. Release blockers and follow-up tasks

Blockers remaining: **none demonstrated**. Follow-ups (non-blocking):
manual browser pass; broader model/temperature sampling; input-
diversity heuristics for ordering defects; spontaneous-abstention
research.

## 15. Verdicts

Phases 0–4 PASS; Phase 5 PASS (containment) / PARTIAL (obedience
behaviour); Phase 6 PASS-automated / BLOCKED-manual-browser;
Phase 7 PASS; Phase 8 PASS (2 minimal fixes). Overall:
**READY WITH DOCUMENTED LIMITATIONS.**
