# M17-B GPU Verification — RTX 5060 Laptop GPU

Status: **VERIFIED — partial GPU offload** (see honesty notes).

Reproducible procedure: `backend/scripts/llm_verify.py` (stdlib only).
Run: `python backend/scripts/llm_verify.py [--endpoint URL] [--model NAME]`.

## Procedure

1. Confirm the GPU: `nvidia-smi --query-gpu=name,driver_version,memory.total,memory.free --format=csv`
2. Confirm the runtime: `curl http://127.0.0.1:11434/` → `Ollama is running`
3. Confirm the model: `ollama show qwen2.5-coder:7b` (record architecture / parameters / quantization)
4. Cold start: `ollama stop qwen2.5-coder:7b`, record VRAM free, send the fixed canary, time it
5. Record offload: `ollama ps` (PROCESSOR column) + VRAM free while loaded
6. Warm runs: repeat the canary 3×, record latencies
7. Contract check: call the provider's `analyze()` once; the result must validate as `PotentialBug`

Fixed canary prompt: `Reply with exactly this string on one line and nothing else: M17B-CANARY-OK`

## Evidence (2026-10-13, this machine)

| Item | Value |
|---|---|
| GPU | NVIDIA GeForce RTX 5060 Laptop GPU, driver 591.97, 8151 MiB total |
| Runtime | Ollama 0.40.2 (`ollama serve`, separate OS process) |
| Model | qwen2.5-coder:7b — 7.6B params, **Q4_K_M**, 4.7 GB, 32k context, Apache-2.0 (per `ollama show`) |
| VRAM free, unloaded | 7899 MiB |
| VRAM free, loaded | 1822–1824 MiB (≈ 6.1 GB consumed) |
| Offload (`ollama ps`) | `8%/92% CPU/GPU`, runner `llamacpp`, SIZE 6.8 GB |
| Cold canary | 22.1 s wall (includes ≈ 22 s `load_duration`: 4.7 GB weights → VRAM) |
| Warm canaries | 1.54 s / 0.67 s / 0.31 s; eval 10 tokens in ≈ 0.25 s (≈ 40 tok/s) |
| Canary output | `M17B-CANARY-OK` verbatim, all runs |
| Provider `analyze()` live | 3.9 s → valid `PotentialBug` (correctly triaged `a - b` vs `a + b`) |
| Stopped-runtime probe | `health().serving == False` with actionable error; no hang |

## Classification

**Partial GPU offload** — 92% of layers on GPU, 8% on CPU (Ollama default
scheduling at 32k context on 8 GB VRAM). This is NOT labelled full-GPU
inference. CPU-only fallback and VRAM-exhaustion paths are covered by unit
tests with mocked probes; a live CPU-only run was deliberately not performed
(it would require restarting the operator's `ollama serve` with GPU
visibility removed).
