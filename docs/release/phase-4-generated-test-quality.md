# Phase 4 — Generated-Test Quality and Acceptance Semantics

Status: **COMPLETE**
Date: 2026-10-17
Branch: `main` @ `fd8faa2` — no commits, pushes, resets, or clean/stash operations were performed.

## 1. Summary

Phase 4 makes generated-test failures honest. Before this phase, a pipeline run whose
final validation still contained failing generated tests could end with
`all_tests_passed: true` and `stopping_reason: ""` once the failures were deemed
"not actionable", and the results digest collapsed all failures into a single
`failed` count with no indication of what failed or why.

Phase 4 closes that gap with four coordinated changes:

- **4A — Test classification.** A new fail-closed classifier distinguishes
  `behavioral`, `incomplete_scaffold`, and `non_behavioral` tests from host
  source (AST only, no execution), and records the classification per test
  function on the execution result.
- **4B — Acceptance safety.** The pipeline may complete with remaining failures
  only when *every* remaining failure is a tolerated `incomplete_scaffold`
  failure. Tolerated failures are persisted in pipeline state, surfaced in the
  status response, and marked with `stopping_reason: "tolerated_incomplete_tests"`.
  Anything unknown or behavioral remains actionable — no silent successful
  completion.
- **4C — Reporting and counters.** Result digests count classified failures
  separately, report tolerated failures explicitly, and the verdict gate now
  fails only on `behavioral + user-authored` failures; tolerated-only runs pass
  **with an explicit warning that those tests are not counted as passing**.
- **4D — M8 None-only guard.** The improvement agent no longer fabricates
  argument calls from `None`-only placeholder evidence.

## 2. Motivating evidence (read-only run, workspace `8164761580e74e72b33669f1526fd3fb`)

- Final validation: 54 tests across 11 files — 34 passed, 20 failed.
- The 20 failures decomposed into 7 M8 smoke `test_main_*` mains failing on
  `None`-literal TypeErrors and 13 `raise NotImplementedError("Edge case: None value")`
  placeholders.
- `pipeline.json` recorded `all_tests_passed: true`, `stopping_reason: ""`
  while 20 generated tests were still red. This is the exact dishonesty the
  phase removes.

The workspace was inspected only; it was not modified or re-executed.

## 3. Files changed

### Backend

| File | Change |
| --- | --- |
| `backend/app/services/test_classification.py` | **New.** AST classifier: `classify_test_files`, `classify_source`, `_classify_function`. |
| `backend/app/models/execution.py` | `TestExecutionResult.test_kinds: dict[str, str]` (additive, no schema bump). |
| `backend/app/execution/runner.py` | Classifies host `generated_test_dir` after the run and persists `test_kinds` on the main success-path result. |
| `backend/app/models/pipeline.py` | Pipeline state gains `tolerated_test_failures: list[str]`. |
| `backend/app/services/pipeline.py` | Replaced `_actionable_remaining_failures` with `_split_final_validation_failures` (+ `_final_validation_test_kinds`); approval branch and `_route_after_approval(state, remaining, tolerated=None)` updated. |
| `backend/app/models/results.py` | `DigestTestCounts` gains `failed_behavioral`, `failed_incomplete_scaffold`, `failed_non_behavioral`, `collection_errors`, `user_authored_failed`; `ResultsDigest` gains `tolerated_failures`. |
| `backend/app/services/results.py` | `_effective_execution` (final-validation execution used once when repair was applied, passed, and its execution parses), `_classify_failure`, `_apply_classification`; verdict gate now `failed_behavioral + user_authored_failed`. |
| `backend/app/services/improvement.py` | `_param_values` refuses `None`-only literal evidence sets. |

### Backend tests

| File | Change |
| --- | --- |
| `backend/tests/test_test_classification.py` | **New** — 13 tests: markers, smoke mains, docstring/raise scaffolds, `pytest.raises`, worst-kind-wins, fail-closed unknown shapes, malformed sources, `user_test_*`/`conftest.py` skips, exact/base-name lookup. |
| `backend/tests/test_pipeline.py` | `TestActionableRemaining` replaced by `TestToleratedFailures` (9 tests: split tolerant/actionable/parametrized/user-authored/mixed/unknown; tolerated-only completion with `stopping_reason`; tolerated failures remain visible). |
| `backend/tests/test_results_api.py` | `_write_repair(..., fv_execution=...)`, new `_execution_with` helper, 4 new tests (classified counts precedence + tolerated visibility; behavioral failure → `FAILED`; user-authored never tolerated; unclassified failures default to behavioral). |
| `backend/tests/test_improvement_api.py` | New `_COUNT_FAILING_OUT` and `None`-only evidence test; scaffold flow now uses `increment(count)` → `increment(0)`. |
| `backend/tests/test_improvement.py` | `_plan_for_add_zero` / `_plan_for_add_case` helpers; 10 success-path tests retargeted to zero-value plans; new `test_none_only_evidence_refuses_fabricated_call`. |
| `backend/tests/test_execution.py` | New `test_test_kinds_classified_from_host_sources`. |

### Frontend

| File | Change |
| --- | --- |
| `frontend/src/api/types.ts` | `PipelineState.tolerated_test_failures?`; classified optional fields on `DigestTestCounts`; `ResultsDigest.tolerated_failures?`. |
| `frontend/src/components/PipelineStatus.tsx` | Amber "Tolerated failing tests (not counted as passing)" list when the state carries tolerated failures. |
| `frontend/src/components/ResultsDigest.tsx` | Classified failure-count row (behavioral / incomplete scaffolds / non-behavioral, user-authored and collection errors when non-zero) and a tolerated-failures block. |
| `frontend/src/test/mocks/handlers.ts` | Fixtures carry the new fields (`pipelineFixture`, `resultsDigestFixture`). |
| `frontend/src/test/components/PipelineStatus.test.tsx`, `ResultsDigest.test.tsx` | 3 new tests; all existing tests updated. |

## 4. Classifier rules (4A)

Kinds: `behavioral` (worst), `incomplete_scaffold`, `non_behavioral`.

- A function is `incomplete_scaffold` when its body (or generated docstring)
  matches the scaffold markers (`"Scaffold generated by AI Test Platform"`) or
  its only failing construct is a marker raise (`raise NotImplementedError("Edge case: …")`).
- A function is `non_behavioral` when it is a smoke main (unittest runner body)
  with no behavioral statements.
- Everything else is `behavioral`. Unknown, unparseable, or ambiguous shapes
  fall back to `behavioral` — **fail closed**.
- Worst kind wins per file (`behavioral` > `incomplete_scaffold` > `non_behavioral`),
  so a file mixing a real test with a scaffold is treated as behavioral.
- `user_test_*.py` files and `conftest.py` are skipped: user-authored tests are
  never tolerated.
- Kind lookup: exact test name first, then the base name before any `[`
  (parametrized tests inherit their base function's kind).

`test_kinds` is additive on `TestExecutionResult` and populated only on the
post-run result; timeout/unavailable paths leave it empty (nothing is eligible
for tolerance there — see limitations).

## 5. Acceptance semantics: before → after (4B)

| Scenario | Before | After |
| --- | --- | --- |
| Any remaining final-validation failures | Could be "not actionable" → `all_tests_passed: true`, `stopping_reason: ""` | Actionable failures (behavioral, user-authored, unknown) keep the existing retry/repair-limits/inconclusive paths. |
| All remaining failures are `incomplete_scaffold` | Same silent success as above | Pipeline completes, `all_tests_passed: false`, `stopping_reason: "tolerated_incomplete_tests"`, `tolerated_test_failures` persisted in state and returned in the status response. |
| Nothing remaining | Success | Success (unchanged). |

Tolerated failures are visible state, never silence: they appear in pipeline
status, and the digest labels them "not counted as passing".

## 6. Counter and verdict semantics (4C)

- When a repair was applied, passed, and its final-validation execution parses,
  digest counters, diagnosis, and classification are all built from that
  effective execution — so re-run repair rounds cannot inherit stale counts.
- Counters: `failed_behavioral`, `failed_incomplete_scaffold`,
  `failed_non_behavioral`, `collection_errors`, `user_authored_failed`.
- Verdict gate: `FAILED` only when `failed_behavioral + user_authored_failed > 0`.
  Tolerated-only failures yield a `passed` verdict with the warning that
  tolerated failures are not counted as passing.
- `tolerated_failures` is capped at 100 entries in the digest (bounded payload).

## 7. M8 None-only guard (4D)

`improvement._param_values` now returns no values when the only evidence is a
`None`-literal set (`values` non-empty and all `== "None"`), so the improver
refuses to fabricate an argument call from placeholder evidence. Zero-argument
functions and mixed evidence (e.g. `["None", "0"]`) keep the previous behavior.
This was driven by real planner evidence: generic parameters (`a`, `b`) yield
case type "none", while numeric-named parameters (`count`, …) receive a "Zero"
boundary and remain improvable.

## 8. Verification (exact commands and results)

Backend, from `D:\Projects\AI Test Platform\backend`:

```
& ".venv\Scripts\python.exe" -m pytest -q
1401 passed, 3 skipped, 52 warnings in 130.30s (0:02:10)
```

(Focused: `tests/test_test_classification.py` + the five touched suite files
collect 223 tests, all included in the green run above.)

Frontend, from `D:\Projects\AI Test Platform\frontend`:

```
npx vitest run
Test Files  28 passed (28)
     Tests  312 passed (312)

npx tsc -b        # clean
npm run build     # ✓ built in 1.61s — dist/assets/index-DtPJcuoX.js 283.38 kB (gzip 83.08 kB)
```

## 9. Known limitations

- Classification is syntactic (AST + markers), not semantic. A cleverly-written
  non-behavioral test with no markers counts as `behavioral` — by design
  (fail closed), but it means tolerance is conservative.
- `test_kinds` is absent from timeout/unavailable execution results; tolerance
  therefore never applies when the run did not parse, and such failures stay
  actionable.
- The tolerated list in the digest is capped at 100 names; pipeline state keeps
  the full list.
- The evidence run from section 2 was not re-executed end-to-end (read-only
  evidence, per task rules); classification behavior is covered by the new
  unit and API tests instead.
- AI/provider features remain disabled by default (`REPAIR_AI_ENABLED`,
  `LLM_ENABLED`, `DIAGNOSIS_AI_ENABLED` unset/false); no AI behavior changed.

## 10. Release state confirmation

- `git branch --show-current` → `main`; HEAD `fd8faa2 docs: reorganize project documentation for M16 and M17`.
- Working tree: 108 entries — 62 modified, 46 untracked; `git diff --cached` is
  empty (staged: 0). Nothing committed or pushed.
- Pre-existing `backend/tests/test_upload.py:192` EOF blank-line nit was left
  untouched, as required.
- MarketFlow workspaces and the evidence workspace were not modified; no full
  MarketFlow integration re-run was performed.
