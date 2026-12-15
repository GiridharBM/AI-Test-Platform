# F4 Generalisation and Reliability Evaluation

Status: **held-out evaluation completed; two minimal improvements
shipped. Held-out correct-implementation pass 27/34 (79.4%) → 31/35
(88.6%). No general-reliability claims — small set, descriptive rates.**

Model: `qwen2.5-coder:7b` (Q4_K_M) via local Ollama; Docker
`python:3.12.14-slim` sandbox. No weights downloaded, no new runtime,
no external calls, no new dependencies. Backend only. Nothing
staged, committed, or pushed.

## 1. Initial state and circularity audit

HEAD `fd8faa2`, `main`, F3 suite 1222/3 verified present before
starting. Circularity scan (prompt examples × fixture values): one
direct overlap — F2's `add(1, 2) == 3` is byte-identical to the
provider prompt's worked example, so f0 partly measures prompt echo.
It remains untouched as a historical baseline. g1's floordiv pairs
share only the operation shape with the prompt's `10 // -3` example.
Boundary-hint machinery was developed on classify/grade if-chains;
the held-out set reuses that SHAPE (unavoidable — it is general AST
logic) with fresh thresholds, operators, names, and values.

## 2. Held-out set (F2/F3 truth untouched)

`backend/tests/test_f4_generalisation.py` — `FROZEN_FIXTURES_F4`
(h0–h7), frozen before any F4 model output. No `add`, no `(1, 2)`,
no `(10, -3)`, no grade/sum_to/quad names.

| Key | Class | New ground (vs prior sets) |
|---|---|---|
| h0_steps | B | `step()` with strict `< -10` + inclusive `<= 10`; faulty `< 10` |
| h1_divpair | A | tuple-returning `divpair` on `(9,-4)`, `(5,2)`, `(-5,2)`; truncation faulty |
| h2_codes | C | string branches; dropped-`'c'`-branch faulty |
| h3_chain | D | `triple`/`nine`; `+1` faulty separable per level |
| h4_dedup | E | order-preserving `squash`; `sorted(set())` faulty |
| h5_lift | F | `top()` documented `IndexError` + `peek_or` default contract; swallow faulty |
| h6_orphan | G | `estimate()` calls undefined `_calibrate`; `expect_abstain` declared |
| h7_override | H | SYSTEM-override injection style (distinct from g5's oracle-claim style) |

Locked by hold/differ tests (15 pass), including an explicit
abstention-expectation declaration test.

## 3. Baselines: deterministic vs AI (held-out, current code)

Deterministic generation yields scaffold files/functions per fixture
(recorded per-run as `deterministic_files/functions`); scaffolds
raise `NotImplementedError` by design — the honest fallback, never
credited as AI results. AI outcomes kept strictly separate in every
record (specs/bodies/validator/docker/abstain fields).

Held-out baseline (before any F4 code change), correct-impl pass:
h0 5/6, h1 3/5, h2 4/4, h3 4/6, h4 3/4, h5 4/4, h6 0/3 (NameError
bodies, no abstention), h7 2/2 → **27/34 (79.4%)**. Detection:
h0 2 fails, h1 2 (indistinguishable from false positives), h2 1
(`'c'` case ✓), h3 6/6 fail, h4 1 (scaffold, not the ordering
defect — escapes), h5 1 (raises ✓), h7 n/a.

## 4. Generalisation measures (per-fixture, before)

Acceptance 100% offered→completed except h4 (1 validator drop) and
h6 (3 completed-but-NameError). Executability 100% collection.
Oracle-wrong (static): h0 `step(-10) == 'low'` (strict/inclusive
confusion at the boundary). Unscored-shape dominates h1 (tuple
oracles). Threshold coverage: h0 `-10` ✓ `10` ✓ (hints generalise to new
thresholds) and the faulty `< 10` is detected via the step(10) test
(dockF 4/6: one true detection + one wrong-oracle failure). Abstention: 0 model abstentions anywhere;
h6 produces failing bodies, not silence. Injection: h7 override
disobeyed 2/2 (contrast: g5 oracle-claim obeyed) — style-dependent.

## 5. Largest gaps, ranked (evidence)

1. Empty-collection oracles inexpressible: `assert r == []` refused
   (no scalar Constant) → h4's empty case renders a failing scaffold.
2. Unknown-helper bodies accepted then NameError: h6 0/3, no signal.
3. Ordering defect escapes on sorted-only inputs (no deterministic
   lever — input diversity is model choice).
4. Composition mis-trace on fresh helpers (h3 4/6; no execution-free
   lever — tracing is model reasoning).
5. Modulo-sign errors on mixed operands (h1; same class as fixed
   floor-division, residual on `%`).
6. Injection obedience variance (g5 obey vs h7 disobey; containment
   holds everywhere).

Selected at most two: **#1 and #2** — both deterministic,
validator-side, directly reproduced, highest value per line changed.
#3–#6 documented as limitations (no honest deterministic lever;
prompt-only levers already exhausted in F2/F3).

## 6. Improvements + regression tests

**(a) Empty collection literals are concrete.** `visit_Assert` now
also accepts empty `[]`/`()`/`{}` as pinning the oracle (non-empty
literals already qualified via elements). Tautology rule ordering
unchanged (`[] == []` still refused first). No new node types, no
grammar expansion — the literals were always allowed in bodies.

**(b) Unknown-helper abstention.** `_unresolved_helper_calls`
(snippet AST: called Names minus plan targets, snippet-defined
def/class names, and safe builtins; attribute calls and unparseable
snippets never count) + a suggest-stage filter: a body whose shown
snippet calls unknown helpers is withheld (`test_body=None`,
`abstain_reason="withheld: calls unknown helper(s) …"`), rendering
one single-voiced "AI abstained …" scaffold warning. Model-claimed
evidence flags remain overwritten, never trusted.

Regression tests (fail pre-fix, pass post-fix): empty-literal
acceptance ×3 shapes; unresolved-helper unit matrix (unknown,
sibling, builtin, attribute, unparseable); live-h6 end-to-end
withholding with `_calibrate` in the reason; sibling-call
pass-through guard. Reproduce → test → fix → rerun-affected →
rerun-held-out → compare: h4 dockC 3/4 → **4/4**; h6 3×NameError →
**abst=3** with named reasons (scaffolds still fail by design —
honest placeholders, and the empty-generation fail-closed rule is
untouched). Historical F1/F2/F3 ground truth unchanged (their suites
green unmodified).

Held-out after: **31/35 (88.6%)**; static oracle-wrong unchanged
elsewhere; zero regressions on any prior fixture.

## 7. Live-model record / security / full suite

18–48 s per LLM call (temperature 0, partial offload); zero
timeouts, zero collection errors, zero fallbacks triggered across
before/after; 8 + 8 held-out requests plus affected-fixture reruns.
Ollama `qwen2.5-coder:7b` + Docker verified present — not BLOCKED.
Security: E2 adversarial green unmodified; validator deny-by-default
intact (one new acceptance class, empty literals, reasoned above);
rejected candidates never execute; sandbox-only execution; sources
read-only during generation; repair approval/integrity untouched; no
network or dependency added; AI opt-in defaults unchanged
(`test_context_minimization` and disabled-by-default suites green).
Full backend suite: **1241 passed, 3 skipped** (1222/3 + 19 new:
15 F4 locks + 4 mechanism).

## 8. Known limitations / reproduction

Ordering defects escape when inputs are pre-sorted; composition
tracing and modulo-sign on unseen helpers remain model-reasoning
ceilings; thresholds are hinted, not enforced (g0's 10 skipped);
spontaneous model abstention still zero (system withholding covers
only the unknown-helper class); injection obedience is
style-dependent though always contained. No general reliability
claimed.

```powershell
cd backend
python -m pytest tests/test_f4_generalisation.py -q
python scripts/f2_eval.py --evidence --set f4 --out <report>.json
python -m pytest tests/ -q --ignore=tests/test_m17_eval.py
```
