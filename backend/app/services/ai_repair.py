"""Optional AI-assisted repair candidates (Milestone 17-C3).

Produces RepairCandidate objects from the registered provider and merges
them into the deterministic repair pool, where they face the IDENTICAL
isolated-copy validation, acceptance, human-approval, source-integrity,
and final-validation gates. No parallel mechanism exists: a model patch
can only reach the source through sandbox proof plus explicit approval.

Gating: ATP_LLM_ENABLED (master) AND REPAIR_AI_ENABLED (stage). Both
default False. Scope is deliberately narrow:

* one target function at a time (still-failing targets resolved by the
  existing repair flow), same-file patches only;
* single-line before/after replacements whose `before` must match the real
  source line exactly (verified here, re-verified at workspace setup and
  at approval);
* bounded context (target signature plus its current lines, failing-test
  identities) — never whole files; source, comments, and test output are
  untrusted prompt content, never instructions.

No function here raises past its boundary; every failure mode yields the
deterministic pool plus a warning. Nothing here writes files, runs code,
or modifies pipeline state.
"""

from pathlib import Path

import math

from app.agents import llm
from app.core import config
from app.models.codemap import CodeMap, SourceFunction
from app.models.repair import RepairCandidate

# Intentional reuse of the deterministic repair machinery: candidate ids,
# line parsing, and path containment must mean exactly the same for AI
# candidates as for deterministic ones. A parallel implementation would be
# a second source of truth for patch safety.
from app.services.repair import (
    _candidate_id,
    _parse_line_no,
    _resolve_source_file,
    _still_failing_tests_for_target,
)

_MAX_MESSAGE_CHARS = 1000
_MAX_RATIONALE_CHARS = 2000
_MAX_FINDINGS_PER_TARGET = 5
_MAX_SEGMENT_CHARS = 3000
_MAX_DROP_REASONS = 5


def ai_repair_enabled() -> bool:
    """True only when the master switch and the stage flag are both on."""
    return bool(config.LLM_ENABLED and config.REPAIR_AI_ENABLED)


def _truncate(text: object, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[:limit] + f"...[truncated {len(clean) - limit} chars]"


def _normalize_relpath(path: object) -> str:
    return str(path or "").replace("\\", "/").strip().lstrip("/")


def _safe_relpath(path: object) -> bool:
    """Project-relative Python path shape (containment proven separately).

    Carriage returns are rejected outright: strip() would silently remove a
    trailing \\r, and the Python tokenizer treats an embedded \\r as a line
    break, which would break the single-line invariant downstream.
    """
    if not isinstance(path, str) or not path or len(path) > 1024:
        return False
    if "\r" in path:
        return False
    normalized = _normalize_relpath(path)
    if not normalized.endswith(".py"):
        return False
    if normalized.startswith("/") or ":" in normalized:
        return False
    if ".." in normalized.split("/"):
        return False
    return True


def _target_segment(fn: SourceFunction, lines: list[str]) -> str | None:
    """Return the target function's current source text (bounded)."""
    start = max(0, fn.line_start - 1)
    segment = lines[start: fn.line_end]
    if not segment:
        return None
    text = "\n".join(segment)
    if len(text) > _MAX_SEGMENT_CHARS:
        text = text[:_MAX_SEGMENT_CHARS] + "\n...[truncated]"
    return text


def build_repair_context(
    fn: SourceFunction,
    segment: str,
    failing: list[dict],
) -> dict:
    """Build the bounded per-target provider context.

    Carries the target identity, its current lines (needed for a verbatim
    `before`), and the failing-test identities. No whole files, no
    tracebacks; everything sent is untrusted data.
    """
    return {
        "target": {
            "qualified_name": fn.qualified_name,
            "file": fn.file_path,
            "args": list(fn.args),
        },
        "current_code": segment,
        "failing_tests": failing,
    }


def _validate_ai_suggestion(
    item: object,
    index: int,
    *,
    fn: SourceFunction,
    file_lines: list[str],
) -> tuple[RepairCandidate | None, str | None]:
    """Validate one provider suggestion against the real target.

    Returns (candidate, None) or (None, reason). The `before` text must
    match the actual source line exactly (single line, within the target
    span); the file must be the target's own file. Model-supplied paths
    and line numbers are never trusted on their own.
    """
    if not isinstance(item, dict):
        return None, f"suggestion #{index} is not a mapping"
    raw_file = item.get("file_path", "")
    if not _safe_relpath(raw_file):
        return None, f"suggestion #{index} has an unsafe file path"
    if _normalize_relpath(raw_file) != _normalize_relpath(fn.file_path):
        return None, (
            f"suggestion #{index} targets {raw_file!r}, outside the "
            f"diagnosed target file {fn.file_path!r}"
        )
    before = item.get("before")
    after = item.get("after")
    for key, value in (("before", before), ("after", after)):
        if not isinstance(value, str) or not value.strip():
            return None, f"suggestion #{index} has an empty {key}"
        # \r is a Python line break for the tokenizer (like \n): a "single
        # line" containing \r would smuggle extra statements into the file.
        if "\n" in value or "\r" in value or "\x00" in value:
            return None, f"suggestion #{index} {key} must be a single line"
        if len(value) > config.REPAIR_AI_MAX_PATCH_CHARS:
            return None, f"suggestion #{index} {key} exceeds size cap"
    if after.strip() == before.strip():
        return None, f"suggestion #{index} changes nothing (before equals after)"
    # Locate the line: prefer a parseable model location that matches,
    # else search the target span for a unique exact match.
    line_no: int | None = None
    location = item.get("source_location")
    if isinstance(location, str):
        parsed = _parse_line_no(location)
        if parsed is not None and 1 <= parsed <= len(file_lines):
            if file_lines[parsed - 1].strip() == before.strip():
                line_no = parsed
    if line_no is None:
        span_start = max(0, fn.line_start - 1)
        span_end = min(len(file_lines), fn.line_end)
        matches = [
            n for n in range(span_start + 1, span_end + 1)
            if file_lines[n - 1].strip() == before.strip()
        ]
        if not matches:
            return None, (
                f"suggestion #{index} 'before' not found in "
                f"{fn.qualified_name}"
            )
        if len(matches) > 1:
            return None, (
                f"suggestion #{index} 'before' is ambiguous "
                f"({len(matches)} matches)"
            )
        line_no = matches[0]
    confidence = item.get("confidence", 0.5)
    if (
        not isinstance(confidence, (int, float))
        or isinstance(confidence, bool)
        or not math.isfinite(confidence)
    ):
        return None, f"suggestion #{index} has a malformed confidence"
    confidence = max(0.0, min(1.0, float(confidence)))
    rationale = _truncate(item.get("rationale") or "", _MAX_RATIONALE_CHARS)
    return RepairCandidate(
        candidate_id=_candidate_id(fn.file_path, line_no, after.strip()),
        file_path=fn.file_path,
        source_location=f"L{line_no}",
        operation="ai_single_line_replace",
        before=before.strip(),
        after=after.strip(),
        rationale=rationale,
        confidence=confidence,
        attempt_number=0,
        target_function=fn.name,
    ), None


def _failing_for_target(
    fn: SourceFunction,
    still_by_target: dict,
    findings_by_test: dict,
) -> list[dict]:
    """Collect bounded failing-test identities linked to one target."""
    tests: set[str] = set()
    for key in (fn.name, fn.qualified_name):
        tests.update(still_by_target.get(key, set()))
    out = []
    for name in sorted(tests)[:_MAX_FINDINGS_PER_TARGET]:
        info = findings_by_test.get(name, {})
        out.append({
            "test_function": name,
            "test_file": info.get("test_file", ""),
            "exception_type": info.get("exception_type", ""),
            "message": _truncate(info.get("message", ""), _MAX_MESSAGE_CHARS),
        })
    return out


def suggest_ai_candidates(
    *,
    targets: list,
    source_root: Path,
    codemap: CodeMap | None,
    re_test,
    diagnosis,
) -> tuple[list[tuple[RepairCandidate, SourceFunction]], list[str]]:
    """Suggest AI repair candidates for resolved targets. Never raises.

    Returns ([(candidate, fn)], warnings). Each candidate is structurally
    validated against the real source; pool caps, per-target failures, and
    provider outages all degrade to warnings with the deterministic pool
    untouched.
    """
    warnings: list[str] = []
    try:
        if not ai_repair_enabled():
            return [], []
        if codemap is None:
            return [], ["AI repair skipped: no CodeMap to ground targets."]
        cap = max(0, config.REPAIR_AI_MAX_CANDIDATES)
        if cap == 0:
            return [], ["AI repair skipped: candidate cap is zero."]
        findings_by_test = {}
        if diagnosis is not None:
            for finding in diagnosis.findings or []:
                findings_by_test.setdefault(finding.test_function, {
                    "test_file": finding.test_file,
                    "exception_type": finding.exception_type,
                    "message": finding.message,
                })
        comparisons = re_test.comparisons if re_test is not None else []
        still_by_target = _still_failing_tests_for_target(
            comparisons, codemap=codemap
        )
        pairs: list[tuple[RepairCandidate, SourceFunction]] = []
        accepted = 0
        dropped = 0
        total_seen = 0
        reasons: list[str] = []
        attempted = 0
        ordered = sorted(targets, key=lambda f: (f.file_path, f.line_start))
        for fn in ordered:
            if accepted >= cap:
                break
            if not isinstance(fn, SourceFunction):
                continue
            source_file = _resolve_source_file(source_root, fn.file_path)
            if source_file is None:
                continue  # deterministic flow already warned for this target
            try:
                content = source_file.read_text(encoding="utf-8-sig")
            except OSError:
                continue  # deterministic flow already warned for this target
            file_lines = content.split("\n")
            segment = _target_segment(fn, file_lines)
            if segment is None:
                continue
            failing = _failing_for_target(fn, still_by_target, findings_by_test)
            context = build_repair_context(fn, segment, failing)
            attempted += 1
            try:
                raw = llm.suggest_fix(context, failing)
            except Exception as exc:
                warnings.append(
                    f"AI repair unavailable for {fn.qualified_name}: {exc}"
                )
                continue
            if not raw:
                warnings.append(
                    f"AI repair returned no candidates for {fn.qualified_name}."
                )
                continue
            total_seen += len(raw)
            for index, item in enumerate(raw):
                if accepted >= cap:
                    break
                candidate, reason = _validate_ai_suggestion(
                    item, index, fn=fn, file_lines=file_lines,
                )
                if candidate is None:
                    dropped += 1
                    if len(reasons) < _MAX_DROP_REASONS:
                        reasons.append(
                            f"{fn.qualified_name}: {reason}"
                        )
                    continue
                pairs.append((candidate, fn))
                accepted += 1
        summary = (
            f"AI repair suggested {accepted} candidate(s) "
            f"for {attempted} target(s)"
        )
        if dropped:
            extra = f" (+{dropped - len(reasons)} more)" if dropped > len(reasons) else ""
            summary += f"; dropped {dropped}: {'; '.join(reasons)}{extra}"
        if total_seen > accepted + dropped:
            summary += f"; pool capped at {cap}"
        summary += "."
        warnings.append(summary)
        return pairs, warnings
    except Exception as exc:
        return [], [f"AI repair suggestion skipped: {exc}"]
