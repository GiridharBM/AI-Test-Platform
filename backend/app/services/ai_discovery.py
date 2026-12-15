"""Optional AI-assisted discovery notes (Option A, advisory only).

Mirrors the ai_diagnose pattern: the provider may suggest high-risk
functions, dependencies, and edge cases, but every suggestion is
validated against the CodeMap (unknown targets are dropped) and the
output is appended as ADVISORY WARNINGS ONLY. Test-plan specs, risk
scores, and priorities are never modified. Disabled, unavailable,
timed-out, and malformed outcomes all preserve the deterministic
plan untouched.
"""

from app.agents import llm
from app.core import config

_MAX_NOTE_CHARS = 500
_MAX_NOTES = 10


def ai_discovery_enabled() -> bool:
    """True only when the master switch and the discovery flag are both on."""
    return bool(config.LLM_ENABLED and config.DISCOVER_AI_ENABLED)


def build_discovery_context(codemap) -> dict:
    """Minimal bounded context: function identities and signatures only."""
    targets = []
    for mod in (getattr(codemap, "source_modules", None) or []):
        for func in (getattr(mod, "functions", None) or []):
            targets.append({
                "qualified_name": getattr(func, "qualified_name", ""),
                "file": getattr(func, "file_path", ""),
                "args": list(getattr(func, "args", None) or [])[:20],
            })
            if len(targets) >= config.GENERATE_AI_MAX_SPECS:
                break
        if len(targets) >= config.GENERATE_AI_MAX_SPECS:
            break
    return {"targets": targets}


def _known_targets(codemap) -> set[str]:
    known: set[str] = set()
    for mod in (getattr(codemap, "source_modules", None) or []):
        for func in (getattr(mod, "functions", None) or []):
            for name in (getattr(func, "qualified_name", ""),
                         getattr(func, "name", "")):
                if name:
                    known.add(name)
    return known


def validate_ai_notes(raw: object, codemap) -> tuple[list[str], list[str]]:
    """Split provider output into (kept_notes, drop_reasons).

    A note survives only when it names a real CodeMap target (grounding)
    and carries non-empty text. Everything else is dropped with a reason.
    """
    kept: list[str] = []
    dropped: list[str] = []
    if not isinstance(raw, list):
        return [], ["AI discovery returned a non-list payload."]
    known = _known_targets(codemap)
    for item in raw[:_MAX_NOTES]:
        if not isinstance(item, dict):
            dropped.append("note is not a mapping; dropped.")
            continue
        target = item.get("target_qualified_name") or item.get("target") or ""
        note = (item.get("note") or item.get("risk") or "")
        if not isinstance(note, str) or not note.strip():
            dropped.append("note has empty text; dropped.")
            continue
        if target not in known:
            dropped.append(f"note targets unknown {target!r}; dropped.")
            continue
        kept.append(f"[AI discovery] {target}: {note.strip()[:_MAX_NOTE_CHARS]}")
    return kept, dropped


def maybe_append_ai_discovery(plan, codemap) -> list[str]:
    """Append validated AI discovery notes to plan warnings. Never raises.

    Returns warnings for stage history. The plan's specs, scores, and
    priorities are never modified — notes are advisory text only.
    """
    warnings: list[str] = []
    try:
        if not ai_discovery_enabled():
            return []
        raw = llm.suggest_targets(build_discovery_context(codemap))
    except Exception as exc:
        return [f"AI discovery unavailable: {exc}"]
    if raw is None:
        return ["AI discovery returned no suggestions."]
    kept, dropped = validate_ai_notes(raw, codemap)
    for reason in dropped[:5]:
        warnings.append(f"AI discovery suggestion dropped: {reason}")
    if not kept:
        return warnings
    plan.warnings.extend(kept)
    warnings.append(
        f"AI discovery added {len(kept)} advisory note(s); "
        "deterministic plan unchanged."
    )
    return warnings
