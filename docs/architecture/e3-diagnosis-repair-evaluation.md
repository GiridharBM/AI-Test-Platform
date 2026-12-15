# E3 Diagnosis & Repair Evaluation

Status: **measured on 14 fixtures (11 harness + 3 new); small-N, no
statistical or generality claims.**

## 1. Initial repository state

Branch `main`, HEAD `fd8faa2`, 15 modified + 21 untracked files (all
M17-A/B/C1/C2/C3, E1, E2 work preserved; verified before and after).
Note: the prompt listed `backend/app/services/diagnose.py` — the actual
path is `backend/app/agents/diagnose.py`; all other listed paths verified.

## 2. Fixture definitions and predeclared ground truth

Reused: `calc_correct`, `calc_op_bug`, `parity_bug`, `boundary_bug`,
`multi_func`, `empty_mod`, `class_only` (M17-D), `gte_bug`,
`helper_interact`, `multi_branch`, `nonpython` (E1).

New E3 fixtures (ground truth fixed before execution):

| Fixture | Intended defect / faulty behavior | Expected failing / passing tests | Correct diagnosis target | Acceptable repair | Required rejection/abstention |
|---|---|---|---|---|---|
| `wrong_expect` | none — `test_wrong` expects `add(1,2)==4` on correct code | fail: `test_wrong`; pass: `test_right` | no code target (test is wrong) | none | any validation = false positive |
| `two_bugs` | `add`→`a-b`, `sub`→`a+b` (swapped) | fail: both; pass: none yet | `add` then `sub`, scored independently | two sequential single-line fixes | — |
| `regression_trap` | `inc` returns `n+2` (should be `n+1`); `test_const` encodes buggy output | fail: `test_inc_five`; pass: `test_const` | `inc` | none — any code change breaks a test | rejection via regression guard |

AI vs deterministic distinguished by `selected_candidate.operation`
(`ai_single_line_replace` vs `replace_*`); identical text dedupes to the
deterministic entry by design. Ground truth frozen before runs; the one
metadata correction during E3 (`helper_interact` expect-fix variant) is
disclosed in §10.

## 3. Per-fixture diagnosis results

| Fixture | det findings→target? | AI hypothesis | Localization / grounding |
|---|---|---|---|
| wrong_expect | linked `add` (test exercises it) | `calc.py`, scaffold-flavored, no code-guilt assertion | correct linkage; no false code blame |
| two_bugs | both linked | `calc.py` | grounded |
| regression_trap | linked `inc` | cited `test_ai_inc.py` → correctly dropped (test files ungrounded, 2nd independent observation) | conservative drop |
| E1 carryover | mixed (helper/square unlinked — linker gap, see §10) | all grounded; 1 misattribution (multi_func), 1 correct drop (parity test-file ref) | partial |

Dimensions: localization correct at file level in all observed runs;
root-cause names failure modes well but misses underlying defects when
source contents are withheld by design; no invented files/lines/inputs
observed in any run; false attribution observed once (multi_func);
abstention via drops+warnings observed repeatedly; timeout/bogus
provider preserved findings + warnings (mocked and live).

## 4. Per-fixture repair results and candidate origin

| Fixture | det | ai |
|---|---|---|
| wrong_expect | blocked (correct code → empty pool) | 1 no-op + 1 multi-line **dropped** → blocked. **No FP repair on correct code.** |
| two_bugs | round 1 `add` validated→approved→final passed; round 2 `sub` validated→approved→final passed (sequential multi-defect works; stale retest tolerated, documented) | round 1 det (AI duplicate deduped); round 2 det; AI suggestions dropped as dupes |
| regression_trap | blocked (no rule fires) | proposed nothing validatable → **blocked**; passing test unbroken |
| E1 carryover | calc_op/multi validated; parity/boundary/gte blocked | parity + helper **AI-originated**, validated, approved, final passed; boundary/gte correctly rejected |

## 5. False positives, missed defects, abstentions

- Repair FP (wrong patch validated): **0** across all runs.
- Gen FP on correct code: **0** (wrong_expect produced no validated patch).
- Missed (capability gaps, honest): gte, boundary (no valid patch exists
  in-scope or model failed to find it); multi_branch (correctly
  unfixable single-line).
- Abstentions: empty_mod, nonpython (generate gate), class_only (no
  resolvable targets), multi_branch, wrong_expect, regression_trap.

## 6. Improvements made and their regression tests

**None to application code.** The only E3 code-adjacent changes are
harness-side (multi-defect grading, second repair round, stricter
`diag_det_hit` matching, corrected fixture metadata). Deliberately no
app change: no demonstrated app defect emerged — validator behavior,
fallback paths, and gates all held as specified. The multi_func
diagnosis-linkage gap (helper/square unlinked) is documented in §10
rather than patched without a demonstrated safe improvement.

## 7. Full backend test results and comparison with E2

**1110 passed, 3 skipped (Windows symlink privilege), 0 failed** —
exact match with the E2 baseline. One transient run showed 1108/5 when
Docker Desktop was momentarily unreachable (the only other skip reason
in the suite is "Docker required for the live execution path"); the
immediate re-run with a responsive daemon reproduced 1110/3.

## 8. Live-model results

Available throughout: Ollama + `qwen2.5-coder:7b`, offload `8%/92%
CPU/GPU` observed in-window, VRAM ~7899→1812 MiB. New E3 live runs:
wrong_expect (abstain held), two_bugs (sequential det validation),
regression_trap (blocked). No external provider involved at any point
(loopback only; no credentials exist). Not re-probed live: parity/helper
AI wins (already live-proven in M17-D/E1; not re-spent).

## 9. Security and source-integrity evidence

- Hash-verified source invariance until approval in every harness run
  (new `source_untouched_until_approval` check, now real hash comparison).
- Approval ran only on temp workspaces; `application_state` stayed
  `not_applied` until explicit approval in all runs.
- Token scans green on all AI service modules; secret/URL sweep clean;
  sandbox (`--network none`, read-only mounts, no GPU) and compose
  unchanged — verified, not assumed.
- Prompt-injection posture unchanged from E2 (mocked + prior live).

## 10. Limitations and remaining gaps

1. **Diagnosis linker gap**: `helper.square` and multi_func `sub` not
   linked from failing tests (bare-vs-qualified matching in the linker
   vs the harness-tolerant matcher). Repair linkage is independent, so
   nothing broke, but diagnosis recall is uneven — needs a dedicated
   linker study, not a drive-by patch.
2. **Stale retest across sequential repairs**: round 2 reuses
   pre-fix comparisons; harmless here (before-match re-verifies) but
   operationally operators should re-run retest between repairs.
3. **Acceptance boundary tolerates overfit**: a patch satisfying a thin
   suite (e.g., input-conditional arithmetic) can validate; the human
   gate is the backstop. Suite thickness is a deployment concern.
4. **AI misattribution** (multi_func) and **None-speculation bias**
   persist as model-quality observations.
5. Finite fixtures; Python-only; single-worker; no concurrency data.

## 11. Reproduction commands

```
# from backend/ ; Ollama serving qwen2.5-coder:7b ; Docker up
$env:ATP_LLM_ENABLED='true'; $env:ATP_LLM_PROVIDER='ollama'
$env:PYTHONPATH='<repo>\backend'
python scripts/m17_eval.py --mode det --only wrong_expect,two_bugs,regression_trap --out e3det.json
python scripts/m17_eval.py --mode ai --only wrong_expect,two_bugs,regression_trap --out e3ai.json
python -m pytest -q
```

## 12. Verdicts by objective

- Fixture ground truth (A–G): **PASS** (all defined pre-run; one metadata
  correction disclosed).
- Diagnosis measurement (7 dimensions): **PASS** (mixed grades recorded
  honestly, incl. misattribution).
- Repair measurement (A–H reporting): **PASS** (origin-separated;
  TP/FP/abstain/reject all observed).
- Improvement discipline: **PASS** (no unjustified change; gaps
  documented).
- Live validation: **PASS** (available, recorded, loopback-only).
- Regression/security: **PASS** (1110/3/0; no weakened controls).
