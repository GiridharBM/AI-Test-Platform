# H200 Integration Guide (Planning — Not Implemented)

Status: **PLANNING DOCUMENT — no H200 integration exists in this repository.**

This document prepares a future integration of a remote NVIDIA H200 inference
host. It is based on the actual source code in this repository, the existing
documentation, and previously recorded evidence. Nothing in this document has
been executed or verified against an H200 system.

Evidence labels used throughout:

- **Confirmed (source)** — verified in the current source code.
- **Recorded evidence** — previously recorded results in this repository's
  docs or audits; historical, not necessarily current.
- **Proposed** — a plan, not an implementation.
- **Unknown** — requires confirmation from college faculty or IT.

---

## A. Current architecture

Topology (confirmed in `compose.yaml`, `docs/deployment/deployment.md`):

| Component | Role | Location |
|---|---|---|
| Frontend (nginx SPA, host :5173) | UI; proxies `/api`, `/health`, `/ready` to `backend:8000` | `frontend/`, `frontend/nginx.conf` |
| FastAPI backend (host :8000) | API + pipeline; single uvicorn worker | `backend/app/main.py`, `backend/app/api/projects.py` |
| Pipeline orchestrator | Stage sequencing, gates, persistence | `backend/app/services/pipeline.py` |
| Docker sandbox runner | Executes generated tests in `testrunner` containers (`--network none`, read-only, non-root) | `backend/app/execution/runner.py` |
| Inference registry | Provider-independent seam | `backend/app/agents/llm.py` |
| Ollama provider | Talks to a local Ollama process over loopback HTTP | `backend/app/inference/ollama_backend.py` |
| GPU probe | `nvidia-smi` visibility + advisory VRAM gate | `backend/app/inference/gpu.py` |
| Startup registration | Registers the configured provider when explicitly enabled | `backend/app/inference/registration.py` (called from `app/main.py` lifespan) |

### Deterministic core vs optional AI-assisted stages

The pipeline is **deterministic by default**. Every AI stage is opt-in and
additive; its failure always degrades to the deterministic result plus a
stage-history warning.

| Stage | Deterministic (always) | Optional AI-assisted layer | Source |
|---|---|---|---|
| Plan / discovery | Scaffold-free codemap-based test plan; rule-based risk scoring | Advisory high-risk target notes appended to plan warnings (specs never modified) | `backend/app/services/test_planner.py`, `ai_discovery.py` |
| Generate | Template renderer producing the baseline test files | Additional `test_ai_*.py` files: provider proposes `TestSpec`s, grounded in the codemap, AST-validated, rendered by the **same deterministic renderer**; raw model text is never written or executed | `backend/app/services/pipeline.py` (`_exec_generate`), `ai_testgen.py` |
| Execute | Docker sandbox execution | None | `backend/app/execution/runner.py` |
| Diagnose | Rule-based failure classification, fingerprinting, structural codemap linkage | At most one validated triage hypothesis appended to `potential_bugs` (with the model name recorded); deterministic findings unchanged | `backend/app/agents/diagnose.py`, `ai_diagnose.py` |
| Improve / retest | Template-based regeneration and re-execution | None (no AI wiring) | `backend/app/services/improvement.py`, `retest.py` |
| Repair | Rule-based candidate builders, isolated-copy sandbox validation, regression checks | Provider proposes bounded single-line candidates that join the **identical pool and gates**: validation, human approval, before-match integrity, final validation | `backend/app/services/repair.py` (AI block), `ai_repair.py` |

### Gating (confirmed in `backend/app/core/config.py`)

- Master switch `ATP_LLM_ENABLED` (default `False`) plus provider
  `ATP_LLM_PROVIDER` (default `none`; only `ollama` is supported).
- Per-stage flags, all default `False`: `ATP_LLM_ENABLE_DISCOVER`,
  `ATP_LLM_ENABLE_GENERATE`, `ATP_LLM_ENABLE_DIAGNOSE`,
  `ATP_LLM_ENABLE_REPAIR`.
- With `ATP_LLM_ENABLED=false`, each AI entry point returns `None`
  immediately and no backend is contacted (`backend/app/agents/llm.py`).

### What the AI layer is allowed to do

All provider methods are data-only (`llm.py` protocol docstring): they return
suggestion mappings and can never write files, run validation, or modify
pipeline state. Every value is re-validated in-process; applying anything
still goes through the existing approval and sandbox gates.

---

## B. Current local inference setup (recorded configuration)

The following is the **previously recorded** local configuration. It is
historical evidence, not a current status claim.

| Item | Recorded value | Source |
|---|---|---|
| Runtime | Ollama 0.40.2, separate OS process (`ollama serve`) | `docs/architecture/m17b-gpu-verification.md` |
| Model | `qwen2.5-coder:7b` — 7.6B, Q4_K_M, 4.7 GB (per `ollama show`) | `docs/architecture/m17b-gpu-verification.md` |
| GPU | NVIDIA GeForce RTX 5060 Laptop GPU, driver 591.97, 8151 MiB | `docs/architecture/m17b-gpu-verification.md` |
| Offload | partial: `8%/92% CPU/GPU` per `ollama ps` | `docs/architecture/m17b-gpu-verification.md` |
| Recorded stage results | C1 generation, C2 diagnosis, C3 repair live runs | `docs/architecture/ai-inference.md` |
| Recorded evaluations | M17-D: 7-fixture baseline; E1: 11 fixtures; E3: 14 fixtures. The current harness defines 14 named fixtures — the 7-fixture baseline is historical, not the full current harness | `docs/architecture/m17d-evaluation.md`, `e1-evaluation.md`, `e3-diagnosis-repair-evaluation.md` |

Code behavior relevant to interpreting these numbers (confirmed in source):

- **Application GPU detection** (`backend/app/inference/gpu.py`) runs
  `nvidia-smi` to report GPU name/driver/VRAM and applies an **advisory**
  VRAM gate (`ATP_LLM_MIN_VRAM_MB`, default 4096; `0` disables). It never
  loads models and never controls GPU usage.
- **Actual model GPU offload** is decided entirely by the Ollama process.
  The application cannot force, verify, or guarantee offload from code.
- A fast response is **not** evidence of GPU use. Only offload records
  (`ollama ps`, VRAM sampling) distinguish full/partial/CPU execution —
  this is why `backend/scripts/llm_verify.py` exists and records
  `processor`, VRAM samples, `eval_count`, and load/eval durations.
- `OllamaBackend.ensure_model()` only reports what the operator must run;
  it never downloads or pulls models (`ollama_backend.py`).

> The measurements in the table above were recorded on 2026-10-13 on one
> machine. They must not be presented as current measurements.

---

## C. Integration option 1 — SSH tunnel (no code change)

The existing provider accepts **loopback, plain-HTTP endpoints only**
(`validate_endpoint` in `backend/app/inference/ollama_backend.py`: host must
be `localhost`, `::1`, or `127.*`; scheme must be `http`; credentials in the
URL are rejected).

Conditions under which the existing provider could reach a remote Ollama
service unchanged:

1. The backend runs **bare-metal** on the same machine that holds the
   tunnel's local end (the loopback allowlist is evaluated inside the
   backend process).
2. An approved tunnel (e.g. an SSH local port-forward configured by IT)
   maps a local loopback port to the remote Ollama service, so the remote
   service appears at `http://127.0.0.1:<port>`.
3. The remote side actually serves the native Ollama API (`/api/tags`,
   `/api/generate`) and the approved model is already present there.
4. Configuration is set via environment variables only:
   `ATP_LLM_ENABLED=true`, `ATP_LLM_PROVIDER=ollama`,
   `ATP_LLM_ENDPOINT=http://127.0.0.1:<port>`, `ATP_LLM_MODEL=<model>`.

Containerized-backend caveats (confirmed in `compose.yaml`):

- The compose backend receives **no `ATP_LLM_*` variables**. Its environment
  block passes workspace/runtime settings only (`ATP_WORKSPACE_DIR`,
  `TMPDIR`, `ATP_BACKEND_HOST`, `ATP_BACKEND_PORT`, `ATP_TESTRUNNER_IMAGE`);
  Docker-socket access is provided as a bind mount, not an environment
  setting. AI stages are off in the containerized deployment as shipped.
- Inside the backend container, `127.0.0.1` is the container itself — a
  tunnel established on the host is **not** reachable at the container's
  loopback address. Names such as `host.docker.internal` would also be
  rejected by the loopback allowlist.
- Compose configuration is **not changed by this plan**; using the tunnel
  path in a containerized topology would require a separate decision (for
  example running the backend bare-metal, or an approved adapter per
  Option 2).

**Do not assume SSH access, tunneling permission, or any open port exists.**
All of that must be confirmed with faculty/IT first (section F).

---

## D. Integration option 2 — remote inference provider (small adapter)

A new provider adapter is required when at least one of the following holds:

- the approved endpoint is **not loopback** (direct remote hostname/IP);
- the approved service requires **TLS** (https) or HTTP authentication;
- the approved service does **not** expose the native Ollama API (for
  example an OpenAI-compatible server such as vLLM/TGI with a different
  request/response shape).

Compatibility work such a adapter would need:

1. Implement the `InferenceBackend` protocol (`analyze`, `suggest_tests`,
   `suggest_fix`, plus `suggest_targets` for discovery) as a new module,
   returning the same data-only shapes the current validation expects.
2. Register it in `SUPPORTED_PROVIDERS` (`backend/app/inference/registration.py`)
   and select it with `ATP_LLM_PROVIDER=<name>`.
3. Add explicit configuration for the approved network path: endpoint,
   TLS settings/certificate trust, authentication mechanism (as approved by
   IT), and timeouts. No such configuration exists today.
4. Preserve the existing request bounds (prompt caps, per-call timeout, outer
   timeout) and payload validation. The adapter must not change any
   downstream validation.

**Unchanged safety gates (must remain exactly as they are today; confirmed in
source):**

- Generation: codemap grounding, `TestSpec` validation, AST body allowlist,
  deterministic renderer, `ast.parse` syntax gate; raw model text never
  written or executed.
- Diagnosis: hypothesis validation, size caps, codemap grounding; one
  hypothesis at most; deterministic findings never modified.
- Repair: same-file scope, exact-unique `before` match, single-line patches,
  size caps; candidates join the deterministic pool and face isolated-copy
  sandbox validation, regression checks, human approval, before-match
  integrity, and final validation.

---

## E. Laptop vs H200 architecture — PROPOSED (not implemented)

**PROPOSED** target shape: the application, project workspace, and Docker
sandbox execution stay on the laptop; only inference requests travel to the
approved remote service. This requires an approved, permitted network path
and either Option 1 (tunnel, bare-metal) or Option 2 (adapter).

```mermaid
flowchart LR
    subgraph LAPTOP["Laptop (application host) - unchanged"]
        UI["Frontend nginx :5173"] --> BE["FastAPI backend :8000<br/>pipeline + workspace"]
        BE --> SB["Docker sandbox<br/>testrunner containers"]
        BE --> REG["Inference registry<br/>app/agents/llm.py"]
        WS[("Project workspace<br/>.meta artifacts")]
        BE --- WS
    end

    subgraph REMOTE["Approved remote inference host (PROPOSED, not implemented)"]
        SVC["Approved inference server<br/>(Ollama or approved API)"]
        H200[("NVIDIA H200 GPU")]
        SVC --> H200
    end

    REG -. "Option 1: SSH tunnel<br/>loopback http (bare-metal only)" .-> SVC
    REG -. "Option 2: adapter<br/>approved protocol/TLS/auth" .-> SVC
```

Legend: solid lines exist today; dashed lines are **proposals** requiring
faculty/IT confirmation. All workspace writes, test execution, and approval
gates remain local to the laptop regardless of option.

---

## F. Questions for faculty/IT

| # | Question | Why it matters |
|---|---|---|
| 1 | What H200 infrastructure exists, and what is its hostname? | Basic targeting information |
| 2 | Is access via SSH, VPN, job scheduler, or a hosted HTTP endpoint? | Determines Option 1 vs Option 2 feasibility |
| 3 | Which inference server software is approved/installed (Ollama, vLLM, TGI, other)? Which API protocol? | The current provider speaks only the native Ollama API |
| 4 | Are we permitted to install software or download model weights on the H200 host? | `OllamaBackend` never pulls models; someone must provision the runtime and weights |
| 5 | Are CUDA, NVIDIA drivers, and the required container/runtime tooling present and supported? | Prerequisite for any GPU inference |
| 6 | Authentication, TLS termination, allowed ports, and network restrictions? | Current provider: plain http, no auth, loopback only |
| 7 | What are the GPU allocation, scheduling, and usage limits (shared vs dedicated, time windows)? | Affects experiment design and repetition counts |
| 8 | Which models and licenses are approved and available (exact names, quantization, digests)? | Model identity must be recorded for research validity |
| 9 | What are the logging, retention, and data-handling policies for request content? | Prompts contain source snippets (section G) |
| 10 | Is remote inference for this project permitted at all, and under what conditions? | Gate for the entire plan |

---

## G. Security and privacy

What can leave the laptop when remote inference is used (confirmed in
source; all payloads are deliberately bounded):

- **Generation:** target identities/signatures plus bounded **source
  snippets** (with truncation markers) and boundary hints
  (`GENERATE_AI_MAX_SOURCE_CHARS_PER_TARGET`,
  `GENERATE_AI_MAX_CONTEXT_EVIDENCE_CHARS`).
- **Diagnosis:** failure identities, truncated messages, and deterministic
  source **links** — no source contents, no tracebacks.
- **Repair:** the target function's **current source lines** (needed for a
  verbatim `before`), target identity, and failing-test identities — never
  whole files.

Consequences:

- The current implementation's privacy framing is **local-only** (the Ollama
  backend module states that nothing is ever sent off-host, and non-loopback
  endpoints are rejected at construction). **That guarantee would need to be
  formally revised and re-approved before any remote use.**
- Project source code would leave the laptop in the prompts described above.
  Whether that is acceptable depends on the college's data-handling policy.
- Do **not** claim remote requests are private, encrypted, or unlogged unless
  the college confirms TLS, authentication, and retention policies in
  writing.
- Existing safeguards that stay in force: prompts are bounded and treated as
  untrusted data by the provider-side prompt wording; model output is
  re-validated; nothing model-generated is executed without the deterministic
  validation and sandbox path.

---

## H. Safe staged integration plan (PROPOSED — none of this has been executed)

| Stage | Goal | Exit criterion | Status |
|---|---|---|---|
| 0 | Obtain faculty/IT confirmation (section F) | Written answers to all questions; explicit permission | Not started |
| 1 | Verify the approved service and access method | A documented, permitted path (tunnel or endpoint) reachable per policy | Not started |
| 2 | Test inference with a harmless canary prompt | The canary round-trips correctly; no project data sent | Not started |
| 3 | Verify model identity and hardware utilization | Model name/digest/quantization recorded; offload evidence captured (e.g. `llm_verify.py`-style evidence) | Not started |
| 4 | Integrate through the smallest supported path | Option 1 (no code change) preferred when permitted; otherwise the Option 2 adapter | Not started |
| 5 | Test fallback, timeouts, privacy, and safety gates | Disabled/unavailable/timeout/malformed paths degrade to deterministic behavior; validation gates unchanged | Not started |
| 6 | Run controlled evaluations | The experiment plan (`experiment-plan.md`) executed with recorded metadata | Not started |

Cross-reference: `docs/research/experiment-plan.md` (experiments) and
`docs/research/final-readiness-status.md` (current status and limitations).
