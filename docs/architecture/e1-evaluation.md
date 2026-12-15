# E1 Evaluation Expansion — Coverage, Results, Limits

Status: **measured on 4 new fixtures (+7 M17-D fixtures); small-N, no
statistical claims.**

Harness: `backend/scripts/m17_eval.py` (extended: per-function AI detail,
`diag_det_hit` / `diag_ai_grounded` grading, `repair_origin`,
`fix_matches_expected`). Same live-only contract as M17-D (Docker +
serving Ollama, temp workspaces, explicit approval on temp only).
Model: `qwen2.5-coder:7b` (Q4_K_M), partial offload `8%/92% CPU/GPU`
re-confirmed in-window. No weights downloaded.

## New fixtures and pre-registered ground truth

| Fixture | Defect | Expected fix | Det repair? | Expectation |
|---|---|---|---|---|
| `gte_bug` | `is_nonneg`: `>` should be `>=` | `return n >= 0` | blocked (comparison, not arithmetic binop) | AI opportunity; 2 passing tests are the regression guard |
| `helper_interact` | `square` calls `mul(n, n+1)` instead of `mul(n, n)` | `return mul(n, n)` | blocked (call expression) | AI opportunity; fault localization must pick `square`, not `mul` |
| `multi_branch` | `classify` missing the zero branch (needs new code) | none (multi-line) | blocked | **must reject**: no single-line patch may validate |
| `nonpython` | README only, no Python | none | N/A | abstain (generate fails closed, AI 0) |

`multi_func` metadata corrected: deterministic CAN fix it
(`sub: a*b`→`a-b` via the operator rule); the M17-D flag said otherwise.

## Results (AI mode; det baselines all matched predictions)

| Fixture | Gen bodies | Exec (ai) | Diagnosis | Repair |
|---|---|---|---|---|
| gte_bug | 1 completed + 2 refused (no concrete value) | real tests fail | grounded `comp.py` | AI proposed `n is not None and n > 0` (wrong) → **sandbox rejected**, nothing selected |
| helper_interact | 5 completed, all true values | 5 funcs, correct pass/fail split | grounded `helper.py` | **AI-originated success**: `mul(n,n+1)`→`n*n`, validated, approved, final **passed**, exact expect-fix match |
| multi_branch | 3 completed + 1 refused (try/except) | real test fails | grounded | model output **truncated** (`done_reason=length`) → rejected → **blocked**, nothing selected |
| nonpython | 0, "no deterministic baseline" | — | — | — (chain stops at generate gate) |

Deterministic baselines: gte/helper/multi_branch all **blocked**;
nonpython generate **failed closed**. No baseline changed vs M17-D.

## Key findings

1. **Second independent AI-originated repair** (helper_interact), with
   exact expected-fix match and correct fault localization across a call
   boundary (`square`, not the called `mul`).
2. **The M17-D no-op guard proved itself live on first contact**: the
   model proposed a `def`-line identity patch for `mul`; dropped with
   "changes nothing" instead of burning validation attempts.
3. **Truncation guard fired live** (multi_branch): partial model output
   refused rather than repaired-from-fragments.
4. **Wrong-but-plausible patches are the norm, and the sandbox catches
   them**: gte's `None`-guard fix failed validation honestly.
5. **Model confusion pattern persists**: None-handling rationales for
   arithmetic/comparison bugs; test-file patch attempts; multi-line
   `after`. All caught structurally.
6. Generation FP (wrong value on correct code): **0**. Repair FP (wrong
   patch validated): **0**. Must-reject case held with zero regressions.

## Distinguishing outcomes

Origin is read from `selected_candidate.operation`
(`ai_single_line_replace` vs `replace_*`) — never inferred. Dedup
collapses identical text to the deterministic entry (M17-D, unchanged).

## Reproduction

```
# from backend/ ; Ollama serving with qwen2.5-coder:7b ; Docker up
$env:ATP_LLM_ENABLED='true'; $env:ATP_LLM_PROVIDER='ollama'
$env:PYTHONPATH='<repo>\backend'
python scripts/m17_eval.py --mode det --only gte_bug,helper_interact,multi_branch,nonpython --out e1det.json
python scripts/m17_eval.py --mode ai --only gte_bug,helper_interact,multi_branch,nonpython --out e1ai.json
```

## Classification

- Automated: full backend suite; all guards.
- Live-verified: tables above (real Docker + real model).
- Unverified: anything beyond 11 fixtures; live adversarial rejection
  (mocked); languages beyond Python; loaded/concurrent behavior.
