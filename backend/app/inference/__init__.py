"""Local inference runtime package (Milestone 17-B).

Sidecar-only providers implementing the M17-A ``InferenceBackend`` protocol
(``app/agents/llm.py``). Kept outside ``app/agents/`` deliberately: this
package performs loopback HTTP, which the agents-module security invariants
forbid there.
"""

from app.inference.gpu import check_vram, gpu_info
from app.inference.ollama_backend import PROVIDER_NAME, OllamaBackend
from app.inference.registration import (
    build_configured_backend,
    maybe_register_configured_provider,
    startup_report,
)

__all__ = [
    "PROVIDER_NAME",
    "OllamaBackend",
    "build_configured_backend",
    "check_vram",
    "gpu_info",
    "maybe_register_configured_provider",
    "startup_report",
]
