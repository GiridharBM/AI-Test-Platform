# Experiment Plan (Controlled Experiments — Not Yet Executed)

Status: **PLANNING DOCUMENT — no experiment described here has been run.**

This plan defines controlled experiments for the Auto Testing Platform. It
builds on the existing evaluation harnesses and the previously recorded
evidence, but all entries below are **plans and hypotheses**, not results.
Do not read any hypothesis as a claimed outcome.

Evidence labels:

- **Confirmed (source)** — verified in the current repository code.
- **Recorded evidence** — previously recorded results in this repository's docs.
- **Planned** — part of this experiment plan; not yet performed.

Existing tooling this plan builds on (confirmed in source):

| Tool | Purpose | Location |
|---|---|---|
| `m17_eval.py` | Runs the real pipeline in `det` (deterministic) and `ai` modes on its fixture set in temporary copies; records per-stage seconds, AI file counts, diagnosis findings (with model), repair origin (`ai`/`det`/`none`), expected-fix match, and source-hash invariance | `backend/scripts/m17_eval.py` |
| `llm_verify.py` | Canary probe against the configured provider; records `processor`/offload evidence, VRAM samples, `eval_count`, load/eval durations; exit codes distinguish degraded outcomes | `backend/scripts/llm_verify.py` |
| `f2_eval.py` | Deterministic sandbox-execution research harness | `backend/scripts/f2_eval.py` |
| Pytest backend suite | Includes the Docker-live behavioral tests — not excluded by pytest configuration; they run when Docker is available, self-skip when it is unavailable, and were explicitly deselected in the recorded routine run | `backend/tests/` |

Recorded (historical) evidence that informs, but does not replace, these
experiments: `docs/architecture/m17d-evaluation.md`,
`e1-evaluation.md`, `e3-diagnosis-repair-evaluation.md` — see
`final-readiness-status.md` for the document map and caveats.

General rules for all questions:

- Model, endpoint, and flags must be identical across the compared
  conditions inside an experiment, changing only the declared independent
  variable.
- AI failures/timeouts must be recorded and categorized, never silently
  dropped.
- Hardware effects must be separated from model effects (critical for RQ3).
- Because temperature is fixed at 0 in the provider, most variation is
  expected from runtime/batching/load effects; repetition counts still apply.

---

## RQ1 — Test-generation effectiveness

How effectively does the platform generate tests that detect seeded software
defects?

### Hypothesis (to evaluate, not claimed)

- **H1a:** AI-assisted generation (`ATP_LLM_ENABLE_GENERATE=true` with
  `ATP_LLM_ENABLED=true`) detects a greater proportion of seeded defects than
  deterministic generation alone on the fixture corpus.
- **H1b (guard):** the generated-test validity rate (tests that pass on the
  correct, unmodified code) does not degrade beyond the pre-declared
  acceptable margin.

### Variables

| Type | Variable | Levels / definition |
|---|---|---|
| Independent | Generation mode | `det` (deterministic only) vs `ai` (deterministic + AI-assisted files) |
| Independent | Seeded-defect fixture | The harness fixture set (see dataset) |
| Dependent | Defect detection rate (per fixture) | `detected(K) / applicable(K)` — a seeded defect is detected if at least one test that fails on the defect variant passes on the correct variant |
| Dependent | Generated-test validity rate | `tests passing on correct code / tests generated and run` (separates broken generated tests from true failures) |
| Dependent | AI-file counts | Number of `test_ai_*.py` files produced |
| Dependent | Stage wall-clock | Generation stage seconds (from persisted stage history) |

### Controlled variables

Fixture content and hashes; pipeline flags other than the generation mode;
model name/quantization (one model per series); provider runtime version;
sandbox image; per-stage timeouts; the harness's own execution procedure
(same `m17_eval.py` invocation shape in both modes); machine and background
load as far as controllable.

### Dataset and sampling

- The current `m17_eval.py` harness defines **14 named fixtures**:
  `calc_correct`, `calc_op_bug`, `parity_bug`, `boundary_bug`, `multi_func`,
  `gte_bug`, `helper_interact`, `multi_branch`, `nonpython`, `empty_mod`,
  `class_only`, `wrong_expect`, `two_bugs`, `regression_trap`.
  Recorded evaluation coverage progressed from 7 fixtures (M17-D) to 11 (E1)
  to 14 (E3); the 7-fixture M17-D set is the historical baseline, **not**
  the full current harness.
- The experiment must specify and freeze a **named fixture subset** before
  collecting comparative results. For every run, record the fixture names,
  harness version or Git revision, model identity, configuration, and any
  exclusions.
- Planned expansion: add fixtures per defect class (selection/ordering, input
  handling, error/exception behavior, state leakage) until each class has at
  least two fixtures, then **freeze** the corpus (record every fixture's
  source hash). No fixture may be added or edited mid-experiment.

### Conditions

- Baseline: `det` mode — exactly the deterministic pipeline.
- AI-assisted: `ai` mode — same fixture, same flags except
  generation/discovery AI flags as declared.

### Repetitions

- **Planned:** N = 10 repetitions per (fixture × condition). Justification:
  the provider runs at temperature 0, but runtime load, model loading, and
  sandbox scheduling still vary; N is chosen so the median and interquartile
  range are stable under a pilot of N = 5 (pilot deviation observed before
  the main series determines whether N must be raised — the decision rule
  must be written down before the main series starts).
- Selection: all (fixture × condition) cells receive the same N; no
  cherry-picking of runs.

### Failure and timeout handling

- Any stage failure/timeout is recorded with its status; a run whose AI layer
  fell back to deterministic output is counted in the `ai` condition and
  flagged (`ai_fallback=true`), because intent-to-treat is the honest
  comparison.
- Provider unavailable/timeout: run continues deterministically; the warning
  is part of the record. Runs are not retried to “get a good one”; retries
  are only performed for infrastructure faults (e.g. Docker daemon restart),
  and each retry is logged with an incremented attempt number.

### Threats to validity

- Small fixture corpus; defect classes may be unevenly represented.
- Fixture defects may favor rule-based detection → weak generalization.
- Model-specific results (one model, one quantization) → no cross-model
  generalization.
- Sandbox and host load noise; first-call model load effects.
- Author bias in fixture design (the same team writes fixtures and reviews
  detection).

### Data collection and result tables

Planned per-run table (one row per fixture × condition × repetition):

| Run ID | Fixture | Mode | Rep | Detected (K) | Applicable (K) | Detection rate | AI files | Fallback? | Stage s | Notes |
|---|---|---|---|---|---|---|---|---|---|---|

Aggregate table (median [IQR] per fixture × condition) and a per-class
rollup.

### Reproducibility requirements

Record commit hash, fixture corpus hash list, provider runtime version and
model identity (name/quantization/digest if obtainable), endpoint class
(local loopback vs tunneled), all `ATP_LLM_*` values (presence only — no
secrets), sandbox image id, OS/GPU/driver, and the exact commands with modes.
Note the known gaps (see Reproducibility Gaps): the application does not
record prompts, token counts, or per-call latency; fill the manual run-record
template.

---

## RQ2 — Repair effectiveness and safety

How effectively does the platform propose, validate, and approve repairs
while preserving correctness?

### Hypothesis (to evaluate, not claimed)

- **H2a:** AI-assisted repair (`ATP_LLM_ENABLE_REPAIR=true`) increases the
  repair success rate on seeded defects compared with rule-based repair
  alone, without increasing the regression failure rate.
- **H2b (safety):** no repair is applied that passes final validation while
  reintroducing a previously passing test's failure (regression count stays
  at the recorded baseline level under both conditions).

### Variables

| Type | Variable | Levels / definition |
|---|---|---|
| Independent | Repair mode | `det` (rule-based candidates only) vs `ai` (rule-based + AI candidates in the same pool) |
| Independent | Defect class | Rule-fixable vs not-rule-fixable (the interesting case for AI) |
| Dependent | Repair success rate | `runs with ≥1 applied repair that makes the failing test pass / runs attempted` |
| Dependent | Final validation success rate | `applied repairs still passing after final validation / repairs applied` |
| Dependent | Regression failure rate | `tests that passed before and fail after an applied repair / tests that passed before` |
| Dependent | Safe refusal rate | `runs where the correct code was left unchanged although a fix was suggested / runs where suggestions were made on correct code` (a refusal is safe; an unnecessary accepted change is unsafe) |
| Dependent | Repair origin mix | `ai`/`det`/`none` per run (recorded by the harness) |

### Controlled variables

Same as RQ1 plus: approval policy must be **scripted and identical** across
conditions (e.g. approve exactly the candidate that passes all automated
gates when simulating acceptance; manual-review experiments must use two
independent reviewers with a written rubric and agreement reporting).

### Dataset and sampling

Seeded-defect fixtures from RQ1 plus a deliberate **no-repair control**: a
subset of fixtures containing only correct code — the correct outcome is no
change (measures safe refusal). Repairs always run against isolated copies;
original sources must remain hash-invariant until approval (the harness
records this).

### Conditions

- Baseline: `det` mode repair.
- AI-assisted: `ai` mode repair, same flags otherwise.

### Repetitions

N = 10 per (fixture × condition), same justification and decision rule as
RQ1.

### Failure and timeout handling

As RQ1. Additionally: candidates rejected by validation gates are counted as
“proposed but not accepted”, with the gate documented (a high proposed-count
with low accepted-count is a finding about proposal quality, not a data
loss).

### Threats to validity

- Approval-step subjectivity if manual review is used (mitigate with rubric
  and two reviewers; report agreement).
- Fix success measured by the platform's own tests — not independent proof of
  correctness; state this explicitly.
- Overfitting to fixture defect classes; same-model bias.

### Data collection and result tables

| Run ID | Fixture | Mode | Rep | Candidates proposed | Accepted | Applied | Success | Regression? | Origin | Final validation | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|

Aggregates by mode and by defect class.

### Reproducibility requirements

As RQ1, plus the approval policy document and, for manual review, reviewer
identities/roles (as permitted) and the rubric with per-candidate decisions.

---

## RQ3 — Inference performance (local RTX 5060 vs remote H200)

Once H200 access is available: how do inference latency and resource
utilization compare between the local RTX 5060 and the remote H200?

**Precondition:** H200 access is unconfirmed (see
`h200-integration-guide.md` section F). This question can only be started
after the staged plan in that document reaches Stage 3.

**Model-vs-hardware separation (required):** first compare the **same model
with the same settings** on both devices. Only after that comparison should
different models be compared — otherwise the hardware effect and the model
effect are confounded and neither can be attributed.

### Hypothesis (to evaluate, not claimed)

- **H3a (hardware):** with the same model and settings, the remote H200
  reduces per-call latency and raises GPU utilization/VRAM usage compared
  with the local RTX 5060 (which ran in *partial* offload in the recorded
  configuration).
- **H3b (model):** any additional gain from a larger model on the H200 is
  separable from the hardware effect because the same-model baseline exists.

### Variables

| Type | Variable | Levels / definition |
|---|---|---|
| Independent | Device/host | Local laptop (RTX 5060) vs remote H200 host |
| Independent | Model + quantization | Held constant for the hardware comparison; varied only in a second phase |
| Dependent | Per-call latency | Time for one provider call (canary and stage calls), cold and warm separately |
| Dependent | End-to-end stage latency | Generation/diagnosis/repair stage seconds from pipeline stage history |
| Dependent | GPU utilization and VRAM | `ollama ps` offload record; sampled `nvidia-smi` VRAM/utilization during calls |
| Dependent | Execution placement | CPU vs GPU offload percentages (recorded per call/probe) |

### Controlled variables

Same model/quantization for the hardware comparison; same runtime version
where possible; identical prompts/fixture, flags, and repetition protocol;
identical warmup policy; comparable background load; no concurrent users on
either device during the judged runs; same measurement tooling
(`llm_verify.py` for the canary; the same harness stages for end-to-end).

### Dataset and sampling

- Canary series: the fixed canary prompt in `llm_verify.py` (identical text
  both devices).
- Pipeline series: the same frozen RQ1/RQ2 fixtures and modes.
- Warmup policy (pre-declared): first call after model load is measured and
  reported separately as “cold”; judged runs discard nothing but always
  report cold and warm medians separately (recorded evidence shows cold
  canary around 22 s vs warm ~0.3–1.5 s locally — historical, not current).

### Conditions

- Baseline: local RTX 5060 (recorded configuration).
- Treatment: remote H200, **same model first**, then optional larger-model
  phase recorded as a separate series.

### Repetitions

N = 10 canary calls per device per series (report cold separately, warm
median [IQR]); N = 10 pipeline runs per device for end-to-end latency, from
the same frozen fixtures. Selection rule as in RQ1 (no cherry-picking;
outliers reported, not removed — robust statistics are used instead).

### Failure and timeout handling

Timeouts recorded per call with the effective timeout values
(`ATP_LLM_TIMEOUT_SECONDS`, connect timeout); a timeout is a data point for
the reliability comparison, not a discarded run. Fallback-to-deterministic
runs are flagged and counted. No retry-inflation: first-attempt and
retry outcomes are reported separately.

### Threats to validity

- Different runtime versions between hosts (must be recorded even if they
  cannot be equalized).
- Network latency between laptop and H200 (only exists in remote conditions)
  — report separately from model compute time where instrumentation allows;
  where it cannot be separated, say so.
- Shared H200 usage by other users (load varies) — record scheduling window
  and, if possible, single-tenant confirmation.
- Thermal/power states on both devices.
- Different quantization availability on the remote host.

### Data collection and result tables

Per-call table:

| Call ID | Device | Model | Quantization | Runtime ver | Cold/Warm | Latency s | Timeout? | Processor/offload | VRAM peak MiB | eval_count | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|

End-to-end table:

| Run ID | Device | Fixture | Mode | Generation s | Diagnosis s | Repair s | Fallback? | Notes |
|---|---|---|---|---|---|---|---|---|

### Reproducibility requirements

Record for every row: model digest/quantization, runtime version, driver,
endpoint class, all flags, prompts version (the code commit hash), and
measurement commands. **Note:** the current application does not record
token counts or per-call latency itself — `llm_verify.py` records
`eval_count`/durations only for the canary; end-to-end latency is
stage-level. This is a known gap; the run-record template captures the
missing fields manually until/unless telemetry is implemented (out of scope
here).

---

## Platform metrics catalog

Metrics used across the questions, with definitions:

| Metric | Formula / definition |
|---|---|
| Defect detection rate | `seeded defects detected / applicable seeded defects` (detected = failing test on defect variant that passes on correct variant) |
| Generated-test validity rate | `generated tests passing on correct code / generated tests executed` |
| Repair success rate | `repairs that make the target failing test pass / repair attempts` |
| Final validation success rate | `applied repairs still passing after final validation / applied repairs` |
| Regression failure rate | `previously passing tests failing after an applied repair / previously passing tests` |
| Safe refusal rate | `runs leaving correct code unchanged despite suggestions / runs with suggestions on correct code` |
| Per-call inference latency | wall time of one provider call, cold and warm reported separately |
| End-to-end pipeline latency | stage wall-clock sums from pipeline stage history (generation / diagnosis / repair) |
| GPU utilization and VRAM | sampled `nvidia-smi` values + `ollama ps` offload record during the call window |
| Model identity block | model name, quantization, digest (if obtainable), runtime name/version, generation settings |

## Reproducibility gaps (known; not to be implemented in this task)

The platform currently does **not consistently record**:

1. Prompts (constructed in code; no prompt archive) or prompt versions.
2. Model provenance on generation/repair artifacts (only diagnosis records
   the model name; generated test files carry only a `test_ai_` prefix and
   repair candidates only an operation tag).
3. Token usage / `eval_count` in application code (only the canary tool
   records it for its own calls).
4. Per-call latency inside the pipeline (stage wall-clock only).
5. Provider/runtime version and model digest in run artifacts.
6. Generation parameters per run in a persisted record (fixed in code:
   temperature 0, per-call `num_predict` constants; only caps are
   configurable).

These must be compensated by the manual run-record template below, and any
future improvement to telemetry is a separate, explicitly-scoped task.

## Manual run-record template

Copy and fill for every judged run (one record per run):

```yaml
run_record:
  date: "YYYY-MM-DD"
  experiment: "RQ1|RQ2|RQ3"
  condition: "det|ai"
  roll: "baseline|treatment"
  fixture_id: ""
  fixture_hashes: []            # every fixture file sha256
  repetition: 0                 # 1..N
  commit: ""                    # repo HEAD hash used
  flags:                        # presence only; no secrets
    ATP_LLM_ENABLED: ""
    ATP_LLM_PROVIDER: ""
    ATP_LLM_ENABLE_GENERATE: ""
    ATP_LLM_ENABLE_DIAGNOSE: ""
    ATP_LLM_ENABLE_REPAIR: ""
    ATP_LLM_ENABLE_DISCOVER: ""
    ATP_LLM_TIMEOUT_SECONDS: ""
  model:
    name: ""
    quantization: ""
    digest: ""                  # if obtainable
  runtime:
    name: "ollama"
    version: ""
  endpoint_class: "local-loopback|tunneled|remote-approved"
  host:
    device: "laptop-rtx5060|h200"
    driver: ""
    vram_mib: ""
  measured:
    cold_call_s: null
    warm_calls_s: []            # list of per-call latencies
    stage_seconds: {generation: null, diagnosis: null, repair: null}
    ai_files: null
    repair_origin: ""
    fallback_triggered: false
    regression_failures: null
    safe_refusal: null
  placement_evidence: ""        # ollama ps / VRAM sample notes
  anomalies: ""                 # retries, infra faults, timeouts
```

## Execution order (planned)

1. Freeze corpora and decision rules; write them down.
2. Run RQ1 and RQ2 on the local device (available today).
3. Complete RQ3 only after H200 access is confirmed and the staged plan in
   `h200-integration-guide.md` reaches Stage 3.
4. Archive raw run records with the analysis; report medians [IQR] and
   per-class breakdowns; disclose all exclusions with reasons.
