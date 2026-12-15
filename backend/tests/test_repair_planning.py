"""Tests for deterministic repair planning: grouping, conflicts, batches."""

from app.models.diagnosis import DiagnosisFinding, SourceLocation
from app.services import repair_planning as planning
from app.services.repair import RepairCandidate


def _finding(test_function, qualified_name, confidence=0.5,
             category="assertion", file="t.py"):
    locs = [] if qualified_name is None else [SourceLocation(
        source_file="s.py", line_start=1, line_end=5,
        qualified_name=qualified_name, confidence=confidence)]
    return DiagnosisFinding(
        finding_id="f-" + test_function, test_file=file,
        test_function=test_function, status="failed",
        failure_signature="assertion", category=category,
        linked_locations=locs)


def _diag(findings):
    from app.models.diagnosis import DiagnosisResult
    from datetime import datetime, timezone

    return DiagnosisResult(
        project_id="p", created_at=datetime.now(timezone.utc),
        findings=findings)


def _cand(cid, file="calc.py", loc="L2", func="add"):
    return RepairCandidate(
        candidate_id=cid, file_path=file, source_location=loc,
        operation="replace", before="return a - b", after="return a + b",
        target_function=func)


class TestBuildRepairTargets:
    def test_multiple_tests_one_defect_grouped(self):
        diag = _diag([
            _finding("test_add_a", "calc.add", 0.5),
            _finding("test_add_b", "calc.add", 0.8),
            _finding("test_add_c", "calc.add", 0.6),
        ])
        targets, ungrouped = planning.build_repair_targets(diag)
        assert len(targets) == 1
        assert targets[0].qualified_name == "calc.add"
        assert sorted(targets[0].test_functions) == [
            "test_add_a", "test_add_b", "test_add_c"]
        assert targets[0].confidence == 0.8
        assert ungrouped == []

    def test_independent_defects_stay_separate(self):
        diag = _diag([
            _finding("test_add", "calc.add"),
            _finding("test_sub", "calc.sub"),
        ])
        targets, ungrouped = planning.build_repair_targets(diag)
        assert sorted(t.qualified_name for t in targets) == [
            "calc.add", "calc.sub"]
        assert targets[0].depends_on == [] and targets[1].depends_on == []

    def test_shared_failing_test_links_dependents(self):
        diag = _diag([
            _finding("test_both", "calc.add"),
            _finding("test_both", "calc.sub"),
            _finding("test_add_only", "calc.add"),
        ])
        targets, _ = planning.build_repair_targets(diag)
        by_name = {t.qualified_name: t for t in targets}
        assert by_name["calc.add"].depends_on == ["calc.sub"]
        assert by_name["calc.sub"].depends_on == ["calc.add"]

    def test_ambiguous_findings_never_grouped(self):
        diag = _diag([
            _finding("test_exc", "calc.add", category="exception"),
            _finding("test_bare", None),
        ])
        targets, ungrouped = planning.build_repair_targets(diag)
        assert targets == []
        assert sorted(ungrouped) == ["test_bare", "test_exc"]

    def test_same_file_disjoint_evidence_stays_independent(self):
        diag = _diag([
            _finding("test_first", "mod.first"),
            _finding("test_second", "mod.second"),
        ])
        targets, _ = planning.build_repair_targets(diag)
        assert len(targets) == 2
        assert all(t.depends_on == [] for t in targets)


class TestConflictGraph:
    def test_same_line_conflicts(self):
        graph = planning.conflict_graph([
            _cand("a", loc="L2"), _cand("b", loc="L2")])
        assert graph == {"a": {"b"}, "b": {"a"}}

    def test_disjoint_lines_independent(self):
        graph = planning.conflict_graph([
            _cand("a", loc="L2", func="add"), _cand("b", loc="L5", func="sub")])
        assert graph == {"a": set(), "b": set()}

    def test_same_function_conservative_conflict(self):
        graph = planning.conflict_graph([
            _cand("a", loc="L2", func="add"),
            _cand("b", loc="L5", func="add")])
        assert graph["a"] == {"b"}

    def test_different_functions_no_conflict(self):
        graph = planning.conflict_graph([
            _cand("a", loc="L2", func="add"),
            _cand("b", loc="L5", func="sub")])
        assert graph == {"a": set(), "b": set()}

    def test_unparseable_location_conflicts_all(self):
        graph = planning.conflict_graph([
            _cand("a", loc="L2"), _cand("b", loc="bogus")])
        assert graph["a"] == {"b"} and graph["b"] == {"a"}


class TestComposeBatches:
    def test_packs_independent_in_pool_order(self):
        cands = [_cand("a", loc="L2", func="add"),
                 _cand("b", loc="L5", func="sub")]
        batches = planning.compose_batches(cands, max_size=4)
        assert [[c.candidate_id for c in b] for b in batches] == [["a", "b"]]

    def test_conflicting_pair_splits(self):
        cands = [_cand("a", loc="L2", func="add"),
                 _cand("b", loc="L2", func="sub")]
        batches = planning.compose_batches(cands, max_size=4)
        assert [[c.candidate_id for c in b] for b in batches] == [["a"], ["b"]]

    def test_max_size_splits(self):
        cands = [_cand("a", loc="L2", func="add"),
                 _cand("b", loc="L5", func="sub"),
                 _cand("c", loc="L9", func="mul")]
        batches = planning.compose_batches(cands, max_size=2)
        assert [[c.candidate_id for c in b] for b in batches] == [["a", "b"], ["c"]]
