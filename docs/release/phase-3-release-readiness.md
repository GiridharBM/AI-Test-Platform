# Phase 3 — Final Verification and Release Readiness

- **Verification date:** 2026-10-17 (local, IST)
- **Git branch:** `main`
- **Starting HEAD:** `fd8faa2 docs: reorganize project documentation for M16 and M17`
- **Working tree:** 54 pre-existing modified tracked files + 43 pre-existing untracked entries (full inventory in §M). No commits, staging, resets, cleans, or stashes were performed at any point.
- **Scope:** full backend suite, frontend suite, TypeScript validation, production build, repair-engine safety audit, read-only MarketFlow integration evidence audit, and this consolidated report.

This is the Phase-3 consolidated verification report. It does not replace the per-milestone reports in `docs/architecture/` (e.g. `e4-release-readiness.md`, `f5-release-candidate-validation.md`); it records the verification results for the MarketFlow integration + repair-engine milestone.

---

## A. Verification scope

1. Backend: full pytest suite + focused repair tests + guarded-helper regression, from `D:\Projects\AI Test Platform\backend` using `.\.venv\Scripts\python.exe`.
2. Frontend: Vitest suite, `npx tsc -b`, `npm run build`, plus five RepairDetail history-message behaviour cases.
3. Repair safety audit of the actual code paths (generation, validation, batch, approval, atomic writes, limits, AI defaults).
4. Read-only audit of the latest successful MarketFlow run resolved from local evidence (not memory).
5. Documentation: this report only.

## B. Verification date

2026-10-17.

## C. Git branch and starting HEAD

- Branch: `main`
- HEAD: `fd8faa2` — "docs: reorganize project documentation for M16 and M17"
- `git diff --check` reports one pre-existing whitespace nit: `backend/tests/test_upload.py:192: new blank line at EOF.` (pre-existing user change; deliberately not touched).

## D. Backend test results

| Command (workdir `backend`) | Result | Exit |
|---|---|---|
| `.\.venv\Scripts\python.exe -m pytest -q` | **1379 passed, 3 skipped**, 52 warnings, 130.43 s | 0 |
| `.\.venv\Scripts\python.exe -m pytest tests/test_repair.py -q` | **110 passed**, 7 warnings, 3.81 s | 0 |
| `.\.venv\Scripts\python.exe -m pytest "tests/test_repair.py::TestWrappedArithmeticCandidates::test_guarded_helper_still_resolved" -v` | **1 passed**, 0.25 s | 0 |

- Previous full-suite baseline was 1378 passed / 3 skipped; the +1 is the new guarded-helper regression test. No failures, no errors. Skipped tests are the 3 pre-existing environment-conditional skips (unchanged from baseline).
- The 3 skipped tests are benign (environment-gated); they are not repair-related.

## E. Frontend test results

| Command (workdir `frontend`) | Result | Exit |
|---|---|---|
| `npm test -- --run` (Vitest 3, `vitest --run`) | **28 test files / 309 tests passed**, 69.72 s | 0 |

Only React Router v6 future-flag deprecation warnings were emitted (non-blocking).

**RepairDetail history-message checks** (`frontend/src/components/ArtifactsTabs.tsx:643-650`; tests in `frontend/src/test/components/ArtifactsTabs.test.tsx`):

| Case | Evidence | Result |
|---|---|---|
| `pipeline.repairs_applied > 0` and current repair artifact **not** applied | test at `ArtifactsTabs.test.tsx:378` (blocked artifact, `repairs_applied: 1`) | "1 repair applied — see Stage History…" shown |
| count is 1 | same test (`:378`) | singular wording confirmed |
| count greater than 1 | test at `:395` (`repairs_applied: 3`) | "3 repairs applied — see Stage History…" shown |
| pipeline absent | test at `:441` (`appliedRepairs = pipeline?.repairs_applied ?? 0` → 0) | history line omitted; renders safely |
| no repairs applied | test at `:412` (`repairs_applied: 0`) | history line omitted |

Existing artifact rendering is intact: applied-repair wording kept (`:425`), batch section rendering kept (`:330` / `:359`). All 309 tests passed; no frontend code was modified.

## F. TypeScript and production-build results

| Command | Result | Exit |
|---|---|---|
| `npx tsc -b` | clean (only npm notice noise on stderr) | 0 |
| `npm run build` (`tsc -b && vite build`) | vite 6.4.3 — 106 modules transformed, built in 1.51 s | 0 |

Build output: `dist/index.html` 0.40 kB (gzip 0.27), `dist/assets/index-*.css` 19.34 kB (gzip 4.80), `dist/assets/index-*.js` 282.02 kB (gzip 82.83). `frontend/dist` is a git-ignored build directory.

## G. Repair-engine capabilities verified

Deterministic generators (all evidence-driven, fail-closed):

- **Comparator boundary** — `_candidates_comparator` (`backend/app/services/repair.py:921`).
- **Guarded-constant threshold** — `_candidates_guarded_constants` (`repair.py:1102`).
- **Wrapped arithmetic** — `_candidates_wrapped_arithmetic` (`repair.py:1324`) with single-level helper resolution `_helper_call_value` (`repair.py:1260`).

Latest change (guarded-helper fix): `_helper_call_value` now skips raise-only guards via the existing `_is_raise_guard` predicate (`repair.py:1292-1293`), matching the sibling shape parsers `_compare_return_shape` and `_rounded_shape`. The change **only broadens the permitted helper shape**: helper bodies of the form *raise-only guards + a single `return A op B` or `return round(A op B, <int>)` over their own parameters*. Any other statement still makes the helper unresolvable (fail-closed). Regression test `test_guarded_helper_still_resolved` mirrors the real `discount_amount` guarded shape.

End-to-end machinery verified in code (current line refs):

- Generation entry + ambiguity refusal: `repair_from_artifacts` (`repair.py:1911`).
- Single-line before-match splice with exact stripped-content equality: `_apply_candidate_to_text` (`repair.py:1457`).
- Isolated workspace per candidate + sandboxed execution: `_RepairWorkspace` (`repair.py:1487`), `_validated_exec` (`repair.py:1534`).
- Target-transition proof: `_has_target_transition` (`repair.py:1697`); regression detection: `_find_regressions` (`repair.py:1719`); per-candidate validation: `_validate_one_candidate` (`repair.py:1733`).
- Combined batch gate: `validate_repair_batch` (`repair.py:2198`) — overlapping source edits refused; members validated individually **and** as one batch unit.
- Explicit approval before application: `approve_repair` (`repair.py:2586`); atomic source writes: `_atomic_write` (`repair.py:2580`, temp + `os.replace`); final validation runs before completion.
- Fail-closed behaviour when evidence or validation is unavailable (no candidate invented; run blocks instead).

Limits and defaults unchanged (see §I, §L).

## H. MarketFlow integration evidence (read-only audit)

**Resolved run (from local evidence, not memory):** `backend/workspace/8164761580e74e72b33669f1526fd3fb` — the only workspace whose `pipeline.json` shows `overall_status=completed`; created `2026-10-17T08:17:11Z`, final update `2026-10-17T08:18:43Z` (post-fix run, driven through the real pipeline API with gates).

**Source states (final, repaired in place by the pipeline):**

| File | Line | Final content |
|---|---|---|
| `source/catalog.py` | 8 | `return unit_price * quantity` |
| `source/inventory.py` | 7 | `return available >= requested` |
| `source/shipping.py` | 10 | `if subtotal >= FREE_SHIPPING_THRESHOLD:` |
| `source/promotions.py` | 13 | `return round(subtotal - amount, 2)` |

**Pipeline state:** `current_stage=completed`, `overall_status=completed`, `repairs_applied=2`, `current_repair_round=2/3` (`maximum_repair_rounds=3`), `all_tests_passed=true`, `stopping_reason` empty.

**Repair-round evidence:**

- Round 1 (`repair:success` 08:17:45Z → `approve:approved` 08:18:03Z): **batch of 3 candidates validated together** (`ae1cf53833fb2b09`, `65b94981088df86e`, `d211db4b90c11e5a`) — "no member interactions, no regressions" — approved and applied as one unit; final validation passed.
- Round 2 (`retest` 08:18:16Z: 3 tests still failing → `repair:success` 08:18:25Z → `approve:approved` 08:18:38Z): candidate `2f7c7f33726d6301`, `promotions.py` `L13`, operation `replace_wrapped_op_+_with_-`, confidence 0.70, target `apply_discount` — **validated in attempt 1 (target failure resolved, no regressions)**; approved and applied; final validation passed → pipeline completed.

**Final-validation execution artifact** (`repair.json.final_validation.status=passed`): 54 test functions collected across 11 files → **34 passed / 20 failed**; reason: "Final validation passed against applied source: target behavioural failure resolved and no regressions introduced (20 pre-existing failure(s) tolerated)."

**Result distinctions (explicit):**

- **All tests passed: NO.** The execution artifact shows 20 remaining failures.
- **Platform acceptance criteria: PASSED** — `all_tests_passed=true` is the platform's acceptance predicate (target transitions proven + no regressions + pre-existing failures tolerated). It does not mean every test in the sandbox passed.
- **Original contract tests: PASSED** — every `user_test_*_contract.py` test passed (catalog 7, inventory 7, orders 3, promotions 6, shipping 6, taxes 4 = **33 tests**), including all four originally defective behaviours and `test_order_total_with_discount`.
- **Generated scaffold tests: tolerated, NOT passing** — the 20 failures are pre-existing deterministic scaffold stubs (`test_*.py` generated scaffolds: calls with `None` arguments → `TypeError`, or `raise NotImplementedError("Edge case: None value")`). All 20 were already failing in the run's `baseline_statuses` before any repair; they are excluded as targets by design. See §J.

**Related runs (context, untouched):** run `f049894168d140f5a14a9d260ce510bc` (pre-fix, `blocked`, `repairs_applied=1`) documented the guarded-helper gap that the integration run exposed; historical `5bbe00ed3849426093a8e0f639cd2ed8` (`blocked`, `repairs_applied=1`) remains the original baseline run.

**Non-modification proof:** workspace newest-file mtimes: `8164…` 13:48:43 local (its own final write), `f049…` 13:36:28, `5bbe00ed…` 12:00:36 — nothing touched after each run; original ZIP `D:\Projects\marketflow_larger_project.zip` mtime 2026-10-16 23:44:43 unchanged. The pipeline was not re-run.

## I. Safety-gate verification

| Gate | Status | Evidence |
|---|---|---|
| Candidate generation refuses ambiguity / insufficient evidence | Intact | generator contracts + refusal tests (110 focused tests pass) |
| Helper shape restriction (guarded-helper change) | Intact, only broadened by raise-only guards | `repair.py:1292-1293`; non-guard statements, duplicate helpers, deeper calls, unresolvable args, non-round wrappers all still refused (dedicated tests pass) |
| Per-candidate isolated workspace execution | Intact | `repair.py:1487`, `:1534` |
| Target-transition proof | Intact | `repair.py:1697` |
| Regression detection | Intact | `repair.py:1719`; batch evidence "no regressions" |
| Before-match exact-line check | Intact | `repair.py:1457`; re-checked at approval/apply |
| Explicit human approval before apply | Intact | `repair.py:2586`; both run-2 applications went through `awaiting_repair_approval` + approve |
| Atomic source writes | Intact | `repair.py:2580` |
| Combined batch validation (no overlapping edits) | Intact | `repair.py:2198`; live batch of 3 in round 1 |
| Final validation before completion | Intact | `repair.json.final_validation.status=passed` per round |
| Fail-closed on unavailable evidence/validation | Intact | run 1 blocked with "no justified candidate exists" rather than inventing a patch |
| Attempt/round limits | Unchanged | `REPAIR_MAX_ATTEMPTS=3` (hard 10) `config.py:287-288`; `AUTO_REPAIR_MAX_ROUNDS=3` (hard 10) `config.py:270-271` |
| AI/provider defaults disabled | Unchanged | see §L |

No safety gate was weakened; no configuration default was changed; no AI feature was enabled.

## J. Generated-test scaffold limitations

The deterministic test generator emits scaffold scaffolds that are intentionally incomplete until the improvement stage regularizes them: representative stubs call functions with `None` (`can_fulfill(None, None)`, `discount_amount(None, None)`) or `raise NotImplementedError("Edge case: None value")`. These fail by construction, were failing before any repair (baseline), and are tolerated by the final-validation predicate.

**Generated scaffold failures are not equivalent to passing tests.** They are not behavioral evidence of the repaired code; the behavioral oracle for this milestone is the 33-test user contract suite, which passed in full. The platform acceptance flag (`all_tests_passed=true`) must not be quoted as "all tests passed."

## K. Known issues and unsupported repair patterns

1. **Nested/composite expressions are not repairable by a generator**: `orders.py:order_total` (`round(discounted + tax + shipping, 2)`) has no candidate generator; it resolves downstream once the promotions/shipping repairs land. This is by design (no speculative repairs); the pipeline returns N/A for such targets.
2. **Helper resolution is deliberately narrow**: one definition per module, positional arguments only, own-parameter `return A op B` or `round(A op B, n)` bodies with raise-only guards; deeper call chains, keyword arguments, and multi-statement helper bodies remain refused.
3. **Generated scaffold tests remain failing** (see §J) — expected, documented, tolerated.
4. **Pre-existing whitespace nit**: `backend/tests/test_upload.py:192` (blank line at EOF) reported by `git diff --check`; pre-existing user change, intentionally untouched.
5. **Dev-server observation (not a product defect)**: because the dev backend watches the whole `backend/` directory, pipeline writes into `backend/workspace/**` trigger uvicorn StatReload worker respawns during a run (observed in logs; both integration runs completed). Consider adding `workspace/` to reload excludes for smoother dev runs.
6. **Run-time env override note**: the integration runs used `ATP_REPAIR_MAX_WORKERS=2` as a process-level environment override to engage the batch path (needed for a 4-defect project within the 3-round budget). The in-repo default (`1`) is unchanged.
7. Frontend React Router v6 future-flag warnings only (non-blocking).
8. No security certification or production-readiness claim is made — this report verifies tests, build, and integration behaviour only.

## L. AI/provider configuration state

All AI features remain disabled by default and disabled during verification:

- `REPAIR_AI_ENABLED = _env_bool("ATP_LLM_ENABLE_REPAIR", False)` (`config.py:295`)
- `LLM_ENABLED = _env_bool("ATP_LLM_ENABLED", False)` (`config.py:202`)
- `DIAGNOSIS_AI_ENABLED = _env_bool("ATP_LLM_ENABLE_DIAGNOSE", False)` (`config.py:180`)

No `ATP_*` AI variables were set in any verification shell; the integration runs used the deterministic-only path.

## M. File inventory (pre-existing working tree, preserved)

**Modified tracked files (54):**
`.env.example`, `README.md`, `backend/README.md`, `backend/app/agents/diagnose.py`, `backend/app/agents/llm.py`, `backend/app/core/config.py`, `backend/app/execution/runner.py`, `backend/app/main.py`, `backend/app/models/execution.py`, `backend/app/models/pipeline.py`, `backend/app/models/project.py`, `backend/app/models/repair.py`, `backend/app/models/test_plan.py`, `backend/app/services/pipeline.py`, `backend/app/services/project_export.py`, `backend/app/services/project_ingestion.py`, **`backend/app/services/repair.py`**, `backend/app/services/risk_scorer.py`, `backend/app/services/test_planner.py`, `backend/tests/test_config_env.py`, `backend/tests/test_diagnosis.py`, `backend/tests/test_execution.py`, `backend/tests/test_health.py`, `backend/tests/test_pipeline.py`, `backend/tests/test_project_export.py`, **`backend/tests/test_repair.py`**, `backend/tests/test_risk_scorer.py`, `backend/tests/test_upload.py`, `docs/architecture/ai-inference.md`, `docs/development/setup.md`, `docs/development/testing.md`, `frontend/package.json`, `frontend/src/api/types.ts`, `frontend/src/components/ArtifactsOverview.tsx`, `frontend/src/components/ArtifactsTabs.tsx`, `frontend/src/components/CompletionPanel.tsx`, `frontend/src/components/DecisionCard.tsx`, `frontend/src/components/ErrorPanel.tsx`, `frontend/src/components/Layout.tsx`, `frontend/src/components/PipelineActions.tsx`, `frontend/src/components/PipelineProgress.tsx`, `frontend/src/components/PipelineStatus.tsx`, `frontend/src/components/ProjectHeader.tsx`, `frontend/src/components/ResultsDigest.tsx`, `frontend/src/components/StageHistory.tsx`, `frontend/src/components/UploadProject.tsx`, `frontend/src/index.css`, `frontend/src/pages/DashboardPage.tsx`, `frontend/src/pages/ProjectWorkspacePage.tsx`, `frontend/src/test/components/ArtifactsOverview.test.tsx`, `frontend/src/test/components/ArtifactsTabs.test.tsx`, `frontend/src/test/components/ErrorPanel.test.tsx`, `frontend/src/test/components/PipelineProgress.test.tsx`, `frontend/src/test/components/PipelineStatus.test.tsx`.

(Net diff stat at Phase 0: 54 files changed, 6986 insertions, 612 deletions. The repair-engine working-tree changes — including the guarded-helper fix in `_helper_call_value` and the `test_guarded_helper_still_resolved` regression test — are contained in the two bolded files.)

**Untracked entries (43):**
`backend/app/inference/`, `backend/app/services/ai_diagnose.py`, `backend/app/services/ai_discovery.py`, `backend/app/services/ai_repair.py`, `backend/app/services/ai_testgen.py`, `backend/app/services/repair_planning.py`, `backend/scripts/`, `backend/tests/test_ai_diagnose.py`, `backend/tests/test_ai_discovery.py`, `backend/tests/test_ai_grammar.py`, `backend/tests/test_ai_repair.py`, `backend/tests/test_ai_testbodies.py`, `backend/tests/test_ai_testgen.py`, `backend/tests/test_e2_adversarial.py`, `backend/tests/test_f2_accuracy.py`, `backend/tests/test_f3_robustness.py`, `backend/tests/test_f4_generalisation.py`, `backend/tests/test_llm_provider.py`, `backend/tests/test_ollama_backend.py`, `backend/tests/test_repair_planning.py`, `docs/architecture/e1-evaluation.md`, `docs/architecture/e2-adversarial-security-validation.md`, `docs/architecture/e3-diagnosis-repair-evaluation.md`, `docs/architecture/e4-release-readiness.md`, `docs/architecture/f1-expanded-python-test-generation.md`, `docs/architecture/f2-test-generation-accuracy.md`, `docs/architecture/f3-robustness-boundary-abstention.md`, `docs/architecture/f4-generalisation-evaluation.md`, `docs/architecture/f5-release-candidate-validation.md`, `docs/architecture/faculty-demo-guide.md`, `docs/architecture/final-release-audit.md`, `docs/architecture/frontend-color-redesign-report.md`, `docs/architecture/frontend-redesign-report.md`, `docs/architecture/m17b-gpu-verification.md`, `docs/architecture/m17d-evaluation.md`, `docs/architecture/pipeline-generation-failure-and-stepper-fix.md`, `docs/audits/M16-comprehensive-audit.md`, `docs/audits/final-evidence-report.md`, `frontend/src/components/DiffView.tsx`, `frontend/src/components/HypothesesPanel.tsx`, `frontend/src/components/ui.tsx`, `frontend/src/test/components/DiffView.test.tsx`, `frontend/src/test/components/HypothesesPanel.test.tsx`.

**Changed by this Phase-3 task:** `docs/release/phase-3-release-readiness.md` (this file, new). Nothing else was added, modified, or deleted; `frontend/dist` (git-ignored) was refreshed by the production build.

## N. Final verdict

**READY WITH DOCUMENTED LIMITATIONS**

Basis:

- Full backend suite: 1379 passed / 3 skipped (exit 0); focused repair: 110 passed; guarded-helper regression passes.
- Frontend: 309/309 tests, `tsc -b` clean, production build succeeds.
- MarketFlow integration: 4/4 original defects repaired through the real gated pipeline (batch of 3 + single wrapped-arithmetic candidate), pipeline completed, final validation passed, full 33-test contract suite green.
- All repair safety gates intact; limits and AI defaults unchanged.

Documented limitations that keep this from an unqualified READY: 20 generated scaffold tests remain failing by design (tolerated, explicitly not "passing tests"); unsupported repair patterns (nested expressions, deeper helpers); the run-time `ATP_REPAIR_MAX_WORKERS=2` override used for the dev-run; pre-existing whitespace nit; uncommitted working tree; no security certification or production-readiness verification attempted.
