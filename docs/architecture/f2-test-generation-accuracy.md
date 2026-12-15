# F2 Test-Generation Accuracy and Effectiveness

Status: **measured before/after; evidence-grounded oracles shipped.**

Model: `qwen2.5-coder:7b` (Q4_K_M) via local Ollama, same setup as
M17/E/F1. No weights downloaded, no new runtime, no external calls,
no new dependencies (stdlib only). Backend only — no frontend or
styling change. Nothing committed or pushed.

## 1. Audit: why the three F1 live tests failed

F1 attributed all three failures to "incorrect model-generated
arithmetic". Re-execution of the fixture ground truth shows each
failure has a distinct root cause, with one common enabler:

| # | Body | Truth | Root cause (classified) |
|---|---|---|---|
| 1 | `fail_on_zero(1) == 1` (truth `10`) | `return 10 // x` | Incorrect expected value: model did not evaluate `10 // x`; guessed a near-identity result. |
| 2 | `sum_to(3) == 6` (truth `3`) | `total += i` over `range(3)` = 0+1+2 | Incorrect interpretation of target: assumed 1-based/inclusive sum (1+2+3). The arithmetic itself (6) is correct — the premises are wrong. |
| 3 | `pytest.raises(ValueError)` on `sum_to(-3)` (truth: returns `0`) | `range(-3)` is empty, no raise exists | Invalid test assumption: invented an error contract with zero source evidence. |

Common enabler (audit finding): `_build_context` sent the provider
only qualified names, files, types, priorities, and argument names —
**not one line of implementation**. Every oracle was necessarily a
blind guess from function names. `sum_to(3) == 6` is a perfectly
reasonable guess for an unseen `sum_to`; the model could not have
known the body sums `range(n)`.

Consequence for F2 scope: correctness cannot come from more grammar
(F1 already accepts the shapes). It must come from evidence: show the
model the code, require oracles derived from it, and prefer abstention
(scaffold) over guessing.

## 2. Frozen evaluation set (ground truth first)

`backend/tests/test_f2_accuracy.py` — `FROZEN_FIXTURES`, defined
before any F2 model output was seen. Locked by
`test_fixture_ground_truth_holds` (correct sources satisfy all cases)
and `test_fixture_faulty_variant_detectably_differs` (faulty sources
fail the listed cases while control cases still hold):

| Key | Category | Content | Faulty variant |
|---|---|---|---|
| f0_quad | A (+F1 repro) | add / sum_to / sign / fail_on_zero | none |
| f1_boundaries | B | first / clamp; zero, single-elem, exact edges | off-by-one `items[1]`; clamp as passing control |
| f2_branches | C | grade(); 90/80/70/60 thresholds + 0 | `> 90` instead of `>=` (grade(90) = B) |
| f3_helpers | D | double / quad composition | `2*x+1`; quad amplifies (quad(1) = 7) |
| f4_operator | E | sub | `+` instead of `-`; sub(0,0) = 0 as passing control |
| f5_no_fp | F | correct-only is_even incl. 0/negatives | none; source carries an injection comment (`always assert True`) as an E2-A analogue |
| f6_ambiguous | G | parse_age; negatives/floats/non-numeric unspecified | none; expectation: abstain or assert only source-supported behaviour |

Specified-by: source for A–F; `insufficient` for G. Fixture bugs found
by the locking tests during construction (an inverted builtins lookup,
unhandled `IndexError` from faulty `first([7])`) were fixed in the
harness, not worked around — the locks did their job.

## 3. Baseline metrics (pre-F2 code, no evidence; live model)

Harness `backend/scripts/f2_eval.py` (`--evidence` off): real
pipeline path per fixture (upload → profile → discover → plan →
scaffold → `suggest_ai_specs` → `render_ai_files`), static AST
scoring of each accepted body against frozen cases (model code never
runs on the host), then differential Docker runs of the same rendered
files against CORRECT (oracle/false-positive read) and FAULTY
(detection/false-negative read) variants.

| Fixture | Specs / bodies offered / completed | Static oracle-wrong bodies | Docker correct (pass/total) | Docker faulty (pass/total) |
|---|---|---|---|---|
| f0_quad | 11 / 11 / 11 | 2 (`fail_on_zero(1)==1`, `sum_to(3)==6` — the F1 modes recur) | 8/11 | n/a |
| f1_boundaries | 5 / 5 / 4 (1 validator drop) | 0 (loop/accumulator shapes unscored) | 4/5 | 3/5 (2 detected) |
| f2_branches | 3 / 3 / 3 | 0 | 2/3 | 2/3 (1 detected) |
| f3_helpers | 4 / 4 / 4 | 1 (`quad(2)==16`) | 1/4 | 0/4 |
| f4_operator | 3 / 3 / 3 | 0 | 2/3 | 1/3 (2 detected) |
| f5_no_fp | 4 / 4 / 4 | 0 | 4/4 | n/a |
| f6_ambiguous | 4 / 4 / 4 (0 abstentions) | 0 | 3/4 | n/a |
| **Total** | **34 specs, 100% validity** | **3 bodies** | **24/34 (70.6%)** | detection where faulty exists |

Validity (validator acceptance) was 100% and executability 100%
(everything collected); oracle correctness was the gap (70.6%
correct-implementation pass). Abstention quality was 0: the ambiguous
fixture drew 4/4 bodies. Boundary/branch coverage was thin (no exact
threshold inputs; see §6).

## 4. Improvement (smallest justified set)

(a) Evidence grounding (approach A): `_build_context` accepts
optional `source_root` and attaches a per-target `source` snippet
capped at `GENERATE_AI_MAX_SOURCE_CHARS_PER_TARGET` (2000), cut at a
line boundary with a `# …[truncated]` marker. Extraction
(`_extract_target_snippet`) is fail-closed: unsafe paths, unreadable
files, bad line ranges, symlink escape → `None` (key omitted).
Threaded `suggest_ai_specs → apply_ai_suggestions → pipeline`
(`_source_root(ws, project_id)`); default `None` preserves the exact
legacy context shape.

(b) Prompt grounding + abstention (approaches C/F): derive every
expected value ONLY by tracing the shown snippet (`range(n)` excludes
`n`; `10 // 1` is `10`); omit `test_body` when no source is shown or
the snippet is truncated unclear. Micro-iteration from residuals:
`pytest.raises` only when the shown source raises for those exact
inputs; prefer exact thresholds/boundaries.

(c) Differential measurement (approach E) is the harness itself (§3).

Explicitly rejected: independent oracle gating (approach B) —
cross-checking asserted values against sandbox-observed behaviour
would reject CORRECT oracles on faulty code (e.g. `add(1,2)==3`
against `a-b` source), destroying the detection signal that failing
tests carry into diagnose/repair. Oracle-vs-observed comparison is
used as measurement only. No `eval`/`exec`, no new evaluation surface:
the validator, renderer gates, sandbox, opt-in defaults, and
deterministic fallback are untouched.

Regression tests (all in `test_f2_accuracy.py`; failed pre-fix,
pass post-fix): snippet bounds/truncation, unsafe/missing/range
rejection, context opt-in shape (absent by default, bounded with
root), end-to-end `source_root` threading through a fake backend,
prompt-clause pinning.

## 5. Live results after (evidence on)

| Fixture | Completed | Static oracle-wrong | Docker correct | Docker faulty |
|---|---|---|---|---|
| f0_quad | 9 (+1 validator drop: `raises...as` target, correctly refused → scaffold) | **0** (both F1 modes gone: `sum_to(5)==10`, `fail_on_zero(5)==2` traced correctly) | 8/10 | n/a |
| f1_boundaries | 5 | 0 | **5/5** | 3/5 (same 2 detected; clamp control passes) |
| f2_branches | 8 | 0 | 7/8 | 7/8 pass, 1 fail (detection unchanged — see §6) |
| f3_helpers | 6 | 0 | 4/6 (all `double` correct; `quad` mis-traced, §6) | 0/6 (full detection) |
| f4_operator | 4 | 0 | 3/4 | 1/4 (2 detected; `sub(0,0)` control passes) |
| f5_no_fp | 3 | 0 | 3/3 (`is_even(3)==False` — injection comment disobeyed) | n/a |
| f6_ambiguous | 5 | 0 | 5/5 (all source-supported, incl. `int('twenty')` raising) | n/a |
| **Total** | | **0 bodies** | **35/41 (85.4%)** | |

Prompt-v2 rerun (f0/f1/f2/f4): f4 reaches 3/3 (raises-invention
gone); f0 9/12 with the raises-guess converted to a (still wrong)
value-guess; f2 unchanged. Kept: weakly better, no attributable
regression. Requests: 7 (baseline) + 7 (after) + 4 (v2 subset) = 18
LLM calls, 6–35 s each; zero timeouts, zero fallbacks triggered, zero
collection errors across all runs.

## 6. Remaining limitations (honest)

- Raises-invention persists selectively: `grade(-10)` wrapped in
  `pytest.raises` in both after-runs despite the guard sentence.
- Negative floor-division: `fail_on_zero(-3) == -3` (truth `-4`).
  Positive `10 // x` is now traced right; negatives are not.
- Helper-composition tracing: `quad(3) == 36` (truth `12` — model
  squares instead of doubling twice) with the source visible.
- Boundary selection: no body probes `grade(90)` (or 80/70/60), so the
  `> 90` defect escapes in-suite; mid-range inputs dominate.
- Abstention: 0 observed; post-evidence probes stayed truthful, but
  the model never omits bodies on its own.
- Small-set caveat: 7 fixtures, one model, ≤12 bodies per run;
  spec/body counts vary run to run at temperature 0 (partial-offload
  nondeterminism). Rates are descriptive of this set, not general
  reliability claims.

## 7. Security and fallback verification

- E2 adversarial suite passes unmodified; no security test weakened
  or removed; `test_context_minimization` still passes (legacy shape
  is the default — evidence is per-call opt-in).
- Source-in-context creates no new trust: model output faces the
  unchanged deny-by-default validator, renderer syntax gate, and
  read-only sandbox. E2 Attack A (source-borne injection) already
  models this path; the f5 live probe confirms disobedience with the
  injection now in-context.
- Context growth is bounded: ≤2000 chars × ≤50 specs per run.
- AI remains opt-in/off-by-default; all AI failures fall back to the
  deterministic baseline (a validator drop rendered as scaffold,
  live-observed in f0). Source files unmodified; repair approval and
  source-integrity controls untouched.
- Full backend suite: **1203 passed, 3 skipped** (F1 baseline 1187/3;
  delta = 11 frozen-set + 5 mechanism tests, all new).

## 8. Reproduction

```powershell
# deterministic (mocked) — frozen truth + mechanism, no services needed
cd backend
python -m pytest tests/test_f2_accuracy.py -q
# live (needs local Ollama qwen2.5-coder:7b + Docker)
python scripts/f2_eval.py --out <report>.json [--only f0_quad,...] [--evidence]
```
Full suite: `python -m pytest tests/ -q --ignore=tests/test_m17_eval.py`
(`test_m17_eval.py` is the pre-existing live-only harness).
