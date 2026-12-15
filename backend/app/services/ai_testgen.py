"""Optional AI-assisted test generation (Milestone 17-C1).

Additive layer over deterministic scaffolds: AI-suggested specs are
validated, grounded in the codemap, capped, and rendered with the SAME
deterministic renderer into SEPARATE test_ai_*.py files. Those files flow
through the unchanged write + sandbox-execute path. Raw model text is never
written to disk and never executed.

Gating: ATP_LLM_ENABLED (master) AND GENERATE_AI_ENABLED (stage). Both
default False. Every failure mode — disabled, unavailable runtime, timeout,
malformed or ungrounded output, oversized response — yields the
deterministic baseline plus a warning. No function here raises past its
boundary; unexpected errors become warnings so the pipeline keeps running.
"""

import ast
import re
import textwrap

from app.agents import llm
from app.core import config
from app.models.codemap import CodeMap
from app.models.project import ProjectProfile
from app.models.test_generation import PLATFORM_ORIGIN_AI, GeneratedTestFile
from app.models.test_plan import EdgeCase, TestPlan, TestSpec

# Intentional reuse of the deterministic renderer internals: AI specs must
# produce byte-identical scaffolds to planner specs. A parallel renderer
# would be a second source of truth for test file syntax.
from app.services.test_generator import (
    _build_docstring,
    _build_source_index,
    _detect_framework,
    _is_async_target,
    _render_module,
    _render_pytest_function,
    _render_pytest_method,
)

_AI_FILE_PREFIX = "test_ai_"
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ALLOWED_TARGET_TYPES = {"function", "method", "class"}
_ALLOWED_TEST_TYPES = {"unit", "edge_case", "negative", "integration_hint"}
_ALLOWED_CASE_TYPES = {"none", "empty", "boundary", "negative", "overflow", "boolean"}
_MAX_DROP_REASONS = 5
_MAX_EDGE_DESC_CHARS = 500
_MAX_BODY_LINES = 60
# Sentinel for "not a foldable literal" (identity-compared, never equal).
_MISSING = object()
# Cap on a provider-supplied abstention reason (sanitized single line).
_MAX_ABSTAIN_CHARS = 200
# Marker appended when a source snippet is cut to its char budget, so the
# model can see the evidence is partial instead of guessing past the edge.
_SNIPPET_TRUNCATION_MARKER = "\n# …[truncated]"
# Calls permitted inside AI bodies: grounded targets (checked separately)
# plus this fixed set of side-effect-free builtins. Everything else —
# open, eval, exec, import machinery, attribute access — is rejected.
_SAFE_BUILTINS = frozenset({
    "len", "range", "str", "int", "float", "bool",
    "list", "dict", "tuple", "set", "abs", "min", "max",
    "sum", "sorted", "isinstance", "round", "enumerate", "all", "any",
})


def ai_generation_enabled() -> bool:
    """True only when the master switch and the stage flag are both on."""
    return bool(config.LLM_ENABLED and config.GENERATE_AI_ENABLED)


def _safe_relpath(path: object) -> bool:
    if not isinstance(path, str) or not path or len(path) > 1024:
        return False
    if "\r" in path or "\x00" in path:
        return False
    normalized = path.replace("\\", "/")
    if not normalized.endswith(".py"):
        return False
    if normalized.startswith("/") or ":" in normalized:
        return False
    if ".." in normalized.split("/"):
        return False
    return True


def _sanitize_prose(text: object) -> str:
    """Collapse AI prose to a single line safe for double-quoted literals.

    The deterministic renderer interpolates descriptions into "..." string
    literals, where a bare `"` or trailing `\\` would break syntax. Both are
    replaced (readability preserved); the file-level syntax gate re-verifies.
    """
    clean = " ".join(str(text or "").split())
    return clean.replace("\\", "/").replace('"', "'")[:_MAX_EDGE_DESC_CHARS]


class _BodyChecker(ast.NodeVisitor):
    """Allowlist walker for AI test bodies. Records violations, raises nothing.

    Deny-by-default: generic_visit rejects any node type without an explicit
    visitor, so new syntax forms fail closed. Allowed: flat assignments and
    asserts over constants, assigned locals, grounded targets, and a fixed
    set of side-effect-free builtins; bounded if/for/with(pytest.raises),
    single-generator comprehensions, and restricted nested helpers.
    Forbidden: imports, attribute access, while loops, exceptions handling,
    unbounded iteration, recursion, dynamic execution, and I/O.
    """

    # Exception names permitted in `pytest.raises(...)` (built-in only).
    _RAISES_EXCEPTIONS = frozenset({
        "ValueError", "TypeError", "KeyError", "IndexError",
        "AttributeError", "ZeroDivisionError", "RuntimeError",
        "StopIteration", "AssertionError",
    })
    # Accumulator mutators callable as bare statements (e.g. seen.append(v)).
    # Receiver must be an assigned local; everything else stays denied.
    _MUTATING_METHODS = frozenset({"append", "extend", "add", "update"})

    def __init__(self, target_names: set[str]) -> None:
        self._targets = set(target_names)
        self._assigned: set[str] = set()
        self._literal_lens: dict[str, int] = {}
        self._nest = 0
        self._helper_depth = 0
        self._loop_depth = 0
        self._raises_depth = 0
        self.violations: list[str] = []

    def _deny(self, node: ast.AST, why: str) -> None:
        self.violations.append(
            f"prohibited {type(node).__name__} "
            f"at line {getattr(node, 'lineno', '?')}: {why}"
        )

    def generic_visit(self, node: ast.AST) -> None:  # deny by default
        self._deny(node, "construct not in the allowlist")

    def _visit_children(self, node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            self.visit(child)

    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            self.visit(stmt)

    def _enter_nested(self) -> bool:
        """Enter one nesting level. False (with violation) when over the cap."""
        if self._nest + 1 > config.GENERATE_AI_MAX_NESTING_DEPTH:
            self._deny_node("nesting deeper than "
                            f"{config.GENERATE_AI_MAX_NESTING_DEPTH} levels")
            return False
        self._nest += 1
        return True

    def _deny_node(self, why: str) -> None:
        self.violations.append(f"prohibited construct: {why}")

    def _visit_suite(self, stmts: list) -> None:
        """Validate a statement list with nested-helper forward references.

        Direct-child helper definitions are header-checked and registered
        before any statement runs, so a helper may be called before its
        definition line. Recursive helper sets are rejected as a whole.
        """
        owned: dict[str, object] = {}
        for stmt in stmts:
            if isinstance(stmt, ast.FunctionDef):
                ok, why = self._check_helper_header(stmt)
                if not ok:
                    self._deny(stmt, why)
                    continue
                owned[stmt.name] = stmt
        cyclic = self._helper_cycle(owned) if owned else set()
        for name in owned:
            self._assigned.add(name)
            if name in self._literal_lens:
                del self._literal_lens[name]
        for stmt in stmts:
            if isinstance(stmt, ast.FunctionDef) and stmt.name in cyclic:
                self._deny(stmt, "recursive helpers are not allowed")
                continue
            self.visit(stmt)

    def _check_helper_header(self, node: ast.FunctionDef) -> tuple[bool, str]:
        """Check a nested helper signature. Returns (ok, reason)."""
        if not _NAME_RE.match(node.name or ""):
            return False, f"unsafe helper name {node.name!r}"
        if node.decorator_list:
            return False, "helper decorators are not allowed"
        if node.args.vararg or node.args.kwarg or node.args.kwonlyargs:
            return False, "helper takes simple positional args only"
        for arg in list(node.args.posonlyargs) + list(node.args.args):
            if not isinstance(arg.arg, str) or not _NAME_RE.match(arg.arg):
                return False, "helper takes simple positional args only"
            if arg.annotation is not None:
                return False, "helper annotations are not allowed"
        if node.returns is not None:
            return False, "helper annotations are not allowed"
        for default in list(node.args.defaults):
            if not isinstance(default, ast.Constant):
                return False, "helper defaults must be constants"
        return True, ""

    def _owned_call_edges(self, node: object, owned: dict) -> set[str]:
        """Names from `owned` called under `node`, not descending into
        nested definitions (they form their own blocks). Iterative: hostile
        AST depth must never recurse the Python stack."""
        edges: set[str] = set()
        stack = [node]
        while stack:
            current = stack.pop()
            for child in ast.iter_child_nodes(current):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                      ast.Lambda)):
                    continue
                if (isinstance(child, ast.Call)
                        and isinstance(child.func, ast.Name)
                        and child.func.id in owned):
                    edges.add(child.func.id)
                stack.append(child)
        return edges

    def _helper_cycle(self, owned: dict) -> set[str]:
        """Names participating in a call cycle among owned helpers."""
        edges = {name: self._owned_call_edges(node, owned)
                 for name, node in owned.items()}
        cyclic: set[str] = set()
        for start in owned:
            seen = set()
            stack = [start]
            while stack:
                current = stack.pop()
                for nxt in edges.get(current, ()):
                    if nxt == start:
                        cyclic.add(start)
                        stack.clear()
                        break
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
        return cyclic

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if self._nest == 0:
            # Top-level wrapper created by the validator itself.
            args = node.args
            if (args.args or args.vararg or args.kwonlyargs or args.kwarg
                    or args.defaults):
                self._deny(node, "test function takes no arguments")
                return
            self._nest = 1
            self._visit_suite(node.body)
            self._nest = 0
            return
        # Nested helper: restricted signature, own scope level. Declared
        # parameters behave like assigned locals inside the helper body.
        ok, why = self._check_helper_header(node)
        if not ok:
            self._deny(node, why)
            return
        if not self._enter_nested():
            return
        # Helpers own their scope: they read enclosing names (closures)
        # but their locals — including parameters shadowing outer names —
        # must not leak out (runtime NameError otherwise).
        saved_assigned = set(self._assigned)
        saved_lens = dict(self._literal_lens)
        for arg in list(node.args.posonlyargs) + list(node.args.args):
            self._assigned.add(arg.arg)
            self._literal_lens.pop(arg.arg, None)
        self._helper_depth += 1
        self._visit_suite(node.body)
        self._helper_depth -= 1
        self._assigned = saved_assigned
        self._literal_lens = saved_lens
        self._nest -= 1

    def _track_literal(self, name: str, value: ast.AST) -> None:
        """Remember short literal lengths for bounded loop iteration."""
        length: int | None = None
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            length = len(value.elts)
        elif isinstance(value, ast.Dict):
            length = len(value.keys)
        elif (isinstance(value, ast.Constant)
                and isinstance(value.value, str)):
            length = len(value.value)
        if length is None:
            self._literal_lens.pop(name, None)
        else:
            self._literal_lens[name] = length

    def _visit_comprehension(
        self, node: ast.AST, generators: list, elt_visit
    ) -> None:
        if not self._enter_nested():
            return
        if len(generators) != 1:
            self._deny(node, "comprehensions take a single generator")
            self._nest -= 1
            return
        gen = generators[0]
        if not isinstance(gen.target, ast.Name):
            self._deny(node, "comprehension variable must be a simple name")
            self._nest -= 1
            return
        bound = self._static_iter_len(gen.iter)
        if bound is None:
            self._deny(node, "comprehension iterates an unbounded source")
            self._nest -= 1
            return
        if bound > config.GENERATE_AI_MAX_LOOP_ITERATIONS:
            self._deny(node, "comprehension iterates too many times")
            self._nest -= 1
            return
        self.visit(gen.iter)
        shadowed = gen.target.id in self._assigned
        self._assigned.add(gen.target.id)
        self._literal_lens.pop(gen.target.id, None)
        for condition in gen.ifs:
            self.visit(condition)
        elt_visit()
        if not shadowed:
            self._assigned.discard(gen.target.id)
        self._nest -= 1

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(
            node, node.generators, lambda: self.visit(node.elt))

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(
            node, node.generators, lambda: self.visit(node.elt))

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(
            node, node.generators, lambda: self.visit(node.elt))

    def visit_DictComp(self, node: ast.DictComp) -> None:
        def _visit_pair() -> None:
            self.visit(node.key)
            self.visit(node.value)

        self._visit_comprehension(node, node.generators, _visit_pair)

    def visit_Assign(self, node: ast.Assign) -> None:
        if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            self._deny(node, "only simple name assignment allowed")
            return
        self.visit(node.value)
        self._assigned.add(node.targets[0].id)
        self._track_literal(node.targets[0].id, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if not isinstance(node.target, ast.Name):
            self._deny(node, "only simple name annotation allowed")
            return
        if node.value is not None:
            self.visit(node.value)
            self._track_literal(node.target.id, node.value)
        self._assigned.add(node.target.id)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if not isinstance(node.target, ast.Name):
            self._deny(node, "only simple name assignment allowed")
            return
        if node.target.id not in self._assigned:
            self._deny(node, f"use of unknown name {node.target.id!r}")
            return
        self.visit(node.value)
        self._literal_lens.pop(node.target.id, None)

    def visit_Assert(self, node: ast.Assert) -> None:
        self.visit(node.test)
        if node.msg is not None:
            self.visit(node.msg)
        if isinstance(node.test, ast.Compare) and len(node.test.ops) == 1:
            left = ast.dump(node.test.left)
            if isinstance(node.test.ops[0], ast.Eq) and any(
                ast.dump(comp) == left for comp in node.test.comparators
            ):
                self._deny(node, "tautological comparison")
                return
        concrete = [
            # Identity (not equality): 0 == False and 1 == True in Python,
            # so value comparison would wrongly exclude 0/1 expected values.
            # Call-argument constants count too: `assert add(2, 3)` and
            # `assert is_even(4)` stay legal truthy oracles (bool/None are
            # excluded above) even though they pin no expected value.
            n for n in ast.walk(node.test)
            if isinstance(n, ast.Constant)
            and not isinstance(n.value, bool)
            and n.value is not None
        ]
        if not concrete:
            # Empty collection literals are concrete expectations too
            # (e.g. assert r == []): they carry no scalar constants, but
            # they pin the oracle exactly. Non-empty literals already
            # qualify through their elements above.
            for n in ast.walk(node.test):
                if isinstance(n, (ast.List, ast.Tuple)) and not n.elts:
                    concrete.append(n)
                elif isinstance(n, ast.Dict) and not n.keys:
                    concrete.append(n)
        if not concrete:
            self._deny(node, "assert needs a concrete expected value")

    def visit_Break(self, node: ast.Break) -> None:
        if self._loop_depth == 0:
            self._deny(node, "break outside a loop is not allowed")

    def visit_Continue(self, node: ast.Continue) -> None:
        if self._loop_depth == 0:
            self._deny(node, "continue outside a loop is not allowed")

    def visit_Expr(self, node: ast.Expr) -> None:
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return  # docstring
        if any(isinstance(n, (ast.Yield, ast.YieldFrom))
               for n in ast.walk(node.value)):
            self._deny(node, "generators are not allowed")
            return
        if self._raises_depth > 0 and isinstance(node.value, ast.Call):
            # The call that is expected to raise *is* the assertion here.
            self.visit(node.value)
            return
        if isinstance(node.value, ast.Call) and self._is_allowed_mutation(
            node.value
        ):
            # Accumulator statement such as seen.append(v).
            self.visit(node.value)
            return
        self._deny(node, "bare expression statements are not allowed")

    def visit_If(self, node: ast.If) -> None:
        if not self._enter_nested():
            return
        self.visit(node.test)
        self._visit_suite(node.body)
        self._visit_suite(node.orelse)
        self._nest -= 1

    def _const_int(self, node: ast.AST) -> int | None:
        """Fold an int constant, including a unary +/- sign. None otherwise."""
        if (isinstance(node, ast.Constant) and isinstance(node.value, int)
                and not isinstance(node.value, bool)):
            return node.value
        if (isinstance(node, ast.UnaryOp)
                and isinstance(node.op, (ast.UAdd, ast.USub))):
            inner = self._const_int(node.operand)
            if inner is None:
                return None
            return inner if isinstance(node.op, ast.UAdd) else -inner
        return None

    def _static_iter_len(self, node: ast.AST) -> int | None:
        """Statically known iteration count, or None when unbounded/unknown.

        Accepts range() with constant non-boolean int args, inline
        list/tuple/set/dict/str literals, and names bound earlier to such
        literals. Everything else (including range(n)) is unbounded here.
        """
        if isinstance(node, ast.Call):
            if not (isinstance(node.func, ast.Name) and node.func.id == "range"):
                return None
            if node.keywords or not (1 <= len(node.args) <= 3):
                return None
            values = []
            for arg in node.args:
                folded = self._const_int(arg)
                if folded is None:
                    return None
                values.append(folded)
            try:
                return len(range(*values))
            except (TypeError, OverflowError):
                return None
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return len(node.elts)
        if isinstance(node, ast.Dict):
            return len(node.keys)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return len(node.value)
        if isinstance(node, ast.Name):
            return self._literal_lens.get(node.id)
        return None

    def visit_For(self, node: ast.For) -> None:
        if not self._enter_nested():
            return
        if node.orelse:
            self._deny(node, "for-else is not allowed")
            self._nest -= 1
            return
        if not isinstance(node.target, ast.Name):
            self._deny(node, "loop variable must be a simple name")
            self._nest -= 1
            return
        bound = self._static_iter_len(node.iter)
        if bound is None:
            self._deny(
                node,
                "loop iterable must be range() with constant ints, "
                "an inline literal, or a name bound to one",
            )
            self._nest -= 1
            return
        if bound > config.GENERATE_AI_MAX_LOOP_ITERATIONS:
            self._deny(
                node,
                f"loop iterates {bound} times (cap "
                f"{config.GENERATE_AI_MAX_LOOP_ITERATIONS})",
            )
            self._nest -= 1
            return
        self.visit(node.iter)
        self._assigned.add(node.target.id)
        self._literal_lens.pop(node.target.id, None)
        self._loop_depth += 1
        self._visit_suite(node.body)
        self._loop_depth -= 1
        self._nest -= 1

    def visit_With(self, node: ast.With) -> None:
        if not self._enter_nested():
            return
        if len(node.items) != 1:
            self._deny(node, "only a single pytest.raises block is allowed")
            self._nest -= 1
            return
        item = node.items[0]
        if item.optional_vars is not None:
            self._deny(node, "pytest.raises as-targets are not supported")
            self._nest -= 1
            return
        ctx = item.context_expr
        if not (
            isinstance(ctx, ast.Call)
            and isinstance(ctx.func, ast.Attribute)
            and isinstance(ctx.func.value, ast.Name)
            and ctx.func.value.id == "pytest"
            and ctx.func.attr == "raises"
        ):
            self._deny(node, "only pytest.raises blocks are allowed")
            self._nest -= 1
            return
        if not ctx.args:
            self._deny(node, "pytest.raises needs an exception")
            self._nest -= 1
            return
        exc_names: list = []
        for arg in ctx.args:
            if isinstance(arg, ast.Name) and arg.id in self._RAISES_EXCEPTIONS:
                exc_names.append(arg.id)
            elif (isinstance(arg, ast.Tuple)
                    and all(isinstance(e, ast.Name)
                            and e.id in self._RAISES_EXCEPTIONS
                            for e in arg.elts)):
                exc_names.extend(e.id for e in arg.elts)
            else:
                self._deny(node, "pytest.raises takes builtin exceptions only")
                self._nest -= 1
                return
        if not exc_names:
            self._deny(node, "pytest.raises needs an exception")
            self._nest -= 1
            return
        for keyword in ctx.keywords:
            if keyword.arg != "match" or not (
                isinstance(keyword.value, ast.Constant)
                and isinstance(keyword.value.value, str)
                and len(keyword.value.value) <= config.GENERATE_AI_MAX_STRING_CHARS
            ):
                self._deny(node, "pytest.raises match must be a short string")
                self._nest -= 1
                return
        self._raises_depth += 1
        self._visit_suite(node.body)
        self._raises_depth -= 1
        self._nest -= 1

    def visit_Return(self, node: ast.Return) -> None:
        if self._helper_depth == 0:
            self._deny(node, "return is allowed only inside helpers")
            return
        if node.value is not None:
            self.visit(node.value)

    def visit_Starred(self, node: ast.Starred) -> None:
        self._deny(node, "starred expressions are not allowed")

    # Explicitly denied constructs (clearer than the generic fallback).
    def visit_While(self, node: ast.While) -> None:
        self._deny(node, "while loops are not allowed (use bounded for loops)")

    def visit_Try(self, node: ast.Try) -> None:
        self._deny(node, "try blocks are not allowed")

    def visit_TryStar(self, node: ast.AST) -> None:
        self._deny(node, "try blocks are not allowed")

    def visit_Import(self, node: ast.Import) -> None:
        self._deny(node, "imports are renderer-controlled, never model-written")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self._deny(node, "imports are renderer-controlled, never model-written")

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._deny(node, "class definitions are not allowed")

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._deny(node, "lambdas are not allowed (use named helpers)")

    def visit_Yield(self, node: ast.Yield) -> None:
        self._deny(node, "generators are not allowed")

    def visit_YieldFrom(self, node: ast.YieldFrom) -> None:
        self._deny(node, "generators are not allowed")

    def visit_Await(self, node: ast.Await) -> None:
        self._deny(node, "async constructs are not allowed")

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._deny(node, "async constructs are not allowed")

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._deny(node, "async constructs are not allowed")

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._deny(node, "async constructs are not allowed")

    def visit_Global(self, node: ast.Global) -> None:
        self._deny(node, "global statements are not allowed")

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self._deny(node, "nonlocal statements are not allowed")

    def visit_Delete(self, node: ast.Delete) -> None:
        self._deny(node, "del statements are not allowed")

    def visit_Raise(self, node: ast.Raise) -> None:
        self._deny(node, "raise statements are not allowed (assert instead)")

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self._deny(node, "walrus assignment is not allowed")

    def _is_allowed_mutation(self, call: ast.Call) -> bool:
        """True for allowlisted mutators on assigned locals (seen.append(v))."""
        func = call.func
        return (
            isinstance(func, ast.Attribute)
            and func.attr in self._MUTATING_METHODS
            and isinstance(func.value, ast.Name)
            and func.value.id in self._assigned
        )

    def visit_Call(self, node: ast.Call) -> None:
        if self._is_allowed_mutation(node):
            for arg in node.args:
                if isinstance(arg, ast.Starred):
                    self._deny(node, "starred arguments are not allowed")
                    return
                self.visit(arg)
            for keyword in node.keywords:
                if keyword.arg is None:
                    self._deny(node, "starred arguments are not allowed")
                    return
                self.visit(keyword.value)
            # Length changed: drop any recorded literal length.
            if isinstance(node.func, ast.Attribute) and isinstance(
                node.func.value, ast.Name
            ):
                self._literal_lens.pop(node.func.value.id, None)
            return
        if not isinstance(node.func, ast.Name):
            self._deny(node, "only direct calls allowed (no attribute access)")
            return
        if (
            node.func.id not in self._assigned
            and node.func.id not in self._targets
            and node.func.id not in _SAFE_BUILTINS
        ):
            self._deny(node, f"call to unknown name {node.func.id!r}")
            return
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                self._deny(node, "starred arguments are not allowed")
                return
            self.visit(arg)
        for keyword in node.keywords:
            if keyword.arg is None:
                self._deny(node, "starred arguments are not allowed")
                return
            self.visit(keyword.value)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            if (
                node.id not in self._assigned
                and node.id not in self._targets
                and node.id not in _SAFE_BUILTINS
            ):
                self._deny(node, f"use of unknown name {node.id!r}")
        else:
            self._deny(node, "only Load context allowed")

    # Pure data and operators: recurse.
    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            if len(node.value) > config.GENERATE_AI_MAX_STRING_CHARS:
                self._deny(node, "string literal exceeds size cap")
        elif isinstance(node.value, bytes):
            if len(node.value) > config.GENERATE_AI_MAX_STRING_CHARS:
                self._deny(node, "bytes literal exceeds size cap")

    def _visit_inert(self, node: ast.AST) -> None:
        return

    # Comparison / arithmetic / boolean operators carry no names or calls.
    visit_Eq = _visit_inert
    visit_NotEq = _visit_inert
    visit_Lt = _visit_inert
    visit_LtE = _visit_inert
    visit_Gt = _visit_inert
    visit_GtE = _visit_inert
    visit_Is = _visit_inert
    visit_IsNot = _visit_inert
    visit_In = _visit_inert
    visit_NotIn = _visit_inert
    visit_Add = _visit_inert
    visit_Sub = _visit_inert
    visit_Mult = _visit_inert
    visit_Div = _visit_inert
    visit_Mod = _visit_inert
    visit_Pow = _visit_inert
    visit_FloorDiv = _visit_inert
    visit_MatMult = _visit_inert
    visit_BitAnd = _visit_inert
    visit_BitOr = _visit_inert
    visit_BitXor = _visit_inert
    visit_LShift = _visit_inert
    visit_RShift = _visit_inert
    visit_UAdd = _visit_inert
    visit_USub = _visit_inert
    visit_Not = _visit_inert
    visit_Invert = _visit_inert
    visit_And = _visit_inert
    visit_Or = _visit_inert
    visit_Load = _visit_inert

    def visit_Store(self, node: ast.Store) -> None:
        self._deny(node, "Store context outside assignment target")

    def visit_Del(self, node: ast.Del) -> None:
        self._deny(node, "Del context is not allowed")
    def visit_Compare(self, node: ast.Compare) -> None:
        self._visit_children(node)

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        self._visit_children(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self._visit_children(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        self._visit_children(node)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        self._visit_children(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        self._visit_children(node)

    def visit_List(self, node: ast.List) -> None:
        if len(node.elts) > config.GENERATE_AI_MAX_COLLECTION_LEN:
            self._deny(node, "collection literal exceeds size cap")
            return
        self._visit_children(node)

    def visit_Tuple(self, node: ast.Tuple) -> None:
        if len(node.elts) > config.GENERATE_AI_MAX_COLLECTION_LEN:
            self._deny(node, "collection literal exceeds size cap")
            return
        self._visit_children(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        if len(node.keys) > config.GENERATE_AI_MAX_COLLECTION_LEN:
            self._deny(node, "collection literal exceeds size cap")
            return
        self._visit_children(node)

    def visit_Set(self, node: ast.Set) -> None:
        if len(node.elts) > config.GENERATE_AI_MAX_COLLECTION_LEN:
            self._deny(node, "collection literal exceeds size cap")
            return
        self._visit_children(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._visit_children(node)

    def visit_FormattedValue(self, node: ast.FormattedValue) -> None:
        self._visit_children(node)


def _validate_ai_body(
    spec: TestSpec, target_names: set[str]
) -> tuple[list[str] | None, str | None]:
    """Validate a suggested test body. Returns (indented_lines, None) or (None, reason).

    Invalid bodies fall back to scaffold rendering of the same spec — the
    candidate is kept, only its body is refused.
    """
    body = spec.test_body
    if not isinstance(body, str) or not body.strip():
        return None, "empty test body"
    if "\x00" in body:
        return None, "NUL byte in test body"
    if len(body) > config.GENERATE_AI_MAX_BODY_CHARS:
        return None, (
            f"test body exceeds {config.GENERATE_AI_MAX_BODY_CHARS} chars"
        )
    lines = [ln.rstrip() for ln in textwrap.dedent(body).strip("\n").splitlines()]
    if len(lines) > _MAX_BODY_LINES:
        return None, f"test body exceeds {_MAX_BODY_LINES} lines"
    src = "def _ai_test():\n" + "".join(
        ("    " + ln + "\n") if ln.strip() else "\n" for ln in lines
    )
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return None, f"test body has a syntax error: {exc}"
    except (RecursionError, MemoryError) as exc:
        return None, f"test body too complex to parse: {type(exc).__name__}"
    if len(list(ast.walk(tree))) > config.GENERATE_AI_MAX_BODY_NODES:
        return None, (
            f"test body exceeds {config.GENERATE_AI_MAX_BODY_NODES} AST nodes"
        )
    checker = _BodyChecker(target_names)
    try:
        checker.visit(tree)
    except (RecursionError, MemoryError):
        return None, "test body too deeply nested to validate"
    if checker.violations:
        return None, "test body " + "; ".join(checker.violations[:3])
    return ["    " + ln if ln.strip() else "" for ln in lines], None


def _sanitize_edges(spec: TestSpec) -> tuple[list[EdgeCase], int]:
    """Keep well-formed edge cases; drop the rest. Prose is sanitized.

    Identifiers are strict (reject on mismatch); free-text descriptions are
    passed through _sanitize_prose, then re-verified at the file level by
    the syntax gate in render_ai_files.
    """
    kept: list[EdgeCase] = []
    dropped = 0
    for edge in spec.edge_cases:
        if not _NAME_RE.match(edge.parameter or ""):
            dropped += 1
            continue
        if edge.case_type not in _ALLOWED_CASE_TYPES:
            dropped += 1
            continue
        kept.append(edge.model_copy(
            update={"description": _sanitize_prose(edge.description)}
        ))
    return kept, dropped


def _validate_ai_spec(
    item: object, index: int, source_index: dict
) -> tuple[TestSpec | None, str | None]:
    """Validate one provider suggestion. Returns (spec, None) or (None, reason).

    Accepts raw mappings (validated against the TestSpec schema here) or
    already-validated TestSpec objects (the M17-A layer returns these);
    grounding, identifier, and file safety always apply.
    """
    if isinstance(item, TestSpec):
        spec = item
    else:
        if not isinstance(item, dict):
            return None, f"spec #{index} is not a mapping"
        unknown = set(item) - set(TestSpec.model_fields)
        if unknown:
            return None, f"spec #{index} has unsupported fields: {sorted(unknown)}"
        try:
            spec = TestSpec.model_validate(item)
        except Exception as exc:
            return None, f"spec #{index} failed schema validation: {exc}"
    if spec.target_type not in _ALLOWED_TARGET_TYPES:
        return None, f"spec #{index} has unsupported target_type {spec.target_type!r}"
    if spec.test_type not in _ALLOWED_TEST_TYPES:
        return None, f"spec #{index} has unsupported test_type {spec.test_type!r}"
    if spec.target_qualified_name not in source_index:
        return None, (
            f"spec #{index} targets {spec.target_qualified_name!r}, "
            "which is not in the codemap"
        )
    if not _NAME_RE.match(spec.suggested_test_name or ""):
        return None, f"spec #{index} has unsafe test name {spec.suggested_test_name!r}"
    if not _safe_relpath(spec.target_file):
        return None, f"spec #{index} has unsafe target file {spec.target_file!r}"
    edges, _ = _sanitize_edges(spec)
    preconditions = [_sanitize_prose(p) for p in spec.preconditions]
    if edges != list(spec.edge_cases) or preconditions != list(spec.preconditions):
        spec = spec.model_copy(
            update={"edge_cases": edges, "preconditions": preconditions}
        )
    if spec.abstain_reason is not None:
        # Untrusted provider prose surfaced in warnings: single line,
        # printable only, capped. Empty after cleaning means no reason.
        clean = "".join(
            ch for ch in _sanitize_prose(spec.abstain_reason) if ch.isprintable()
        )[:_MAX_ABSTAIN_CHARS]
        if clean != spec.abstain_reason:
            spec = spec.model_copy(update={"abstain_reason": clean or None})
    return spec, None


def _extract_target_snippet(
    source_root, file_path: object, line_start: object, line_end: object,
    budget: int,
) -> str | None:
    """Read a bounded source snippet for one codemap target, or None.

    Fail-closed: unsafe paths, unreadable/missing files, and out-of-range
    line numbers yield None (the caller omits the evidence; the prompt
    tells the model to omit test_body rather than guess). Symlinks are
    resolved and must stay inside source_root.
    """
    from pathlib import Path as _Path

    if source_root is None or budget is None or budget <= 0:
        return None
    if not _safe_relpath(file_path):
        return None
    try:
        start = int(line_start)
        end = int(line_end)
    except (TypeError, ValueError):
        return None
    if start < 1 or end < start:
        return None
    try:
        root = _Path(source_root).resolve()
        candidate = (root / str(file_path)).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        lines = candidate.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return None
    if start > len(lines):
        return None
    snippet = "\n".join(lines[start - 1:min(end, len(lines))])
    if len(snippet) > budget:
        cut = snippet[:budget]
        newline = cut.rfind("\n")
        snippet = (cut if newline <= 0 else cut[:newline]
                   ) + _SNIPPET_TRUNCATION_MARKER
    return snippet


def _threshold_number(node: ast.AST):
    """Fold an int/float literal with optional sign. _MISSING otherwise."""
    if (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)):
        return node.value
    if (isinstance(node, ast.UnaryOp)
            and isinstance(node.op, (ast.UAdd, ast.USub))):
        inner = _threshold_number(node.operand)
        if inner is _MISSING:
            return _MISSING
        return inner if isinstance(node.op, ast.UAdd) else -inner
    return _MISSING


def _extract_boundary_hints(snippet: str, budget: int) -> list:
    """Deterministic threshold neighbours from shown source.

    Collects numeric constants compared against a non-constant operand
    (``n <= 10``, ``90 == score``) and returns below/at/above neighbours
    for ints, the value itself for floats. Pure syntax — no execution, no
    assumption that every constant is meaningful (only Compare operands
    qualify). Bounded by budget; sorted for determinism.
    """
    if not snippet or budget is None or budget <= 0:
        return []
    try:
        tree = ast.parse(snippet)
    except SyntaxError:
        return []
    found: list = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        for op, comparator in zip(node.ops, node.comparators):
            if not isinstance(
                op, (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)
            ):
                continue
            value = _threshold_number(comparator)
            other = node.left
            if value is _MISSING:
                value = _threshold_number(node.left)
                other = comparator
            if value is _MISSING or _threshold_number(other) is not _MISSING:
                continue  # both sides constant: not a threshold
            if isinstance(value, int):
                found.extend((value - 1, value, value + 1))
            else:
                found.append(value)
    hints = sorted(set(found), key=lambda v: (float(v), isinstance(v, float)))
    return hints[:budget]


def _unresolved_helper_calls(snippet: str, known: set[str]) -> set[str]:
    """Names the shown code calls that nothing accounts for.

    A called Name is resolved when it is a planned target, a safe
    builtin, or defined (def/class) in the snippet itself. Attribute
    calls (obj.method) are someone else's contract — never counted.
    Unparseable snippets yield empty (the validator judges the body).
    """
    try:
        tree = ast.parse(snippet)
    except SyntaxError:
        return set()
    defined = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            defined.add(node.name)
    raised = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise):
            parts = [p for p in (node.exc, node.cause) if p is not None]
            for part in parts:
                for sub in ast.walk(part):
                    if (isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Name)):
                        raised.add(sub.func.id)
    resolved = set(known) | defined | raised | set(_SAFE_BUILTINS)
    return {
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id not in resolved
    }


def _build_context(
    plan: TestPlan, codemap: CodeMap, source_index: dict,
    source_root=None,
) -> dict:
    """Minimal bounded context: target identities and signatures only.

    No file contents are sent: the provider needs names, files, and argument
    lists to propose specs, and everything it returns is validated and
    grounded before use.
    """
    del codemap  # signatures come from source_index; kept for signature clarity
    evidence_budget = (
        config.GENERATE_AI_MAX_CONTEXT_EVIDENCE_CHARS
        if source_root is not None else 0
    )
    targets = []
    for spec in plan.specs[: config.GENERATE_AI_MAX_SPECS]:
        entry = {
            "qualified_name": spec.target_qualified_name,
            "file": spec.target_file,
            "type": spec.target_type,
            "priority": spec.priority,
            "risk_score": spec.risk_score,
        }
        args = getattr(source_index.get(spec.target_qualified_name), "args", None)
        if args:
            entry["args"] = list(args)[:20]
        if evidence_budget > 0:
            info = source_index.get(spec.target_qualified_name)
            snippet = _extract_target_snippet(
                source_root,
                getattr(info, "file_path", None),
                getattr(info, "line_start", None),
                getattr(info, "line_end", None),
                min(config.GENERATE_AI_MAX_SOURCE_CHARS_PER_TARGET,
                    evidence_budget),
            )
            if snippet is not None:
                entry["source"] = snippet
                evidence_budget -= len(snippet)
                hints = _extract_boundary_hints(
                    snippet, config.GENERATE_AI_MAX_BOUNDARY_HINTS)
                if hints:
                    entry["boundary_hints"] = hints
        targets.append(entry)
    return {
        "project_id": plan.project_id,
        "language": "python",
        "framework": "pytest",
        "targets": targets,
    }


def suggest_ai_specs(
    plan: TestPlan, codemap: CodeMap, source_root=None,
) -> tuple[list[TestSpec], list[str]]:
    """Suggest candidate specs via the provider. Never raises.

    Returns (validated_specs, warnings). Disabled, unavailable, timed-out,
    and malformed outcomes all yield ([], [warning]) so the deterministic
    baseline stands. When source_root is given, each target also carries a
    bounded source snippet so oracles can be derived from visible
    semantics; without it the context keeps its minimal legacy shape.
    """
    warnings: list[str] = []
    try:
        if not ai_generation_enabled():
            return [], []
        source_index = _build_source_index(codemap)
        context = _build_context(plan, codemap, source_index, source_root)
        raw = llm.suggest_tests(context)
    except Exception as exc:
        return [], [f"AI test suggestion unavailable: {exc}"]
    if raw is None:
        return [], ["AI test suggestion returned no candidates."]
    if len(raw) > config.GENERATE_AI_MAX_SPECS:
        warnings.append(
            f"AI suggested {len(raw)} specs; truncated to "
            f"{config.GENERATE_AI_MAX_SPECS}."
        )
        raw = raw[: config.GENERATE_AI_MAX_SPECS]
    specs: list[TestSpec] = []
    dropped = 0
    reasons: list[str] = []
    evidenced = {
        t.get("qualified_name") for t in context.get("targets", [])
        if isinstance(t, dict) and "source" in t
    }
    snippets = {
        t.get("qualified_name"): t.get("source") for t in context.get("targets", [])
        if isinstance(t, dict) and "source" in t
    }
    known_names = {_short_name(qn) for qn in source_index} | set(_SAFE_BUILTINS)
    for index, item in enumerate(raw):
        spec, reason = _validate_ai_spec(item, index, source_index)
        if spec is None:
            dropped += 1
            if len(reasons) < _MAX_DROP_REASONS:
                reasons.append(reason or "rejected")
            continue
        # Evidence bookkeeping is intake-side truth, never provider data:
        # a model-claimed flag is overwritten from the context just sent.
        spec = spec.model_copy(update={
            "has_source_evidence": spec.target_qualified_name in evidenced})
        if spec.test_body and spec.has_source_evidence:
            # Deterministic insufficient-evidence abstention: the model saw
            # this snippet, and the snippet calls helpers nothing accounts
            # for (not planned, not builtins, not defined alongside). Any
            # oracle would invent their behaviour — withhold the body so it
            # renders as a scaffold with a reason instead of failing blind.
            snippet = snippets.get(spec.target_qualified_name) or ""
            unknown = sorted(
                _unresolved_helper_calls(snippet, known_names))
            if unknown:
                helpers = ", ".join(f"{u!r}" for u in unknown)
                # Single-voiced downstream: the reason rides on the spec and
                # surfaces once as the partition's "AI abstained" warning.
                spec = spec.model_copy(update={
                    "test_body": None,
                    "abstain_reason": (
                        f"withheld: calls unknown helper(s) {helpers}")})
        specs.append(spec)
    if dropped:
        extra = f" (+{dropped - len(reasons)} more)" if dropped > len(reasons) else ""
        warnings.append(
            f"Dropped {dropped} invalid AI spec(s): {'; '.join(reasons)}{extra}."
        )
    if not specs:
        warnings.append("No valid AI specs remained; using deterministic baseline.")
    return specs, warnings


def _short_name(qualified: str) -> str:
    return qualified.rsplit(".", 1)[-1]


def _partition_bodies(
    specs: list[TestSpec], source_index: dict, evidence_requested: bool = False,
) -> tuple[list[tuple[TestSpec, list[str]]], list[TestSpec], list[str]]:
    """Split specs into completed-body and scaffold groups.

    Returns (completed, scaffolds, warnings) where completed holds
    (spec, body_lines). Outcome taxonomy, kept distinct:
    - explicit abstention (no body + abstain_reason) -> scaffold + warning;
    - silent no-body -> scaffold, no warning (legacy);
    - unusable body -> scaffold + refusal warning (with an evidence
      note when evidence was requested but unavailable for the target);
    - provider failure / empty result -> handled by the caller.
    Completed bodies are v1-scoped to synchronous function targets.
    """
    completed: list[tuple[TestSpec, list[str]]] = []
    scaffolds: list[TestSpec] = []
    warnings: list[str] = []
    for spec in specs:
        if not spec.test_body:
            if spec.abstain_reason:
                warnings.append(
                    f"AI abstained for {spec.target_qualified_name} "
                    f"({spec.abstain_reason}); rendered as scaffold."
                )
            scaffolds.append(spec)
            continue
        if spec.target_type != "function":
            warnings.append(
                f"AI body for {spec.target_qualified_name} ignored: "
                "complete bodies support function targets only; "
                "rendered as scaffold."
            )
            scaffolds.append(spec)
            continue
        if _is_async_target(spec, source_index):
            warnings.append(
                f"AI body for {spec.target_qualified_name} ignored: "
                "complete bodies support synchronous targets only; "
                "rendered as scaffold."
            )
            scaffolds.append(spec)
            continue
        target_names = {_short_name(spec.target_qualified_name)}
        body, reason = _validate_ai_body(spec, target_names)
        if body is None:
            note = (
                " No source evidence was available for this target."
                if evidence_requested and not spec.has_source_evidence
                else ""
            )
            warnings.append(
                f"AI body for {spec.target_qualified_name} refused "
                f"({reason}); rendered as scaffold.{note}"
            )
            scaffolds.append(spec)
            continue
        completed.append((spec, body))
    return completed, scaffolds, warnings


def _render_ai_module(
    module_path: str,
    mod_name: str,
    completed: list[tuple[TestSpec, list[str]]],
    scaffolds: list[TestSpec],
    source_index: dict,
) -> tuple[str, int]:
    """Assemble one AI file with complete bodies plus scaffold remainder.

    Import line exposes exactly the grounded completed targets from the
    extension-less module name; bodies were AST-validated against those
    names. Returns (content, test_functions).
    """
    lines = [
        f'"""Tests for {mod_name} (AI-assisted).',
        "",
        "Generated by AI Test Platform — model-suggested bodies validated locally.",
        '"""',
        "",
    ]
    names = sorted({_short_name(spec.target_qualified_name) for spec, _ in completed})
    lines.append(f"from {mod_name} import {', '.join(names)}")
    if any("pytest.raises(" in line for _, body in completed for line in body):
        # Bodies never import (Import nodes are rejected); the single
        # standard-library test import they may need is emitted here by the
        # renderer, never from model text.
        lines.append("import pytest")
    lines.append("")
    func_count = 0
    for spec, body in sorted(completed, key=lambda item: item[0].suggested_test_name):
        lines.append(f"def {spec.suggested_test_name}():")
        lines.extend(_build_docstring(spec, ""))
        lines.extend(body)
        lines.append("")
        func_count += 1
    func_specs = [s for s in scaffolds if s.target_type != "method"]
    for spec in sorted(func_specs, key=lambda s: s.suggested_test_name):
        funcs, _ = _render_pytest_function(lines, spec, source_index)
        func_count += funcs
    class_groups: dict[str, list[TestSpec]] = {}
    for spec in scaffolds:
        if spec.target_type == "method":
            class_groups.setdefault(spec.target_qualified_name.rsplit(".", 1)[0], []).append(spec)
    for class_name in sorted(class_groups.keys()):
        lines.append(f"class Test{class_name}:")
        lines.append(f'    """Tests for {class_name}.')
        lines.append('    """')
        lines.append("")
        lines.append("    def setup_method(self):")
        lines.append('        """Set up test instance."""')
        lines.append("        pass  # TODO: instantiate " + class_name)
        lines.append("")
        for spec in class_groups[class_name]:
            funcs, _ = _render_pytest_method(lines, spec, source_index, indent="    ")
            func_count += funcs
    return "\n".join(lines) + "\n", func_count


def render_ai_files(
    specs: list[TestSpec], codemap: CodeMap, framework: str,
    evidence_requested: bool = False,
) -> tuple[list[GeneratedTestFile], list[TestSpec], int, int, list[str]]:
    """Render validated specs, completing bodies where valid.

    Returns (files, kept_specs, completed_count, total_test_functions,
    warnings). Modules without a valid body keep the byte-identical
    deterministic scaffold path; modules with bodies use AI assembly behind
    the same size cap and syntax gate. Every file must parse as Python.
    evidence_requested only tunes refusal/abstention warning labels.
    """
    warnings: list[str] = []
    source_index = _build_source_index(codemap)
    by_module: dict[str, list[TestSpec]] = {}
    for spec in specs:
        by_module.setdefault(spec.target_file, []).append(spec)
    files: list[GeneratedTestFile] = []
    kept_specs: list[TestSpec] = []
    completed_count = 0
    total_functions = 0
    pytest_only_warned = False
    for module_path in sorted(by_module.keys()):
        stem = module_path.rsplit("/", 1)[-1]
        core = stem[:-3] if stem.endswith(".py") else stem
        if not _NAME_RE.match(core):
            warnings.append(
                f"AI specs for {module_path} dropped: unsafe module file name."
            )
            continue
        module_specs = by_module[module_path]
        # mod_name feeds the import line: it must be a bare identifier,
        # never a dotted path (``from calc.py import …`` parses but cannot
        # import — the syntax gate cannot catch that; this check does).
        mod_name = core
        if framework != "pytest":
            if any(s.test_body for s in module_specs) and not pytest_only_warned:
                warnings.append(
                    "AI bodies need the pytest framework; "
                    "rendered scaffolds instead."
                )
                pytest_only_warned = True
            content, func_count, _ = _render_module(
                module_path, module_specs, source_index, framework
            )
            completed_here = 0
        else:
            completed, scaffolds, part_warnings = _partition_bodies(
                module_specs, source_index, evidence_requested
            )
            warnings.extend(part_warnings)
            if not completed:
                content, func_count, _ = _render_module(
                    module_path, module_specs, source_index, framework
                )
                completed_here = 0
            else:
                content, func_count = _render_ai_module(
                    module_path, mod_name, completed, scaffolds, source_index
                )
                completed_here = len(completed)
        content_bytes = len(content.encode("utf-8"))
        if content_bytes > config.MAX_SCAFFOLD_CONTENT_BYTES:
            warnings.append(
                f"AI file {_AI_FILE_PREFIX}{stem} exceeds size cap; truncated."
            )
            content = content.encode("utf-8")[: config.MAX_SCAFFOLD_CONTENT_BYTES].decode(
                "utf-8", errors="ignore"
            )
        try:
            ast.parse(content)
        except SyntaxError as exc:
            warnings.append(
                f"AI file {_AI_FILE_PREFIX}{stem} failed syntax check; "
                f"dropped: {exc}"
            )
            continue
        priorities = [s.priority for s in module_specs]
        files.append(GeneratedTestFile(
            file_path=f"{_AI_FILE_PREFIX}{stem}",
            content=content,
            target_count=len(module_specs),
            priority_range=(
                f"{min(priorities)}-{max(priorities)}"
                if min(priorities) != max(priorities)
                else str(min(priorities))
            ),
            framework=framework,
            origin=PLATFORM_ORIGIN_AI,
        ))
        kept_specs.extend(module_specs)
        completed_count += completed_here
        total_functions += func_count
    return files, kept_specs, completed_count, total_functions, warnings


def apply_ai_suggestions(
    result, plan: TestPlan, codemap: CodeMap, profile: ProjectProfile,
    source_root=None,
) -> list[str]:
    """Single integration point for AI-assisted generation. Never raises.

    Appends rendered AI files to ``result`` (in place) and updates its
    summary. Returns warnings describing the AI outcome for stage history.
    """
    try:
        if not ai_generation_enabled():
            return []
        if not result.files:
            return [
                "AI test suggestion skipped: "
                "no deterministic baseline to extend."
            ]
        specs, warnings = suggest_ai_specs(plan, codemap, source_root)
        out = list(warnings)
        if not specs:
            return out
        framework = _detect_framework(profile)
        ai_files, kept_specs, completed, added_functions, render_warnings = (
            render_ai_files(specs, codemap, framework,
                            evidence_requested=source_root is not None)
        )
        out.extend(render_warnings)
        if not ai_files:
            out.append(
                "No AI files survived rendering; using deterministic baseline."
            )
            return out
        result.files.extend(ai_files)
        result.summary.total_files += len(ai_files)
        result.summary.total_test_functions += added_functions
        for spec in kept_specs:
            result.summary.by_priority[spec.priority] = (
                result.summary.by_priority.get(spec.priority, 0) + 1
            )
            result.summary.by_type[spec.test_type] = (
                result.summary.by_type.get(spec.test_type, 0) + 1
            )
        message = (
            f"AI-assisted generation added {len(ai_files)} test file(s) "
            f"from {len(specs)} candidate spec(s)"
        )
        if completed:
            message += f" ({completed} with complete bodies)"
        out.append(message + ".")
        return out
    except Exception as exc:
        return [f"AI test suggestion skipped: {exc}"]
