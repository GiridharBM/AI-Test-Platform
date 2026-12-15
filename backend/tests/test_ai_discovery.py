"""Tests for optional AI-assisted discovery notes (advisory only)."""

from app.agents import llm
from app.core import config
from app.models.codemap import CodeMap, SourceFunction, SourceModule
from app.models.test_plan import TestPlan, TestPlanSummary
import pytest

from app.services import ai_discovery as ai_disc



@pytest.fixture(autouse=True)
def _clean_registry():
    saved_backends = dict(llm._BACKENDS)
    saved_local = llm._LOCAL_BACKEND
    yield
    llm._BACKENDS.clear()
    llm._BACKENDS.update(saved_backends)
    llm._LOCAL_BACKEND = saved_local


def _enable(monkeypatch):
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "DISCOVER_AI_ENABLED", True)
    monkeypatch.setattr(config, "LLM_PROVIDER", "disc-fake")


class _FakeTargetsBackend:
    name = "disc-fake"

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def analyze(self, context):
        return None

    def suggest_tests(self, context):
        return None

    def suggest_fix(self, context, findings):
        return None

    def suggest_targets(self, context):
        self.calls.append(context)
        if self.error is not None:
            raise self.error
        return self.result


def _codemap():
    from datetime import datetime, timezone

    return CodeMap(
        project_id="p", created_at=datetime.now(timezone.utc),
        source_modules=[SourceModule(
            path="calc.py", language="python",
            functions=[SourceFunction(
                name="add", qualified_name="add",
                file_path="calc.py", line_start=1, line_end=3,
                args=["a", "b"])])])


def _plan():
    from datetime import datetime, timezone

    return TestPlan(
        project_id="p", created_at=datetime.now(timezone.utc),
        specs=[],
        summary=TestPlanSummary(
            total_specs=0, critical_count=0, high_count=0, medium_count=0,
            low_count=0),
        warnings=[])


class TestAiDiscovery:
    def test_grounded_note_appended_specs_untouched(self, monkeypatch):
        _enable(monkeypatch)
        fake = _FakeTargetsBackend(result=[
            {"target_qualified_name": "add",
             "note": "boundary inputs matter here."},
        ])
        llm.register_backend("disc-fake", fake)
        plan = _plan()
        warnings = ai_disc.maybe_append_ai_discovery(plan, _codemap())
        assert any("advisory" in w for w in warnings)
        assert any("boundary inputs" in w for w in plan.warnings)
        assert plan.specs == []
        assert plan.summary.total_specs == 0
        assert len(fake.calls) == 1

    def test_unknown_target_dropped(self, monkeypatch):
        _enable(monkeypatch)
        fake = _FakeTargetsBackend(result=[
            {"target_qualified_name": "nope",
             "note": "look here."},
        ])
        llm.register_backend("disc-fake", fake)
        plan = _plan()
        warnings = ai_disc.maybe_append_ai_discovery(plan, _codemap())
        assert plan.warnings == []
        assert any("dropped" in w for w in warnings)

    def test_disabled_and_unavailable_are_silent(self, monkeypatch):
        plan = _plan()
        assert ai_disc.maybe_append_ai_discovery(plan, _codemap()) == []
        _enable(monkeypatch)
        fake = _FakeTargetsBackend(error=RuntimeError("down"))
        llm.register_backend("disc-fake", fake)
        plan = _plan()
        warnings = ai_disc.maybe_append_ai_discovery(plan, _codemap())
        assert plan.warnings == []
        assert any("unavailable" in w for w in warnings)
