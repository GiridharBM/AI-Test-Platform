"""Provider-independent local inference interface (Milestone 17-A).

This module is the single seam between the deterministic pipeline and any
future local inference backend. It provides:

* ``InferenceBackend`` — the provider protocol: ``analyze`` (diagnosis),
  ``suggest_tests`` (test generation) and ``suggest_fix`` (repair proposals);
* explicit registration (``register_backend`` / ``unregister_backend``);
* strict result validation — malformed backend output raises and never flows
  into pipeline state;
* a bounded per-call timeout (``ATP_LLM_TIMEOUT_SECONDS``) so a slow backend
  fails fast instead of wedging the caller.

M17-A status: interface only. No backend is registered, no model is loaded,
no GPU work happens here, and this module performs no transport of any kind.
The M17-B runtime will live in a separate sidecar process — never inside the
single-worker API process — and plugs in through ``register_backend``
without changing the deterministic contracts.

Behaviour contract (unchanged since M7)::

    bug = llm.analyze(context)   # -> PotentialBug | None

When the stage flag is off, each entry point returns None immediately and
never touches a backend. When on but no backend is registered for the
selected provider, it raises RuntimeError so the stage caller keeps its
deterministic output and records a warning instead.
"""

import threading
from typing import Any, Protocol

from app.core import config
from app.models.diagnosis import PotentialBug
from app.models.test_plan import TestSpec


class InferenceBackend(Protocol):
    """Contract every local inference provider must satisfy.

    M17-B sidecar adapters implement this protocol and register via
    ``register_backend``. All methods are data-only: they return suggestion
    mappings (or None) and must never write files, spawn validation runs, or
    modify pipeline state. Every value they return is re-validated below.
    """

    name: str

    def analyze(self, context: dict) -> Any:
        """Analyse a diagnosis context.

        Return a PotentialBug, a mapping that validates as one, or None.
        """
        ...

    def suggest_tests(self, context: dict) -> Any:
        """Propose test specifications for a generation context.

        Return a list of mappings that each validate as a TestSpec, or None.
        """
        ...

    def suggest_fix(self, context: dict, findings: list) -> Any:
        """Propose source fix suggestions for diagnosed findings.

        Return a list of mappings with file_path/before/after keys, or None.
        Suggestions are data only: applying them stays exclusively with the
        existing repair approval path (human gate plus sandbox validation).
        """
        ...


# Explicitly injected backend (tests and single-backend deployments).
# None means: resolve through the provider registry below. An injected
# backend must satisfy InferenceBackend and takes precedence over the
# ATP_LLM_PROVIDER selection.
_LOCAL_BACKEND: InferenceBackend | None = None

_BACKENDS: dict[str, InferenceBackend] = {}

_REQUIRED_METHODS = ("analyze", "suggest_tests", "suggest_fix")


def register_backend(name: str, backend: InferenceBackend) -> str:
    """Register a provider backend under ``name`` (explicit opt-in).

    Re-registering a name replaces the previous backend. Raises ValueError
    for an empty name or a backend missing a protocol method.
    """
    if not isinstance(name, str) or not name.strip():
        raise ValueError("backend name must be a non-empty string")
    key = name.strip()
    for method in _REQUIRED_METHODS:
        if not callable(getattr(backend, method, None)):
            raise ValueError(f"backend {key!r} must implement {method}()")
    _BACKENDS[key] = backend
    return key


def unregister_backend(name: str) -> bool:
    """Remove a registered backend. True when one was present."""
    return _BACKENDS.pop(name, None) is not None


def registered_providers() -> list[str]:
    """Sorted names of currently registered backends (empty in M17-A)."""
    return sorted(_BACKENDS)


def get_backend(name: str) -> InferenceBackend | None:
    """Return the backend registered under ``name``, or None."""
    return _BACKENDS.get(name)


def _backend_label(backend: Any) -> str:
    return str(getattr(backend, "name", type(backend).__name__))


def _resolve_backend() -> InferenceBackend:
    """Return the active backend, or raise RuntimeError (fail-safe path).

    The raised error is caught by stage callers, which keep deterministic
    output and record a warning. Nothing is invoked and nothing leaves the
    process: M17-A has no transport to send anything through.
    """
    if _LOCAL_BACKEND is not None:
        return _LOCAL_BACKEND
    provider = (config.LLM_PROVIDER or "").strip()
    if not provider or provider == "none":
        raise RuntimeError(
            "AI inference is enabled but no provider backend is registered "
            f"(LLM_PROVIDER={config.LLM_PROVIDER!r}). No analysis was performed."
        )
    backend = _BACKENDS.get(provider)
    if backend is None:
        raise RuntimeError(
            f"AI inference provider {provider!r} is not registered. "
            "No analysis was performed."
        )
    return backend


def _call_with_timeout(call: Any) -> Any:
    """Run ``call()`` bounded by ATP_LLM_TIMEOUT_SECONDS.

    The worker thread is a daemon: on timeout the caller fails fast with
    TimeoutError while the abandoned call runs detached. That bound is
    acceptable for M17-A (test doubles only); M17-B cancellation happens at
    the sidecar process boundary instead.
    """
    timeout = config.LLM_TIMEOUT_SECONDS
    if timeout is None or timeout <= 0:
        raise ValueError("LLM_TIMEOUT_SECONDS must be positive")
    outcome: dict[str, Any] = {}

    def _target() -> None:
        try:
            outcome["result"] = call()
        except Exception as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=_target, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(
            f"inference backend exceeded LLM_TIMEOUT_SECONDS={timeout}"
        )
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("result")


def _require_context(context: Any, entry: str) -> dict:
    if not isinstance(context, dict):
        raise ValueError(
            f"{entry} context must be a mapping, "
            f"got {type(context).__name__}"
        )
    return context


def _validate_bug(result: Any, label: str) -> PotentialBug | None:
    if result is None:
        return None
    if isinstance(result, PotentialBug):
        return result
    if isinstance(result, dict):
        try:
            return PotentialBug.model_validate(result)
        except Exception as exc:
            raise ValueError(
                f"provider {label!r} returned a malformed diagnosis: {exc}"
            ) from exc
    raise ValueError(
        f"provider {label!r} returned a malformed diagnosis: expected a "
        f"mapping or PotentialBug, got {type(result).__name__}"
    )


def _validate_test_specs(result: Any, label: str) -> list[TestSpec] | None:
    if result is None:
        return None
    if not isinstance(result, list):
        raise ValueError(
            f"provider {label!r} returned malformed test suggestions: "
            f"expected a list, got {type(result).__name__}"
        )
    specs: list[TestSpec] = []
    for index, item in enumerate(result):
        if not isinstance(item, dict):
            raise ValueError(
                f"provider {label!r} returned a malformed test suggestion at "
                f"index {index}: expected a mapping"
            )
        try:
            specs.append(TestSpec.model_validate(item))
        except Exception as exc:
            raise ValueError(
                f"provider {label!r} returned a malformed test suggestion at "
                f"index {index}: {exc}"
            ) from exc
    return specs


_FIX_REQUIRED_KEYS = ("file_path", "before", "after")


def _validate_fix_suggestions(result: Any, label: str) -> list[dict] | None:
    if result is None:
        return None
    if not isinstance(result, list):
        raise ValueError(
            f"provider {label!r} returned malformed fix suggestions: "
            f"expected a list, got {type(result).__name__}"
        )
    suggestions: list[dict] = []
    for index, item in enumerate(result):
        if not isinstance(item, dict):
            raise ValueError(
                f"provider {label!r} returned a malformed fix suggestion at "
                f"index {index}: expected a mapping"
            )
        for key in _FIX_REQUIRED_KEYS:
            value = item.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(
                    f"provider {label!r} returned a malformed fix suggestion "
                    f"at index {index}: missing non-empty {key!r}"
                )
        confidence = item.get("confidence")
        if confidence is not None and (
            not isinstance(confidence, (int, float))
            or not 0.0 <= confidence <= 1.0
        ):
            raise ValueError(
                f"provider {label!r} returned a malformed fix suggestion at "
                f"index {index}: confidence must lie in [0, 1]"
            )
        suggestions.append(dict(item))
    return suggestions


def analyze(context: dict) -> PotentialBug | None:
    """Analyse a diagnosis context and return a PotentialBug or None.

    Returns None without any backend call when DIAGNOSIS_AI_ENABLED is False
    (default). When enabled but no backend is registered, raises RuntimeError
    so the diagnosis caller falls back to deterministic output with a
    warning. Malformed backend output raises ValueError for the same path.
    """
    if not config.DIAGNOSIS_AI_ENABLED:
        return None
    backend = _resolve_backend()
    _require_context(context, "analyze")
    raw = _call_with_timeout(lambda: backend.analyze(context))
    return _validate_bug(raw, _backend_label(backend))


def suggest_tests(context: dict) -> list[TestSpec] | None:
    """Propose test specifications for a generation context.

    Integration seam for AI-assisted test generation (wired in M17-C).
    Returns None without any backend call while the M17-A master switch
    (ATP_LLM_ENABLED) is off. Otherwise resolves the registered provider,
    validates every suggestion as a TestSpec, and raises RuntimeError (no
    backend), ValueError (bad input or malformed output), or TimeoutError
    (slow backend) for the caller to handle deterministically.
    """
    if not config.LLM_ENABLED:
        return None
    backend = _resolve_backend()
    _require_context(context, "suggest_tests")
    raw = _call_with_timeout(lambda: backend.suggest_tests(context))
    return _validate_test_specs(raw, _backend_label(backend))


def suggest_fix(context: dict, findings: list) -> list[dict] | None:
    """Propose source fix suggestions for diagnosed findings.

    Integration seam for AI-assisted repair (wired in M17-C). Returns None
    without any backend call while the M17-A master switch
    (ATP_LLM_ENABLED) is off. Suggestions are data only and can never bypass
    validation: applying any of them stays exclusively with the existing
    repair approval path (human gate, source-integrity check, sandbox
    re-validation, final validation).
    """
    if not config.LLM_ENABLED:
        return None
    backend = _resolve_backend()
    _require_context(context, "suggest_fix")
    if not isinstance(findings, list):
        raise ValueError(
            f"suggest_fix findings must be a list, "
            f"got {type(findings).__name__}"
        )
    raw = _call_with_timeout(lambda: backend.suggest_fix(context, findings))
    return _validate_fix_suggestions(raw, _backend_label(backend))


def suggest_targets(context: dict) -> list[dict] | None:
    """Propose high-risk targets for a discovery context (advisory only).

    Returns None without any backend call while the M17-A master switch
    (ATP_LLM_ENABLED) is off. Otherwise resolves the registered provider
    and returns its raw mapping list; validation against the CodeMap
    happens in the caller (ai_discovery). Backends without a
    `suggest_targets` method raise AttributeError, which the caller
    converts to a deterministic fallback with a warning.
    """
    if not config.LLM_ENABLED:
        return None
    backend = _resolve_backend()
    _require_context(context, "suggest_targets")
    raw = _call_with_timeout(lambda: backend.suggest_targets(context))
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError(
            f"suggest_targets must return a list, got {type(raw).__name__}"
        )
    return list(raw)
