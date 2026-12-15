# M17-D Evaluation — Deterministic Baseline vs AI-Assisted Pipeline

Status: **measured on 7 fixtures; small-N, no statistical claims.**

Harness: `backend/scripts/m17_eval.py` (live only — needs Docker + serving
Ollama; temp workspaces only; approval runs against temp workspaces).
Model: `qwen2.5-coder:7b` (Q4_K_M), partial offload `8%/92% CPU/GPU`,
VRAM 7899 MiB idle → ~1812 MiB loaded. No weights downloaded.

Modes: `det` (all AI flags off) vs `ai` (master + all stage flags on,
in-process; code defaults untouched). Deterministic stages run <0.1 s;
Docker stages ≈ 5 s each; AI calls: generate 7–35 s, diagnose 3–4 s,
repair 14–29 s (including sandbox validation runs).

## Fixtures

| Fixture | Content | Defect | Deterministic repair possible? |
|---|---|---|---|
| `calc_correct` | add/sub correct + true tests | none | N/A |
| `calc_op_bug` | add returns `a-b` | `add` | yes (operator rule) |
| `parity_bug` | `is_even` returns `n%2==1` | `is_even` | **no** (literal operand) |
| `boundary_bug` | `first` returns `items[1]` | `first` | **no** (subscript) |
| `multi_func` | add correct, sub returns `a*b` | `sub` | yes |
| `empty_mod` | no functions | none | N/A (abstain) |
| `class_only` | `Calc.double` method only | none | N/A |

## Generation (specs → completed bodies → executed → passed)

| Fixture | det collected/passed | ai completed bodies | ai executed/passed |
|---|---|---|---|
| calc_correct | 8 / 2 (user tests) | 5 (all passed on correct code) | 6 / 5 |
| calc_op_bug | user test fails | 3, all asserting true values | 4 / 0 (correct detection) |
| parity_bug | user tests fail | 3, all asserting true values | 4 / 0 |
| boundary_bug | user test fails | **0** (4 refused: weak asserts, try/except) | 4 / 0 (scaffolds) |
| multi_func | add passes, sub fails | 5 | 6 / 2 (add bodies pass) |
| empty_mod | plan empty → generate fails closed (both modes; AI: "no baseline") | 0 | — |
| class_only | method specs → scaffolds (bodies unsupported by design) | 0 | — |

Gen false positives (wrong value passing on buggy / failing on correct
code): **0 observed**. Boundary shows the conservative trade: weak bodies
refused rather than risked.

## Diagnosis (ground truth = known defective function)

| Fixture | det findings | AI hypothesis | Grade |
|---|---|---|---|
| calc_correct | 6 (scaffold-dominated) | `calc.py`, None-flavored | grounded, plausible |
| calc_op_bug | scaffold + real failure | `calc.py`/`add`, TypeError angle | grounded, partial |
| parity_bug | 8 | cited `test_ai_parity.py` → **dropped** (test files ungrounded) | correctly refused |
| boundary_bug | 7 | `first.py`, names scaffolds | grounded, correct |
| multi_func | mixed | `calc.py`/`add` (defect is in `sub`) | grounded, **misattributed** |
| class_only | 6 | `calc.py`, names scaffolds | grounded, correct |

No invented identities anywhere; deterministic findings untouched in all
runs; facts (findings) vs hypotheses (`potential_bugs` + model name) kept
separate. Misattribution (multi_func) is recorded, not hidden.

## Repair (origin-separated; dedup never credits AI)

| Fixture | det | ai |
|---|---|---|
| calc_op_bug | validated → approved → final **passed** (`a-b`→`a+b`) | same (AI duplicated the patch → deduped to deterministic) |
| parity_bug | **blocked** (no rule fires) | **AI-originated success**: `n%2==1`→`n%2==0`, validated, approved, final **passed**; target user test failed→passed, no regressions |
| boundary_bug | **blocked** | AI tried (1 accepted, 2 dropped incl. a cross-file `user_test_first.py` attempt); sandbox rejected the accepted patch → **failed safely**, nothing selected |
| multi_func | validated → approved → final **passed** | 2 AI no-op patches (`def`→identical `def`) failed validation; deterministic validated → approved → final **passed** |
| others | blocked / not needed | same (empty: generate gate; class_only: no resolvable targets) |

Repair false positives (wrong patch validated): **0**. Approval was
explicit in every applied case; source verified byte-identical until
approval; final validation re-ran the full sandbox suite.

## Key findings (shaped M17-D hardening)

1. **No-op patches burn bounded attempts** (observed live, multi_func):
   now rejected at suggestion time ("changes nothing").
2. **Model confusion pattern**: None-handling rationales for arithmetic
   bugs; multi-line `after`; cross-file (test-file) patches — all caught
   by structural guards, never by luck.
3. **Validator strictness is the product**: boundary's 4 refused bodies
   and parity's dropped test-file reference are correct conservative
   behavior, not failures.
4. Dedup works: identical AI text collapses to the deterministic entry
   (provenance stays honest via `operation`).

## Reproduction

```
# from backend/ ; Ollama serving with qwen2.5-coder:7b ; Docker up
$env:ATP_LLM_ENABLED='true'; $env:ATP_LLM_PROVIDER='ollama'
$env:PYTHONPATH='<repo>\backend'
python scripts/m17_eval.py --mode det --out det.json
python scripts/m17_eval.py --mode ai --only calc_correct,calc_op_bug,parity_bug --out ai1.json
python scripts/m17_eval.py --mode ai --only boundary_bug,multi_func,empty_mod,class_only --out ai2.json
```

## Result classification

- Automated (pytest, no model): full backend suite; all guards (traversal,
  schema, timeout, fallback, approval, integrity).
- Live-verified: tables above (7 fixtures × modes, real Docker + real
  model); GPU offload; VRAM; latencies.
- Unverified: anything beyond 7 fixtures (no generality claims);
  live adversarial-output rejection (mocked only); multi-language;
  concurrent-load behavior.
