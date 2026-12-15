# GPU Architecture

Status: **PARTIAL — local RTX 5060 inference implemented/verified; DGX B200/H200 integration planned, not implemented**

## Current State

The deterministic pipeline itself is CPU-based. Optional local AI inference runs
through a loopback-only Ollama sidecar; a previous verification recorded partial
GPU offload on a local RTX 5060 laptop GPU (see
[M17-B GPU verification](m17b-gpu-verification.md)). GPU probing/verification
helpers exist under `app/inference/gpu.py` and `backend/scripts/llm_verify.py`.

NVIDIA DGX B200 / H200 hardware is not integrated. H200 access is not confirmed.

## Planned DGX B200 / H200 Architecture

```
┌─────────────────────────────────────────┐
│ Backend (FastAPI)                       │
│  - Deterministic pipeline (M1–M11)     │
│  - AI inference layer (M17)            │
│    └── GPU-accelerated model serving   │
│         └── NVIDIA DGX B200            │
│              └── CUDA runtime          │
│                   └── PyTorch / HF     │
└─────────────────────────────────────────┘
```

## Planned Components

### Model Serving

- **Framework:** PyTorch + Hugging Face Transformers
- **Models:** Open-source coding LLMs (e.g., CodeLlama, StarCoder, DeepSeek-Coder)
- **Serving:** Local inference server (vLLM or similar)
- **Acceleration:** CUDA, mixed precision (FP16/BF16)

### GPU Resource Management

- **Memory:** GPU memory allocation and cleanup
- **Scheduling:** Request queuing and batch processing
- **Monitoring:** GPU utilization, memory usage, temperature

### Integration Points

- **M7 (Diagnose):** AI-powered failure analysis
- **M8 (Improve):** AI-powered test improvement
- **Future:** AI-powered test generation

## Hardware Requirements

- **Minimum:** NVIDIA GPU with 8GB+ VRAM (local development)
- **Recommended:** NVIDIA DGX B200 (production/large experiments)
- **CUDA:** 12.x+
- **Drivers:** NVIDIA 535+

## Privacy Model

- All inference runs locally (no external API calls)
- Models stored locally or in private registry
- No data leaves the host
- Audit logging for all inference requests

## Status

**PLANNED — NOT IMPLEMENTED**

This section describes the intended DGX B200 / H200 architecture, which is not implemented.
