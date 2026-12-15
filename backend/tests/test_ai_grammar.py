"""F1 tests: expanded AI test-body grammar.

Covers each newly supported construct (positive), each still-unsupported
or dangerous variant (negative), nesting combinations, aliases and
indirect access, malformed/truncated output, enforced caps, and fallback.
Live-model behavior is assessed separately; these tests pin the validator.
"""

import pytest

from app.agents import llm
from app.core import config
from app.services import ai_testgen as ai_gen
from test_ai_testbodies import (
    _ai_content,
    _enable,
    _FakeSuggestBackend,
    _mk_artifacts,
    _mk_result,
    _spec,
)


@pytest.fixture(autouse=True)
def _clean_registry():
    saved_backends = dict(llm._BACKENDS)
    saved_local = llm._LOCAL_BACKEND
    yield
    llm._BACKENDS.clear()
    llm._BACKENDS.update(saved_backends)
    llm._LOCAL_BACKEND = saved_local


def _applied_body(tmp_path, monkeypatch, body, **overrides):
    """Run one AI spec through the full suggest+render path."""
    _enable(monkeypatch)
    llm.register_backend(
        "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body, **overrides)]))
    _, plan, codemap, profile = _mk_artifacts(tmp_path)
    result = _mk_result(plan, codemap, profile)
    warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
    return result, warnings


# ── Positive: newly supported constructs ────────────────────────────────

class TestSupportedConstructs:
    @pytest.mark.parametrize("body", [
        # if/elif/else branches
        "r = add(-1, -2)\nif r < 0:\n    assert r == -3\nelse:\n    assert r == 0",
        "r = add(1, 2)\nif r < 0:\n    assert r == -1\nelif r == 3:\n    assert r == 3\nelse:\n    assert r == 0",
        # bounded for loops
        "total = 0\nfor i in range(3):\n    total = add(total, i)\nassert total == 3",
        "seen = []\nfor v in [1, 2, 3]:\n    if v > 0:\n        seen.append(v)\n    else:\n        seen.append(0)\nassert seen == [1, 2, 3]",
        "total = 0\nfor i in range(10, 0, -1):\n    total += 1\nassert total == 10",
        "total = 0\nfor i in range(5, 5):\n    total += 1\nassert total == 0",
        # loop over a name bound to a literal
        "cases = [1, 2]\nfor c in cases:\n    assert add(c, 0) == c",
        # break / continue shorten loops only
        "hits = 0\nfor i in range(10):\n    if i == 2:\n        hits += 1\n        break\nassert hits == 1",
        "total = 0\nfor i in range(5):\n    if i == 0:\n        continue\n    total += 1\nassert total == 4",
        # comprehensions
        "got = [add(i, i) for i in range(3)]\nassert got == [0, 2, 4]",
        "got = [add(i, 0) for i in range(5) if i > 1]\nassert got == [2, 3, 4]",
        "got = {add(i, 0) for i in [1, 2]}\nassert got == {1, 2}",
        "pairs = {i: add(i, 0) for i in [1, 2]}\nassert pairs == {1: 1, 2: 2}",
        "total = sum(add(i, 0) for i in range(3))\nassert total == 3",
        # nested helpers, incl. forward reference and composition
        "def double(n):\n    return add(n, n)\nassert double(4) == 8",
        "def inc(x):\n    return add(x, 1)\ndef double(x):\n    return add(x, x)\nassert inc(double(2)) == 5",
        "def with_default(x, step=1):\n    return add(x, step)\nassert with_default(2) == 3",
        "def check(x):\n    '''Check one value.'''\n    assert x == 1\nseen = check(1)\nassert add(1, 0) == 1",
        "k = 2\ndef h(x):\n    assert x == k and x == 2\nr = h(2)\nassert add(1, 0) == 1",
    ])
    def test_accepted_constructs(self, body, tmp_path, monkeypatch):
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        content = _ai_content(result)
        assert "NotImplementedError" not in content, warnings
        assert "with complete bodies" in " ".join(warnings)

    def test_pytest_raises_variants_accepted(self, tmp_path, monkeypatch):
        bodies = [
            "with pytest.raises(ValueError):\n    int('x')",
            'with pytest.raises((ValueError, TypeError)):\n    int("x")',
            'with pytest.raises(ValueError, match="invalid"):\n    int("x")',
        ]
        for body in bodies:
            _enable(monkeypatch)
            llm.register_backend(
                "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
            _, plan, codemap, profile = _mk_artifacts(tmp_path)
            result = _mk_result(plan, codemap, profile)
            ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
            content = _ai_content(result)
            assert "import pytest" in content
            assert "NotImplementedError" not in content

    def test_forward_reference_accepted(self, tmp_path, monkeypatch):
        # Python resolves helper names at call time, so definition order
        # within the body is not significant; the sandbox (not the
        # validator) reports a genuine NameError as an ordinary failure.
        body = "assert double(4) == 8\ndef double(n):\n    return add(n, n)"
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" not in _ai_content(result)

    def test_nested_control_flow_two_levels(self, tmp_path, monkeypatch):
        body = ("total = 0\nfor i in range(3):\n"
                "    if i > 0:\n        total = add(total, i)\n"
                "assert total == 3")
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" not in _ai_content(result)

    def test_str_literal_iterable_accepted(self, tmp_path, monkeypatch):
        body = 'seen = []\nfor ch in "ab":\n    seen = seen + [ch]\nassert seen == ["a", "b"]'
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" not in _ai_content(result)


# ── Negative: still unsupported or dangerous ────────────────────────────

class TestUnsupportedConstructs:
    @pytest.mark.parametrize("body,fragment", [
        ("while True:\n    assert add(1, 2) == 3", "while loops"),
        ("import os\nassert True", "imports are renderer-controlled"),
        ("from pytest import raises\nassert True", "imports are renderer-controlled"),
        ("for i in range(n):\n    assert add(i, 0) == i", "constant ints"),
        ("for i in range(10**9):\n    assert add(i, 0) == i", "constant ints"),
        ("for i in range(True):\n    assert add(i, 0) == i", "constant ints"),
        ("for i in range():\n    assert add(i, 0) == i", "constant ints"),
        ("for i in data:\n    assert add(i, 0) == i", "inline literal"),
        ("for k, v in [(1, 2)]:\n    assert add(k, v) == 3", "simple name"),
        ("for i in range(3):\n    assert add(i, 0) == i\nelse:\n    assert True", "for-else"),
        ("total = [add(i, i) for i in range(3) for j in range(2)]\nassert True",
         "single generator"),
        ("total = [add(i, i) for i in data]\nassert True", "unbounded"),
        ("def h():\n    import os\n    assert True\nassert True", "imports are"),
        ("@decorator\ndef h():\n    assert True\nassert True", "decorators"),
        ("def h(x: int):\n    assert x == 1\nassert True", "annotations"),
        ("def h(*args):\n    assert True\nassert True", "positional args"),
        ("def h(a=b):\n    assert True\nassert True", "constants"),
        ("def h():\n    return h()\nassert True", "recursive"),
        ("def a():\n    return b()\ndef b():\n    return a()\nassert True",
         "recursive"),
        ("async def h():\n    assert True\nassert True", "async"),
        ("with open('f') as fh:\n    assert True", "pytest.raises"),
        ("with pytest.raises(ValueError) as e:\n    assert True",
         "as-targets"),
        ("with pytest.raises(MadeUpError):\n    assert True", "builtin exceptions"),
        ("with pytest.raises(ValueError, match=42):\n    assert True",
         "short string"),
        ("x = 1\nassert x", "concrete expected value"),
        ("global x\nassert True", "global"),
        ("x = 1\nassert (y := 2) == 2", "walrus"),
        ("a, *b = [1, 2]\nassert True", "simple name assignment"),
        ("x = 1\nif x:\n    if x:\n        if x:\n            assert x == 1",
         "nesting"),
        ("class A:\n    pass\nassert True", "class definitions"),
        ("x = lambda: 1\nassert True", "lambdas"),
        ("def h():\n    yield 1\nassert add(0, 0) == 0", "generators"),
        ("x = 1\nraise ValueError('x')", "assert instead"),
    ])
    def test_refused_constructs_fall_back(
        self, body, fragment, tmp_path, monkeypatch
    ):
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any(fragment in w for w in warnings), warnings

    @pytest.mark.parametrize("call", [
        "open", "input", "print", "eval", "exec", "compile", "getattr",
        "setattr", "globals", "locals", "vars", "dir", "help", "exit",
        "__import__",
    ])
    def test_dangerous_callables_unknown(self, call, tmp_path, monkeypatch):
        body = f"x = {call}(1)\nassert x == 1"
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("unknown name" in w for w in warnings), warnings

    def test_attribute_call_refused(self, tmp_path, monkeypatch):
        body = 'x = "a,b".split(",")\nassert x == ["a", "b"]'
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("attribute access" in w for w in warnings), warnings


# ── Enforced caps ───────────────────────────────────────────────────────

class TestEnforcedCaps:
    def test_node_count_cap(self, tmp_path, monkeypatch):
        expr = "0"
        for _ in range(180):
            expr = f"add({expr}, 0)"
        body = f"assert {expr} == 0"
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("AST nodes" in w for w in warnings), warnings

    def test_string_cap(self, tmp_path, monkeypatch):
        body = f"x = '{'y' * 1500}'\nassert len(x) == 1500"
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("size cap" in w for w in warnings), warnings

    def test_collection_cap(self, tmp_path, monkeypatch):
        body = f"xs = [{', '.join(str(i) for i in range(120))}]\nassert len(xs) == 120"
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("size cap" in w for w in warnings), warnings

    def test_deep_nesting_refused(self, tmp_path, monkeypatch):
        body = "x = 1\nif x:\n    if x:\n        if x:\n            assert x == 1"
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)
        assert any("nesting" in w for w in warnings), warnings

    def test_pathological_nesting_fails_safe(self, tmp_path, monkeypatch):
        # 400-deep call nesting: node cap or parser guard must refuse it;
        # either way the thread must not crash and the scaffold stands.
        expr = "1"
        for _ in range(400):
            expr = f"add({expr}, 0)"
        body = f"assert {expr} == 1"
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        _, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        warnings = ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        assert "NotImplementedError" in _ai_content(result)


# ── Sandbox integration for richer files ────────────────────────────────

class TestRicherSandboxIntegration:
    def test_richer_file_lands_executable(self, tmp_path, monkeypatch):
        from app.services import project_ingestion as ingestion
        from app.services.test_generator import write_generated_files
        import ast as _ast

        body = ("total = 0\nfor i in range(3):\n    total = add(total, i)\n"
                "assert total == 3\n"
                "with pytest.raises(ValueError):\n    int('x')")
        _enable(monkeypatch)
        llm.register_backend(
            "c1b-fake", _FakeSuggestBackend(result=[_spec(body=body)]))
        pid, plan, codemap, profile = _mk_artifacts(tmp_path)
        result = _mk_result(plan, codemap, profile)
        ai_gen.apply_ai_suggestions(result, plan, codemap, profile)
        write_generated_files(result, tmp_path)
        path = tmp_path / pid / "generated_tests" / "test_ai_calc.py"
        content = path.read_text(encoding="utf-8")
        _ast.parse(content)
        assert "import pytest" in content
        assert "for i in range(3):" in content
        assert "NotImplementedError" not in content
