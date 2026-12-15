"""Deterministic repair planning: grouping, conflicts, batches (Option A).

This module reasons about *which* repairs belong together. It never
executes code, never invents source locations, and never weakens
validation: every grouping/conflict decision derives from diagnosis
findings, CodeMap mappings, and candidate source spans. Combined
patches are always re-validated in isolation before any approval.
"""

from app.models.diagnosis import CATEGORY_ASSERTION
from app.models.repair import RepairTarget

__all__ = ["RepairTarget", "build_repair_targets", "conflict_graph", "compose_batches"]


def _strip_params(test_function: str) -> str:
    return (test_function or "").split("[", 1)[0]


def build_repair_targets(diagnosis, codemap=None) -> tuple[list[RepairTarget], list[str]]:
    """Group failed assertion findings by resolved source target.

    Returns (targets, ungrouped_test_functions). Only failed assertions
    with linked locations group; everything else (exceptions, timeouts,
    unlinked findings) is reported ungrouped and never merged. Targets
    sharing a failing test record each other in `depends_on` (shared
    observable behavior, not file proximity — same-file targets with
    disjoint evidence stay independent). Confidence is the max link
    confidence across the group's findings.
    """
    groups: dict[str, RepairTarget] = {}
    test_to_targets: dict[str, set[str]] = {}
    ungrouped: list[str] = []
    for finding in (getattr(diagnosis, "findings", None) or []):
        if getattr(finding, "status", "") != "failed":
            continue
        if getattr(finding, "category", "") != CATEGORY_ASSERTION:
            ungrouped.append(getattr(finding, "test_function", "") or "")
            continue
        locs = getattr(finding, "linked_locations", None) or []
        if not locs:
            ungrouped.append(getattr(finding, "test_function", "") or "")
            continue
        test_function = getattr(finding, "test_function", "") or ""
        best = None
        for loc in locs:
            qn = getattr(loc, "qualified_name", "") or ""
            if not qn:
                continue
            conf = float(getattr(loc, "confidence", 0.0) or 0.0)
            if best is None or conf > best[1]:
                best = (qn, conf, loc)
        if best is None:
            ungrouped.append(test_function)
            continue
        qn, conf, loc = best
        target = groups.get(qn)
        if target is None:
            target = RepairTarget(
                qualified_name=qn,
                file_path=getattr(loc, "source_file", "") or "",
                line_start=int(getattr(loc, "line_start", 0) or 0),
                line_end=int(getattr(loc, "line_end", 0) or 0),
                confidence=conf,
            )
            groups[qn] = target
        if test_function and test_function not in target.test_functions:
            target.test_functions.append(test_function)
        category = getattr(finding, "category", "") or ""
        if category and category not in target.categories:
            target.categories.append(category)
        target.confidence = max(target.confidence, conf)
        evidence = f"{test_function or '?'} failed with assertion"
        if evidence not in target.evidence:
            target.evidence.append(evidence)
        test_to_targets.setdefault(test_function, set()).add(qn)
    for test_function, names in test_to_targets.items():
        if len(names) < 2:
            continue
        for qn in names:
            target = groups.get(qn)
            if target is not None:
                for other in sorted(names - {qn}):
                    if other not in target.depends_on:
                        target.depends_on.append(other)
    return sorted(groups.values(), key=lambda t: (-t.confidence, t.qualified_name)), sorted(
        {u for u in ungrouped if u})


def _candidate_span(candidate) -> tuple[str, int, int] | None:
    """(file_path, start, end) for a candidate, or None if unparseable."""
    from app.services.repair import _parse_line_no

    file_path = getattr(candidate, "file_path", "") or ""
    lineno = _parse_line_no(getattr(candidate, "source_location", "") or "")
    if not file_path or lineno is None or lineno < 1:
        return None
    return (file_path, lineno, lineno)


def conflict_graph(candidates: list) -> dict[str, set[str]]:
    """Pairwise conflicts between candidates by source edit overlap.

    Two candidates conflict when they touch the same file with overlapping
    line spans, or target the same function (conservative: sequentialize
    same-function edits even on disjoint lines). Unparseable spans conflict
    with everything (fail closed). Returns {candidate_id: {conflicting ids}}.
    """
    spans: dict[str, tuple[str, int, int] | None] = {}
    funcs: dict[str, str] = {}
    for cand in candidates or []:
        cid = getattr(cand, "candidate_id", "") or ""
        spans[cid] = _candidate_span(cand)
        funcs[cid] = getattr(cand, "target_function", "") or ""
    graph: dict[str, set[str]] = {cid: set() for cid in spans}
    ids = list(spans)
    for pos, left in enumerate(ids):
        for right in ids[pos + 1:]:
            conflict = False
            if spans[left] is None or spans[right] is None:
                conflict = True
            elif funcs.get(left) and funcs.get(left) == funcs.get(right):
                conflict = True
            else:
                lfile, lstart, lend = spans[left]
                rfile, rstart, rend = spans[right]
                if lfile == rfile and lstart <= rend and rstart <= lend:
                    conflict = True
            if conflict:
                graph[left].add(right)
                graph[right].add(left)
    return graph


def compose_batches(
    candidates: list, max_size: int = 4,
) -> list[list]:
    """Greedily pack conflict-free batches in pool order.

    Candidates keep their incoming (confidence) order; each candidate joins
    the first batch it does not conflict with, else starts a new batch.
    Batches larger than max_size are split. A conflicting pair never shares
    a batch; singletons always validate alone.
    """
    cap = max(1, int(max_size or 1))
    graph = conflict_graph(candidates or [])
    batches: list[list] = []
    batched_ids: list[set[str]] = []
    for cand in candidates or []:
        cid = getattr(cand, "candidate_id", "") or ""
        placed = False
        for batch, ids in zip(batches, batched_ids):
            if len(batch) >= cap:
                continue
            if not (graph.get(cid, set()) & ids):
                batch.append(cand)
                ids.add(cid)
                placed = True
                break
        if not placed:
            batches.append([cand])
            batched_ids.append({cid})
    return batches
