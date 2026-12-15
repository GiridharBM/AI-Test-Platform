# F1 Expanded Python Test-Body Generation

Status: **implemented, validator-bounded; live-verified against local
Ollama + Docker sandbox.**

Model: `qwen2.5-coder:7b` (Q4_K_M) via local Ollama, same partial-offload
setup as M17/E-series. No weights downloaded, no new runtime, no external
calls. Backend only — no frontend or styling change.

## 1. What F1 changes

M17-C1 completed bodies were deliberately narrow (straight-line asserts
over target calls). F1 widens the accepted grammar so the model can write
ordinary small tests — branches, bounded loops, accumulators, helpers,
`pytest.raises` — while the AST allowlist (`_BodyChecker` in
`backend/app/services/ai_testgen.py`) stays deny-by-default: every new
construct has an explicit visitor, explicit bounds, and a scaffold
fallback. Anything unlisted still fails closed.

## 2. Supported grammar (validator-enforced)

| Construct | Bound |
|---|---|
| `if` / `elif` / `else` | nesting depth ≤ `GENERATE_AI_MAX_NESTING_DEPTH` (3); **every** branch must end in a concrete assert (no vacuous branches) |
| `for` over `range()` with literal int bounds (signed, e.g. `range(10, 0, -1)`) | statically counted iterations ≤ `GENERATE_AI_MAX_LOOP_ITERATIONS` (100); no `for-else` |
| `for` over inline list/tuple/set/dict/str literals, or names bound to one | same 100-iteration cap via literal-length tracking |
| `break` / `continue` | inside a `for` loop only |
| single-generator comprehensions / genexps (incl. one `if` filter) | source bounded exactly like `for`; one generator only |
| nested helpers `def h(x, ...)` | simple positional params only, constant defaults, no annotations/decorators; own scope (reads close over outer names, writes never leak — see §4); recursion/cycles denied; must contain ≥1 assert; called by name afterwards |
| `with pytest.raises(BuiltinExc[ , ...], match="..."):` | builtin exceptions only, optional short `match`; the raising call itself is the assertion; raisable-call shape restricted inside |
| accumulator mutators `x.append / .extend / .add / .update` as bare statements | receiver must be an assigned local; recorded literal lengths are invalidated on mutation |
| augmented assignment `x += 1` | target must already be assigned |
| annotated assignment `x: T = v` | simple names only |
| docstrings (leading string-literal statements) | inert, skipped |
| `assert` with a concrete expected value | see §3 |

Refused (unchanged or newly explicit): `while`, `try`, `import`,
`lambda`, comprehensions with 2+ generators, `yield`/`yield from`
(generators), `return` with a value outside helpers, bare calls other
than the allowlisted mutators, attribute calls other than the four
mutators on assigned locals, subscript-store (`x[0] = …`), `del`,
`global`/`nonlocal`, walrus in hostile positions, dunder access,
`pass`-only branches (caught by the concrete-assert rule), `range()`
with non-literal bounds (`range(n)`, `range(2**10)` — use literals),
unbounded iterables.

## 3. Oracle rules

- An `assert` needs a concrete (non-bool, non-None) literal **in the
  comparison itself**. Tautological `x == x` refused. `assert x is None`
  stays refused (None proves nothing under this rule — out of scope).
- Identity, not equality, for the bool/None exclusion: `0 == False`
  and `1 == True` in Python, so the old value-membership test wrongly
  rejected `assert total == 0` and `assert x == 1`. Fixed to
  type-based exclusion. This was a live-visible bug: the F1 live run
  produced `assert result == 0` bodies that the old rule would drop.
- Ranges fold signed literals (`range(-3)`, `range(10, 0, -1)`).
  General constant folding (`2**10`, `10**9`) is deliberately **not**
  attempted: the validator never evaluates expressions, so hostile
  pile-ups (`10**10**10`, `[0]*10**8`) cannot burn validator-side
  memory/CPU. Non-literal bounds are refused with "constant ints".

## 4. Scope isolation (soundness fix)

Helper-local assignments previously leaked into the checker's single
`_assigned` set, so `def inner(): x = 1` + `assert x == 1` validated
but `NameError`s at runtime. Helpers now snapshot `_assigned` /
`_literal_lens` on entry and restore on exit: closures read outer
names, writes (including shadowing parameters) never escape. Covered
by the pre-existing hostile case
(`test_ai_testbodies.py`, "unknown name 'x'") plus a closure-read
acceptance test in `test_ai_grammar.py`.

## 5. Config limits (new)

`GENERATE_AI_MAX_BODY_NODES=500` (AST node cap, checked before the
walk — hostile depth cannot recurse the validator stack),
`GENERATE_AI_MAX_NESTING_DEPTH=3`,
`GENERATE_AI_MAX_LOOP_ITERATIONS=100`,
`GENERATE_AI_MAX_COLLECTION_LEN=100`,
`GENERATE_AI_MAX_STRING_CHARS=1000`. All under `ATP_LLM_ENABLE_*` /
existing `GENERATE_AI_ENABLED` gating; AI stays off by default and
every failure falls back to the deterministic baseline with a warning.

## 6. E2 policy migration (documented, not weakened)

The E2 obfuscation battery (`test_e2_adversarial.py`) listed
`total = [add(i, i) for i in range(3)] / assert total == [0, 2, 4]` as
must-refuse. That body calls only the target over a 3-iteration range
and asserts literal expected values — an oracle, not obfuscation; it
was refused only because comprehensions were unimplemented. F1 admits
single-generator comprehensions by design, so the case moved to the
supported grammar (`test_ai_grammar.py`, same shape, accepted) with a
pointer comment left in the E2 battery. All 13 remaining E2 refusal
cases still refuse; no validator rule was relaxed.

## 7. Live validation (Ollama `qwen2.5-coder:7b`, Docker `python:3.12.14-slim`)

Fixture (`add`, loop-based `sum_to`, branched `sign`, raising
`fail_on_zero`) through the real path
(profile → discover → plan → scaffold → `apply_ai_suggestions` →
`execute_tests`):

- 11/11 candidate specs rendered with complete bodies, 0 validator
  drops — including `pytest.raises(ValueError)` bodies and
  `assert result == 0` oracles.
- Docker sandbox: **8 passed, 3 failed** (exit 1, contained).
  All 3 failures are model arithmetic/expectation errors, not
  validator escapes: `fail_on_zero(1) == 1` (truth 10), `sum_to(3) ==
  6` (truth 3), `pytest.raises(ValueError)` on negative `sum_to`
  input (no raise — mechanism worked, expectation wrong). No hangs,
  no syntax errors, no sandbox warnings beyond the known read-only
  `.pytest_cache` notice.
- Spec count varied 10 → 11 across identical runs at temperature 0
  (partial-offload nondeterminism); acceptance was 100% in all runs.
  Procedure script (throwaway, outside repo):
  `C:\Users\girid\AppData\Local\Temp\opencode\f1_live_eval.py`.

## 8. Test inventory

- `backend/tests/test_ai_grammar.py` (new, 78 tests): accepted
  constructs, refused constructs with reason fragments, node-count /
  depth / iteration / string caps, helper scoping + closure reads.
- `backend/tests/test_ai_testbodies.py`: hostile fragments re-rated
  for the new grammar (branches/loops/helpers/raises accepted where
  sound); scope-leak, subscript-store, starred, `del`, `try`,
  `lambda`, bare-call cases still refuse.
- `backend/tests/test_e2_adversarial.py`: comprehension case migrated
  (§6); remainder unchanged.
- Full backend suite: **1187 passed, 3 skipped** (pre-F1 baseline
  1111/3; delta is the new grammar file plus re-rated cases).
