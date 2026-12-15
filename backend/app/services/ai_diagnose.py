"""Optional AI-assisted failure diagnosis (Milestone 17-C2).

Sits behind the diagnosis gate in diagnose_project: builds a BOUNDED
diagnostic context (failure identities, truncated messages, grounded source
links — never source contents, never full tracebacks), asks the registered
provider for one triage hypothesis, and validates it before appending.

Validation: mapping-or-model shape, size caps, source_file grounded in the
codemap's known modules (purely structural — no filesystem access, no code
reads), line_span normalization. Anything else is dropped with a warning.

Deterministic findings are never modified: provider output lands only in
potential_bugs, marked with the provider model name (hypothesis, never an
established fact). Project code and test output are treated as untrusted
data throughout: they shape strings, never actions. No function here raises
past its boundary; failures become warnings so diagnosis keeps working.
"""

from app.agents import llm
from app.core import config
from app.models.codemap import CodeMap
from app.models.diagnosis import DiagnosisResult, PotentialBug

_MAX_MESSAGE_CHARS = 2000
_MAX_SIGNATURE_CHARS = 500
_MAX_BUG_TEXT_CHARS = 2000
_MAX_LINE_SPAN_ENTRIES = 2


def ai_diagnosis_enabled() -> bool:
    """True only when the master switch and the diagnosis flag are both on."""
    return bool(config.LLM_ENABLED and config.DIAGNOSIS_AI_ENABLED)


def _truncate(text: object, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[:limit] + f"...[truncated {len(clean) - limit} chars]"


def _normalize_module(path: object) -> str:
    return str(path or "").replace("\\", "/").strip().lstrip("./")


def _known_modules(codemap: CodeMap | None) -> set[str]:
    if codemap is None:
        return set()
    return {_normalize_module(m.path) for m in codemap.source_modules if m.path}


def build_diagnosis_context(result: DiagnosisResult) -> dict:
    """Build the bounded provider context from deterministic findings.

    Carries failure identities (test, status, category, exception, message),
    plus source links the deterministic linker already established. Sends no
    source contents and no tracebacks: identities plus messages are the
    triage signal, and everything sent is untrusted data, never instructions.
    """
    cap = max(0, config.DIAGNOSE_AI_MAX_FINDINGS)
    findings = []
    for finding in result.findings[:cap]:
        findings.append({
            "test_file": finding.test_file,
            "test_function": finding.test_function,
            "status": finding.status,
            "category": finding.category,
            "severity": finding.severity,
            "exception_type": finding.exception_type,
            "message": _truncate(finding.message, _MAX_MESSAGE_CHARS),
            "failure_signature": _truncate(
                finding.failure_signature, _MAX_SIGNATURE_CHARS
            ),
            "linked_sources": [
                {
                    "file": loc.source_file,
                    "qualified_name": loc.qualified_name,
                    "confidence": loc.confidence,
                }
                for loc in finding.linked_locations
            ],
        })
    total = len(result.findings)
    return {
        "project_id": result.project_id,
        "overall_status": result.overall_status,
        "findings": findings,
        "withheld_findings": max(0, total - len(findings)),
    }


def _normalize_line_span(raw: object) -> tuple[list[int], bool]:
    """Normalize line_span to up to two ints >= 1. (normalized, usable)."""
    if raw is None:
        return [], True
    if isinstance(raw, bool) or not isinstance(raw, list):
        return [], False
    kept = [n for n in raw if isinstance(n, int) and not isinstance(n, bool) and n >= 1]
    return kept[:_MAX_LINE_SPAN_ENTRIES], True


def validate_ai_bug(
    bug: object, codemap: CodeMap | None = None
) -> tuple[PotentialBug | None, str | None]:
    """Validate one provider hypothesis. Returns (bug, None) or (None, reason).

    Accepts PotentialBug instances (the M17-A layer returns these) or raw
    mappings. Enforces: non-empty description, size caps, source_file
    grounded in codemap modules (empty means unlinked and is allowed),
    well-formed line_span. Never touches the filesystem.
    """
    if isinstance(bug, PotentialBug):
        candidate = bug
    elif isinstance(bug, dict):
        try:
            candidate = PotentialBug.model_validate(bug)
        except Exception as exc:
            return None, f"malformed hypothesis: {exc}"
    else:
        return None, f"malformed hypothesis: expected a mapping, got {type(bug).__name__}"
    if not candidate.description or not candidate.description.strip():
        return None, "hypothesis has an empty description"
    description = _truncate(candidate.description, _MAX_BUG_TEXT_CHARS)
    rationale = _truncate(candidate.rationale or "", _MAX_BUG_TEXT_CHARS)
    source = _normalize_module(candidate.source_file)
    if source and source not in _known_modules(codemap):
        return None, f"hypothesis references unknown source {source!r}"
    span, usable = _normalize_line_span(candidate.line_span)
    if not usable:
        return None, "hypothesis has a malformed line_span"
    return candidate.model_copy(update={
        "description": description,
        "rationale": rationale,
        "source_file": source,
        "line_span": span,
        "model": candidate.model or "unknown",
    }), None


def maybe_append_ai_diagnosis(
    result: DiagnosisResult,
    codemap: CodeMap | None = None,
) -> list[str]:
    """Append one validated AI hypothesis to result. Never raises.

    Returns warnings for stage history. Disabled, unavailable, timed-out,
    and dropped outcomes all preserve the deterministic result untouched.
    """
    if not ai_diagnosis_enabled():
        return []
    try:
        context = build_diagnosis_context(result)
        raw = llm.analyze(context)
    except Exception as exc:
        return [f"Optional AI analysis unavailable: {exc}"]
    if raw is None:
        return ["AI diagnosis returned no hypothesis."]
    bug, reason = validate_ai_bug(raw, codemap)
    if bug is None:
        return [f"AI diagnosis suggestion dropped: {reason}"]
    result.potential_bugs.append(bug)
    result.summary.potential_bugs = len(result.potential_bugs)
    return [
        "AI diagnosis added one hypothesis "
        f"(model {bug.model}; deterministic findings unchanged)."
    ]
