# AI Inference Architecture

Status: **IMPLEMENTED (M17-A/B/C/D/E1) — optional and disabled by default**

This document describes the local, provider-independent AI inference layer for
the AI Test Platform. The deterministic pipeline is the default; with AI flags
off, behavior is unchanged. Local inference runs through a loopback-only Ollama
sidecar and is validated before use. No external or cloud AI calls are made.

H200/DGX B200 integration is not implemented; see
[GPU Architecture](gpu-architecture.md) and
[M17 DGX B200](../milestones/M17-dgx-b200.md).

## AI Inference Layer

### Architecture

```
┌─────────────────────────────────────────┐
│ Application Layer                       │
│  ┌──────────┐  ┌──────────┐  ┌────────┐│
│  │ Diagnose │  │ Improve  │  │ Future ││
│  │ (M7)     │  │ (M8)     │  │        ││
│  └────┬─────┘  └────┬─────┘  └───┬────┘│
│       │              │            │      │
│  ┌────▼──────────────▼────────────▼────┐│
│  │ AI Inference API                    ││
│  │  - analyze(context) -> findings     ││
│  │  - suggest_fix(context) -> patches  ││
│  └─────────────────┬──────────────────┘│
│                    │                    │
│  ┌─────────────────▼──────────────────┐│
│  │ Model Server (local)               ││
│  │  - PyTorch + HF Transformers       ││
│  │  - GPU acceleration (CUDA)         ││
│  │  - Batch inference                 ││
│  └────────────────────────────────────┘│
└─────────────────────────────────────────┘
```

### Interface

The AI inference layer exposes a simple interface:

```python
class AIInference:
    def analyze(self, context: str) -> PotentialBug | None:
        """Analyze test failure context and suggest potential bugs."""
        ...

    def suggest_fix(self, context: str, findings: list[Finding]) -> list[Patch]:
        """Suggest code fixes based on failure analysis."""
        ...
```

### Implementation Strategy

1. **Deterministic core first** — existing M7/M8 deterministic logic remains
2. **AI supplementation** — AI findings are added alongside deterministic findings
3. **Fallback** — if AI inference fails, deterministic results are returned
4. **Opt-in** — AI inference is controlled by `DIAGNOSIS_AI_ENABLED` / `IMPROVE_AI_ENABLED` flags (default: False)

## Privacy Model

- **Local inference only** — no external API calls
- **No data logging** — inference inputs/outputs are not persisted beyond the request
- **Model isolation** — each inference request is independent
- **Audit trail** — inference usage is logged for monitoring

## Model Selection

Planned models for coding tasks:

- **CodeLlama** — Meta's code-specific LLM
- **StarCoder** — BigCode's open-source coding model
- **DeepSeek-Coder** — DeepSeek's coding model
- **Qwen2.5-Coder** — Alibaba's coding model

Selection criteria:

1. Must run locally (no API dependency)
2. Must support the target languages (Python, Java, JS/TS)
3. Must fit in available GPU memory
4. Must produce structured output

## Status

**M17-A (implemented): provider interface only**

- `backend/app/agents/llm.py` now defines the provider protocol
  (`InferenceBackend`: `analyze` / `suggest_tests` / `suggest_fix`), explicit
  backend registration, strict result validation, and a bounded per-call
  timeout. Disabled by default (`ATP_LLM_ENABLED=false`, provider `none`).
- No backend is registered, no model is loaded, and no GPU inference exists:
  enabling AI without a backend fails safe through the existing deterministic
  fallbacks. The runtime arrives in M17-B as a separate sidecar process.

**M17-B (implemented): Ollama sidecar runtime**

- Runtime: existing local Ollama 0.40.2 (`ollama serve`, separate OS process)
  + `qwen2.5-coder:7b` (7.6B, Q4_K_M, 4.7 GB). Selected because it was already
  installed with weights local — no new stack, no download; automatic CUDA
  offload fits 8 GB VRAM; loopback HTTP needs no new dependencies.
  Rejected: llama.cpp server binary (second stack, nothing gained — Ollama
  embeds it), transformers+torch in-worker (breaks process isolation; fp16
  7B ≈ 14 GB exceeds VRAM; bitsandbytes is Windows-hostile), vLLM
  (Linux-only, heavier, absent).
- Provider: `backend/app/inference/` (`ollama_backend.py`, `gpu.py`,
  `registration.py`) implementing the M17-A protocol over loopback-only HTTP
  (non-loopback endpoints rejected at construction). Fail-safe startup hook
  in `app/main.py` registers only when explicitly configured; stages unwired.
- Verification: partial GPU offload confirmed — see
  `m17b-gpu-verification.md` (`ollama ps`: 8%/92% CPU/GPU; canary verbatim;
  warm ≈ 0.3–1.5 s). Honestly labelled partial, never full-GPU.

**M17-C1 (implemented): AI-assisted test generation**

- Gating: `ATP_LLM_ENABLED` (master, env) AND `GENERATE_AI_ENABLED`
  (stage flag, code-only default `False`, max 50 specs per run). Disabled by
  default; deterministic generation is byte-identical when off or on failure.
- Flow: `app/services/ai_testgen.py` (`suggest_ai_specs` →
  `render_ai_files` → `apply_ai_suggestions`, the single integration point
  called from pipeline `_exec_generate`) sends only target identities and
  signatures to the provider — never file contents. Suggestions are
  schema-validated (`TestSpec`), grounded in the codemap, identifier-checked,
  prose-sanitized, capped, and rendered with the deterministic renderer into
  separate `test_ai_*.py` files behind an `ast.parse` syntax gate.
- Safety: raw model text is never written or executed; AI files face the
  unchanged sandbox execution; every failure mode yields the deterministic
  baseline plus a stage-history warning. AI diagnosis and AI repair remain
  future stages and are not wired.

**M17-C1 enhancement (implemented): complete AI test bodies**

- `TestSpec` gained optional `test_body` (function-body statements only).
  Bodies render only after strict AST validation (allowlist walker,
  deny-by-default): flat assignments/asserts over grounded targets and a
  fixed side-effect-free builtin set; every assert needs a concrete
  non-trivial expected value and must not be tautological; no imports,
  attribute access, loops, nesting, or I/O. Scope: sync function targets,
  pytest only — anything else falls back to scaffolds with a warning.
- Rendering reuses deterministic imports/scaffolds; completed and scaffold
  functions share `test_ai_*.py` files behind size caps and a syntax gate.
  Oversized/truncated/non-string bodies fall back safely.
- Live result (local Qwen2.5-Coder 7B): 6/6 specs accepted with 3–5
  complete bodies; completed tests passed on correct code and precisely
  detected an injected `add` defect (sub tests stayed green).

**M17-C2 (implemented): AI-assisted failure diagnosis**

- Gating: `ATP_LLM_ENABLED` (master, env) AND `DIAGNOSIS_AI_ENABLED`
  (stage flag, code-only default `False`); both default off. The
  `diagnose.py` call site now routes through `app/services/ai_diagnose.py`
  instead of calling the provider directly.
- Context: bounded (`DIAGNOSE_AI_MAX_FINDINGS=10`) failure identities,
  truncated messages, and deterministic source links — no source contents,
  no tracebacks. Project code and test output are treated as untrusted
  data; the backend prompt frames them as such and forbids invented paths.
- Validation: schema shape, 2000-char text caps, `source_file` grounded in
  codemap modules (purely structural, no filesystem access), normalized
  `line_span`. Drops, timeouts, and outages yield the deterministic result
  plus a stage-history warning; the diagnose stage itself stays successful.
- Facts vs hypotheses: deterministic findings are never modified; provider
  output lands only in `potential_bugs` with the model name recorded.
- Live result (local Qwen2.5-Coder 7B, 8%/92% CPU/GPU): real assertion
  failure triaged to grounded `calc.py` with a useful explanation in
  ~14 s; no invented identities; bogus-provider and forced-timeout
  fallbacks verified live with findings intact.

**M17-C3 (implemented): AI-assisted repair candidates**

- Gating: `ATP_LLM_ENABLED` (master, env) AND `REPAIR_AI_ENABLED`
  (stage flag, code-only default `False`; max 3 candidates per run).
  Disabled by default; deterministic repair byte-identical when off.
- Flow: `app/services/ai_repair.py` (`suggest_ai_candidates`, the single
  integration point called from `repair_from_artifacts`) sends per-target
  identity, current function lines, and failing-test identities — never
  whole files. Suggestions become `RepairCandidate` objects only after:
  same-file scoping, containment resolution, single-line
  before (exact match in the target span, unique) / after, size caps, and
  confidence clamping. They join the deterministic pool and face the
  identical isolated-copy validation, failing→passing acceptance with
  regression checks, human approval, before-match integrity, and final
  validation. Duplicate patch text dedupes to the deterministic entry.
- Live result (local Qwen2.5-Coder 7B, 8%/92% CPU/GPU): model proposed 2
  suggestions for a real `a-b`-vs-`a+b` defect — one accepted (textually
  identical to the deterministic fix, deduped), one multi-line `after`
  refused by the validator; deterministic candidate validated, explicitly
  approved, final validation passed, source fixed. Bogus-provider fallback
  verified live with the deterministic flow and source intact.

**M17-D (implemented): evaluation, hardening, release readiness**

- Feature flags: master `ATP_LLM_ENABLED` plus per-stage
  `ATP_LLM_ENABLE_DIAGNOSE` / `ATP_LLM_ENABLE_GENERATE` /
  `ATP_LLM_ENABLE_REPAIR` — all default off, all backward-compatible.
  Every AI stage fails safe to its deterministic baseline with a warning.
- Hardening from live evidence: no-op patches rejected at suggestion time
  (they burned bounded validation attempts); blocked-path warnings now
  preserved instead of discarded.
- Evaluation: 7-fixture harness (`backend/scripts/m17_eval.py`) comparing
  deterministic vs AI-assisted runs — full results, methodology, and
  reproduction in `m17d-evaluation.md`. Headline: one genuine
  AI-originated repair (`n%2==1`→`n%2==0`, validated, approved, final
  passed) on a fixture the deterministic rule cannot fix; zero repair
  false positives; partial (never full) GPU offload throughout.
- Known limitations: 7 fixtures prove nothing general; bodies limited to
  straight-line asserts; file-level (not line-level) diagnosis; validator
  conservatism refuses weak-but-plausible outputs; cross-file and
  multi-line repairs out of scope.

## Status

**Implemented through M17-D plus E1** (interface, sidecar runtime, three
assisted stages, evaluation, expanded fixtures). Remaining future work
(multi-language, line-level diagnosis, broader repair classes) is tracked
as limitations above, not as planned milestones here.

**E1 (implemented): evaluation expansion**

- Per-stage env opt-ins (`ATP_LLM_ENABLE_DIAGNOSE` / `GENERATE` /
  `REPAIR`), all default off, backward-compatible; config-test
  hermeticity list extended to cover all `ATP_LLM_*` vars.
- Harness (`backend/scripts/m17_eval.py`) extended: 4 new fixtures
  (comparison-boundary, cross-function helper, must-reject multi-line,
  non-Python abstention) plus machine-gradable signals (`diag_det_hit`,
  `diag_ai_grounded`, `repair_origin`, `fix_matches_expected`).
- Results in `e1-evaluation.md`: second independent AI-originated repair
  (`mul(n,n+1)`→`n*n`, exact expected match, validated, approved, final
  passed); must-reject case held with zero regressions; no-op guard and
  truncation guard both fired live; zero repair false positives.

**E3 (implemented): diagnosis & repair evaluation**

- Fixtures `wrong_expect` (wrong test on correct code), `two_bugs`
  (sequential multi-defect), `regression_trap` (contradictory tests);
  harness gained per-defect grading, second repair rounds, and real
  source-hash invariance checks. Results in `e3-diagnosis-repair-
  evaluation.md`: no false-positive repair on correct code; sequential
  multi-defect repair works; regression trap held with the passing test
  unbroken; second AI-originated repair class confirmed via E1 regrade.
- No application-code change was justified by the measurements; the
  diagnosis-linker recall gap is documented, not patched.
