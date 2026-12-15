"""Explicit registration of the configured inference provider (M17-B).

Registration happens only when the operator explicitly configures it
(``ATP_LLM_ENABLED`` true plus ``ATP_LLM_PROVIDER`` naming a supported
backend). Nothing here touches the production pipeline: stage flags stay
off by default, so a registered provider idles until M17-C wires the stages.

``maybe_register_configured_provider`` never raises: boot must not depend on
an optional sidecar. Startup evidence (GPU visibility, VRAM gate, runtime
health) is logged, never fatal — a shortfall warns and the deterministic
fallback still applies at call time.
"""

import logging

from app.agents import llm
from app.core import config
from app.inference import gpu
from app.inference.ollama_backend import PROVIDER_NAME, OllamaBackend

logger = logging.getLogger(__name__)

SUPPORTED_PROVIDERS = (PROVIDER_NAME,)


def build_configured_backend() -> OllamaBackend | None:
    """Build the explicitly configured backend, or None when disabled.

    Raises RuntimeError for an unknown provider name and ValueError for
    invalid endpoint/model configuration. Never contacts the runtime.
    """
    if not config.LLM_ENABLED:
        return None
    provider = (config.LLM_PROVIDER or "").strip()
    if provider == PROVIDER_NAME:
        return OllamaBackend()
    if not provider or provider == "none":
        raise RuntimeError(
            "AI inference is enabled but ATP_LLM_PROVIDER names no backend; "
            "set it to a supported provider "
            f"{list(SUPPORTED_PROVIDERS)} or disable ATP_LLM_ENABLED."
        )
    raise RuntimeError(
        f"AI inference provider {provider!r} is not supported; "
        f"supported providers: {list(SUPPORTED_PROVIDERS)}."
    )


def startup_report() -> dict:
    """Collect startup evidence: GPU visibility, VRAM gate, runtime health.

    Never raises. ``registered`` is True only when a backend was built;
    ``vram_ok`` False and ``health`` problems are advisory warnings.
    """
    report: dict = {
        "enabled": bool(config.LLM_ENABLED),
        "provider": config.LLM_PROVIDER,
        "registered": False,
        "gpu": {},
        "vram_ok": None,
        "vram_message": "",
        "health": None,
        "warnings": [],
    }
    if not report["enabled"]:
        return report
    try:
        backend = build_configured_backend()
    except Exception as exc:
        report["warnings"].append(f"provider build failed: {exc}")
        return report
    if backend is None:
        return report
    report["registered"] = True
    try:
        info = gpu.gpu_info()
    except Exception as exc:  # fail-safe: probing must not break startup
        info = {"available": False, "error": str(exc)}
    report["gpu"] = info
    gate = gpu.check_vram(config.LLM_MIN_VRAM_MB, info)
    report["vram_ok"] = gate["ok"]
    report["vram_message"] = gate["message"]
    if not gate["ok"]:
        report["warnings"].append(gate["message"])
    try:
        report["health"] = backend.health()
    except Exception as exc:  # fail-safe: health must not break startup
        report["health"] = {"serving": False, "error": str(exc)}
        report["warnings"].append(f"runtime health probe failed: {exc}")
    if report["health"] is not None and not report["health"].get("serving"):
        report["warnings"].append(
            f"runtime not serving: {report['health'].get('error')}"
        )
    return report


def maybe_register_configured_provider() -> str | None:
    """Register the configured provider idempotently. Never raises.

    Returns the registered provider name, or None when disabled,
    misconfigured, or already registered. All outcomes are logged; problems
    become warnings so boot and the deterministic pipeline are unaffected.
    """
    try:
        if not config.LLM_ENABLED:
            return None
        provider = (config.LLM_PROVIDER or "").strip()
        if provider in llm.registered_providers():
            return provider
        backend = build_configured_backend()
        if backend is None:
            return None
        report = startup_report()
        for warning in report["warnings"]:
            logger.warning(
                "inference startup warning: %s",
                warning,
                extra={"fields": {"event": "llm_startup_warning"}},
            )
        return llm.register_backend(provider, backend)
    except Exception as exc:
        logger.warning(
            "inference provider not registered: %s",
            exc,
            extra={"fields": {"event": "llm_registration_skipped"}},
        )
        return None
