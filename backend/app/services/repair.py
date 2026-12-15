"""Bounded source-code repair (Milestone 11).

Consumes a completed M9 re-test result (still-failing verdicts), generates
*evidence-supported* source-code repair candidates, validates each candidate
inside an isolated repair workspace using the existing M6 Docker runner
(single execution mechanism), and returns the first passing candidate (or the
largest conflict-free batch of independently passing candidates, Phase 5A) as
``validated_pending_approval``. Only the explicit approval
endpoint may apply the validated candidate(s) to the original source; afterwards
a final validation runs against the patched original source.

Guarantees & boundaries
-----------------------
* The autonomous repair loop NEVER modifies the original source. Candidate
  application happens exclusively inside a fresh temporary repair workspace
  (copied source + copied generated tests) destroyed after each attempt, so
  candidate N can never contaminate candidate N+1.
* No unlimited loop: at most REPAIR_MAX_ATTEMPTS (hard-capped
  REPAIR_MAX_ATTEMPTS_HARD_MAX) distinct candidates are validated. The
  configured slice is validated in full; independently passing candidates
  are collected and a compatible batch is selected where possible and
  revalidated before approval. Validation never authorizes or applies a
  repair by itself. The loop stops early when no further evidence-supported
  candidate exists.
* Candidates are bounded and explainable: deterministic operator-repair rules
  (binary ``return A op B`` bodies, ``return A cmp B`` comparators, threshold
  guards over arguments/constants, and ``round(...)``-wrapped arithmetic)
  fire only when unique evidence — the function's own name / TestPlan, or
  passing+failing linked test assertions — contradicts the compiled operator.
  No invented behavior, no expected values, no assertion synthesis,
  no fabrication to satisfy a test.
* The same candidate is never executed twice (per-attempt candidate id set).
* Untrusted project code runs only inside the M6 Docker sandbox (no network,
  bounded memory/CPU/timeout, read-only mounts). M6 ``execute_tests`` is
  reused unchanged except for an optional read-only ``source_root`` override.
* Never commits, never pushes, never rewrites Git history.
"""

import ast
import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from app.core import config
from app.models.codemap import SourceFunction
from app.models.diagnosis import CATEGORY_ASSERTION
from app.models.execution import (
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_TIMEOUT,
    STATUS_UNAVAILABLE,
    ExecutedTestFile,
    TestExecutionResult,
)
from app.models.project import (
    INGEST_ORIGIN_USER_PATH,
    INGEST_ORIGIN_USER_UPLOAD,
)
from app.models.repair import (
    ACK_ACKNOWLEDGED,
    ACK_DIGEST_SCHEMA,
    ACK_NOT_REQUIRED,
    ACK_REQUIRED,
    VALID_ACK_STATES,
    APPLICATION_APPLIED,
    APPLICATION_NOT_APPLIED,
    APPROVAL_APPROVED,
    APPROVAL_PENDING,
    APPROVAL_REJECTED,
    FINAL_VALIDATION_FAILED,
    FINAL_VALIDATION_NOT_RUN,
    FINAL_VALIDATION_PASSED,
    FINAL_VALIDATION_UNAVAILABLE,
    PROVENANCE_ORIGIN_USER,
    REPAIR_APPLIED,
    REPAIR_APPROVED,
    REPAIR_BLOCKED,
    REPAIR_FAILED,
    REPAIR_REJECTED,
    REPAIR_TRANSACTION_SCHEMA_VERSION,
    REPAIR_UNAVAILABLE,
    REPAIR_VALIDATED_PENDING_APPROVAL,
    REPAIR_VALIDATING,
    TRUSTED_DECISION_ACCEPT,
    TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS,
    TRUSTED_DECISION_A_FALLBACK,
    TRUSTED_DECISION_INCONCLUSIVE,
    TRUSTED_DECISION_REJECT,
    TRUSTED_FLAG_PROVENANCE_INSUFFICIENT,
    TRUSTED_FLAG_TARGET_RESOLUTION_AMBIGUOUS,
    TRUSTED_FLAG_TRUSTED_EVIDENCE_ABSENT,
    TRUSTED_POLICY_VERSION,
    TRUSTED_REASON_NO_TRUSTED_TRANSITION,
    TRUSTED_REASON_TRUSTED_REGRESSION,
    VALIDATION_FAILED,
    VALIDATION_PASSED,
    VALIDATION_UNAVAILABLE,
    FileScopedStatus,
    FileScopedTestRef,
    FinalValidation,
    RepairAttempt,
    RepairCandidate,
    RepairDiagnostic,
    RepairResult,
    RepairTarget,
    RepairTransaction,
    RepairTransactionFile,
)
from app.models.test_generation import (
    PLATFORM_ORIGIN_AI,
    PLATFORM_ORIGIN_DETERMINISTIC,
    GenerationLedgerEntry,
    MergeMapEntry,
)

# Simple binary arithmetic body: return <a> <op> <b>
_BINOP_BODY_RE = re.compile(r"^return\s+([A-Za-z_]\w*)\s*([+\-*/%])\s*([A-Za-z_]\w*)\s*$")

# Deterministic operator family evidence derived ONLY from the function's own
# name / TestPlan suggested test name (no invented expectations).
_OP_WORDS: dict[str, set[str]] = {
    "+": {"add", "addition", "sum", "plus"},
    "-": {"subtract", "subtraction", "sub", "minus", "difference"},
    "*": {"multiply", "multiplication", "mul", "product", "times"},
    "/": {"divide", "division", "div", "quotient", "ratio"},
}

_OPERATORS = set(_OP_WORDS.keys())
_OP_TO_ALIAS: dict[str, str] = {
    "+": "addition", "-": "subtraction", "*": "multiplication", "/": "division",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Path safety
# ---------------------------------------------------------------------------

def _candidate_id(file_path: str, line_no: int, after: str) -> str:
    canonical = "\x1f".join([file_path, str(line_no), after])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _parse_line_no(source_location: str) -> int | None:
    """Parse a "L<line>" source_location into a 1-based line number (or None)."""
    if not source_location:
        return None
    stripped = source_location.strip().upper()
    if stripped.startswith("L"):
        stripped = stripped[1:]
    try:
        line = int(stripped)
    except ValueError:
        return None
    return line if line >= 1 else None


def _pool_order_key(candidate) -> tuple:
    """Deterministic pool order: confidence desc, file asc, numeric line asc.

    The parsed line number breaks same-file ties numerically so "L10" sorts
    after "L2" (plain string comparison would invert them). Candidates
    without a parseable line sort before numbered ones.
    """
    return (
        -candidate.confidence,
        candidate.file_path,
        _parse_line_no(candidate.source_location) or 0,
    )


def _resolve_source_file(source_root: Path, file_path: str) -> Path | None:
    """Resolve a project-relative source path only when it is a real, contained
    regular file inside `source_root`. Returns None on any escape/traversal."""
    if not file_path or not file_path.strip():
        return None
    if "\x00" in file_path:
        return None
    cleaned = file_path.replace("\\", "/").strip().lstrip("/")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or any(len(p) > 255 for p in parts):
        return None
    if len(cleaned) > 1 and cleaned[1] == ":":
        return None
    try:
        root_real = os.path.realpath(str(source_root))
        target = os.path.realpath(str(source_root / Path(*parts)))
    except (OSError, ValueError):
        return None
    if not Path(target).is_relative_to(Path(root_real)):
        return None
    candidate = Path(target)
    if not candidate.is_file():
        return None
    return candidate


def _copy_tree(src: Path, dst: Path) -> None:
    """Copy a directory tree (no symlinks) for building an isolated workspace."""
    shutil.copytree(src, dst, symlinks=False)


# ---------------------------------------------------------------------------
# Candidate generation (bounded, evidence-supported)
# ---------------------------------------------------------------------------

def _detect_operand_family(fn_name: str, suggested_name: str) -> str | None:
    """Return the operation family operator ('+','-','*','/') implied by the
    function's own name / suggested test name, or None when no word matches."""
    tokens = "".join(ch if ch.isalnum() else " " for ch in f"{fn_name} {suggested_name}").lower().split()
    for op in _OPERATORS:
        if _OP_WORDS[op] & set(tokens):
            return op
    return None


def _generate_candidate(
    fn_name: str,
    fn_args: list[str],
    implied_op: str,
    line_no: int,
    before_line: str,
    current_op: str,
    a: str,
    b: str,
    file_path: str,
    rationale_source: str,
    confidence: float,
) -> RepairCandidate | None:
    """Build a single operator-repair candidate, or None when the body already
    matches the evidence (function is already correct — no candidate)."""
    if current_op == implied_op:
        return None
    indent = before_line[: len(before_line) - len(before_line.lstrip())]
    after_line = f"{indent}return {a} {implied_op} {b}"
    return RepairCandidate(
        candidate_id=_candidate_id(file_path, line_no, after_line.strip()),
        file_path=file_path,
        source_location=f"L{line_no}",
        operation=f"replace_us_op_{current_op}_with_{implied_op}",
        before=before_line.strip(),
        after=after_line.strip(),
        rationale=(
            f"{rationale_source} implies a {_OP_TO_ALIAS[implied_op]} operation "
            f"('{fn_name}'), but the body compiles '{current_op}'; repair aligns "
            f"the operator with the named operation family."
        ),
        confidence=confidence,
        target_function=fn_name,
    )


def _generate_candidates_for_function(
    fn,
    suggested_test_name: str,
    source_file: Path,
    file_content: str,
) -> list[RepairCandidate]:
    """Generate candidate repairs for a single top-level binop function.

    Only the exact line whose (stripped) text matches a simple binary
    ``return A op B`` is considered. Evidence is the function's own name /
    suggested test name. Zero or one candidate is produced per function.
    """
    candidates: list[RepairCandidate] = []
    lines = file_content.split("\n")
    for line_no in range(fn.line_start, min(fn.line_end, len(lines)) + 1):
        text = lines[line_no - 1].strip()
        m = _BINOP_BODY_RE.match(text)
        if not m:
            continue
        a, op, b = m.group(1), m.group(2), m.group(3)
        if {a, b} != set(fn.args):
            continue
        implied = _detect_operand_family(fn.name, suggested_test_name)
        if implied is None:
            continue
        # Higher confidence when the evidence comes from the function's own name.
        own_name_evidence = _detect_operand_family(fn.name, "")
        if own_name_evidence is not None:
            confidence = 0.8
            rationale_source = "The function name"
        else:
            confidence = 0.6
            rationale_source = "The planned test name"
        candidate = _generate_candidate(
            fn_name=fn.name,
            fn_args=fn.args,
            implied_op=implied,
            line_no=line_no,
            before_line=lines[line_no - 1],
            current_op=op,
            a=a,
            b=b,
            file_path=fn.file_path,
            rationale_source=rationale_source,
            confidence=confidence,
        )
        if candidate is not None:
            candidates.append(candidate)
        break  # only the first (single) binop return statement in the span
    return candidates


# Operators arbitrated by failing-assertion evidence (plain arithmetic on
# extracted literals only — never eval/exec of test or source code).
_ASSERT_OPS = ("+", "-", "*", "/", "%")
_ASSERT_OP_AST = {
    "+": ast.Add, "-": ast.Sub, "*": ast.Mult, "/": ast.Div, "%": ast.Mod,
}
# Merge-rename applied when user tests are copied for execution
# (pipeline `_user_merge_dest`); mappings and findings may use either form.
_MERGED_PREFIX_RE = re.compile(r"^user_(?:\d+_)?(.*)$")


def _fold_number(node: ast.AST):
    """Fold an int/float literal with optional sign. None otherwise."""
    if (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)):
        return node.value
    if (isinstance(node, ast.UnaryOp)
            and isinstance(node.op, (ast.UAdd, ast.USub))):
        inner = _fold_number(node.operand)
        if inner is None:
            return None
        return inner if isinstance(node.op, ast.UAdd) else -inner
    return None


def _arith(op: str, a, b):
    """Direct arithmetic for one operator. None when undefined."""
    try:
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/" or op == "%":
            if b == 0:
                return None
            return a / b if op == "/" else a % b
    except (ArithmeticError, OverflowError):
        return None
    return None


def _parametrize_envs(func_node: ast.AST) -> list[dict]:
    """Row environments from pytest.mark.parametrize decorators.

    Supports `@pytest.mark.parametrize("a,b", [...])` and tuple-of-names
    forms with constant rows (scalars or tuples). Each all-numeric row
    yields one environment; anything else is skipped. The first entry is
    always the empty environment for directly literal asserts.
    """
    envs: list[dict] = [{}]
    for dec in getattr(func_node, "decorator_list", []) or []:
        if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                and dec.func.attr == "parametrize"):
            continue
        if len(dec.args) < 2:
            continue
        names_node, rows_node = dec.args[0], dec.args[1]
        names: list[str] = []
        if (isinstance(names_node, ast.Constant)
                and isinstance(names_node.value, str)):
            names = [n.strip() for n in names_node.value.split(",") if n.strip()]
        elif isinstance(names_node, (ast.Tuple, ast.List)):
            for elt in names_node.elts:
                if not (isinstance(elt, ast.Constant)
                        and isinstance(elt.value, str)):
                    names = []
                    break
                names.append(elt.value)
        if not names or not isinstance(rows_node, (ast.List, ast.Tuple)):
            continue
        for row in rows_node.elts:
            cells = (list(row.elts) if isinstance(row, (ast.List, ast.Tuple))
                     else [row])
            if len(cells) != len(names):
                continue
            values = [_fold_number(c) for c in cells]
            if any(v is None or isinstance(v, bool)
                   or not isinstance(v, (int, float)) for v in values):
                continue
            envs.append(dict(zip(names, values)))
    return envs


def _resolve_operand(node: ast.AST, env: dict):
    """A call argument or expectation to a number via row env or literal."""
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    return _fold_number(node)


def _assert_pairs(
    tree: ast.AST, source_name: str, test_names: set[str],
) -> list[tuple[tuple, object]]:
    """Extract (args, expected) pairs asserting `source_name` with numbers.

    Only test functions named in `test_names` are read. Supported shapes
    per test: `assert f(c...) == e`, `assert e == f(c...)`, and
    `r = f(c...)` ... `assert r == e` / `assert e == r` with `r` assigned
    exactly once in that test. Operands may be literals or names bound by
    a `@pytest.mark.parametrize` row on the same test; anything else is
    skipped (it cannot arbitrate operators).
    """
    pairs: list[tuple[tuple, object]] = []

    def grab(call: ast.Call | None, expect_node, env: dict) -> None:
        if call is None or call.keywords:
            return
        args = tuple(_resolve_operand(a, env) for a in call.args)
        expect = _resolve_operand(expect_node, env)
        if (any(v is None or isinstance(v, bool)
                or not isinstance(v, (int, float)) for v in args)):
            return
        if (expect is None or isinstance(expect, bool)
                or not isinstance(expect, (int, float))):
            return
        pairs.append((args, expect))

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name not in test_names:
            continue
        envs = _parametrize_envs(node)
        bound: dict[str, ast.Call] = {}
        stores: dict[str, int] = {}
        for stmt in ast.walk(node):
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                    and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Name)
                    and stmt.value.func.id == source_name):
                name = stmt.targets[0].id
                stores[name] = stores.get(name, 0) + 1
                bound[name] = stmt.value
        for stmt in ast.walk(node):
            if not isinstance(stmt, ast.Assert):
                continue
            test = stmt.test
            if not (isinstance(test, ast.Compare) and len(test.ops) == 1
                    and isinstance(test.ops[0], ast.Eq)
                    and len(test.comparators) == 1):
                continue
            left, right = test.left, test.comparators[0]
            for env in envs:
                if (isinstance(left, ast.Call)
                        and isinstance(left.func, ast.Name)
                        and left.func.id == source_name):
                    grab(left, right, env)
                elif (isinstance(right, ast.Call)
                        and isinstance(right.func, ast.Name)
                        and right.func.id == source_name):
                    grab(right, left, env)
                elif (isinstance(left, ast.Name) and left.id in bound
                        and stores.get(left.id, 0) == 1):
                    grab(bound[left.id], right, env)
                elif (isinstance(right, ast.Name) and right.id in bound
                        and stores.get(right.id, 0) == 1):
                    grab(bound[right.id], left, env)
    return pairs


def _referencing_test_names(tree: ast.AST, source_name: str) -> set[str]:
    """Names of test functions whose body calls `source_name`.

    Widens candidate-operator evidence from the failing linked tests to every
    test in the same file that exercises the function; passing tests constrain
    a candidate operator exactly like failing ones do (they are what makes a
    fit unique and refuse over-broad operators). Deterministic, no execution.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(node):
            if (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
                    and sub.func.id == source_name):
                names.add(node.name)
                break
    return names


def _assert_bool_pairs(
    tree: ast.AST, source_name: str, test_names: set[str],
) -> list[tuple[tuple, bool]]:
    """Extract (args, expected_bool) pairs asserting `source_name`.

    Supported shapes per test: `assert f(...) is True|False`, `is not`,
    `== True|False`, `!= True|False` (either operand order), and the same
    forms for `r = f(...)` bound exactly once in the test. Arguments must
    resolve to numbers (literals or parametrize rows); anything else is
    skipped — it cannot arbitrate operators.
    """
    pairs: list[tuple[tuple, bool]] = []

    def grab(call: ast.Call | None, const_node, env: dict, negate: bool) -> None:
        if (call is None or call.keywords
                or not (isinstance(const_node, ast.Constant)
                        and isinstance(const_node.value, bool))):
            return
        args = tuple(_resolve_operand(a, env) for a in call.args)
        if any(v is None or isinstance(v, bool)
               or not isinstance(v, (int, float)) for v in args):
            return
        expected = const_node.value
        pairs.append((args, (not expected) if negate else expected))

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name not in test_names:
            continue
        envs = _parametrize_envs(node)
        bound: dict[str, ast.Call] = {}
        stores: dict[str, int] = {}
        for stmt in ast.walk(node):
            if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                    and isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Name)
                    and stmt.value.func.id == source_name):
                name = stmt.targets[0].id
                stores[name] = stores.get(name, 0) + 1
                bound[name] = stmt.value
        for stmt in ast.walk(node):
            if not isinstance(stmt, ast.Assert):
                continue
            test = stmt.test
            if not (isinstance(test, ast.Compare) and len(test.ops) == 1
                    and len(test.comparators) == 1):
                continue
            op = test.ops[0]
            if isinstance(op, (ast.Is, ast.IsNot)):
                negate = isinstance(op, ast.IsNot)
            elif isinstance(op, (ast.Eq, ast.NotEq)):
                negate = isinstance(op, ast.NotEq)
            else:
                continue
            left, right = test.left, test.comparators[0]
            for env in envs:
                if (isinstance(left, ast.Call) and isinstance(left.func, ast.Name)
                        and left.func.id == source_name):
                    grab(left, right, env, negate)
                elif (isinstance(right, ast.Call) and isinstance(right.func, ast.Name)
                        and right.func.id == source_name):
                    grab(right, left, env, negate)
                elif (isinstance(left, ast.Name) and left.id in bound
                        and stores.get(left.id, 0) == 1):
                    grab(bound[left.id], right, env, negate)
                elif (isinstance(right, ast.Name) and right.id in bound
                        and stores.get(right.id, 0) == 1):
                    grab(bound[right.id], left, env, negate)
    return pairs


def _resolve_assertion_file(
    test_dirs: list, test_file: object,
) -> object:
    """Locate a finding's test file under the given roots (read-only).

    Tries the executed name first, then the merge-prefix-stripped form.
    Returns a Path inside one of the roots, else None. No symlinks followed.
    """
    name = test_file if isinstance(test_file, str) else ""
    if not name or "\x00" in name or ".." in name.replace("\\", "/").split("/"):
        return None
    candidates = [name]
    stripped = _MERGED_PREFIX_RE.match(name.rsplit("/", 1)[-1])
    if stripped and stripped.group(1):
        candidates.append(stripped.group(1))
    for root in test_dirs or []:
        try:
            base = Path(root).resolve()
        except OSError:
            continue
        for cand in candidates:
            try:
                path = (base / cand).resolve()
            except OSError:
                continue
            if path.is_file() and path != base and base in path.parents:
                return path
    return None


def _num_literal(token: str, values: dict):
    """Resolve an operand token to a number via call args or literal text."""
    if token in values:
        return values[token]
    try:
        return int(token)
    except (ValueError, TypeError):
        pass
    try:
        return float(token)
    except (ValueError, TypeError):
        return None


def _binop_shape(func_node: ast.AST):
    """Split a function body into (temp_assign, return_binop) or None.

    Accepted shapes only: an optional docstring, optional `if` guards that
    can only raise (no returns/assignments — they never alter value flow),
    an optional single `T = X op1 Y` assignment (X/Y are arg names or
    numeric literals), and exactly one `return A op B` statement (A/B are
    arg names or T). Anything else stays unsupported.
    """
    body = list(getattr(func_node, "body", []) or [])
    if (body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        body = body[1:]
    temp = None
    rets = []
    for stmt in body:
        if (isinstance(stmt, ast.If) and not stmt.orelse
                and stmt.body and all(isinstance(s, ast.Raise) for s in stmt.body)):
            continue
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and isinstance(stmt.value, ast.BinOp)
                and type(stmt.value.op) in _ASSERT_OP_AST.values()
                and all(isinstance(o, (ast.Name, ast.Constant))
                        for o in (stmt.value.left, stmt.value.right))):
            if temp is not None:
                return None
            temp = stmt
            continue
        if (isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.BinOp)
                and type(stmt.value.op) in _ASSERT_OP_AST.values()
                and isinstance(stmt.value.left, ast.Name)
                and isinstance(stmt.value.right, ast.Name)):
            rets.append(stmt)
            continue
        return None
    if len(rets) != 1:
        return None
    return temp, rets[0]


def _op_of(node: ast.BinOp) -> str | None:
    for symbol, cls in _ASSERT_OP_AST.items():
        if isinstance(node.op, cls):
            return symbol
    return None


def _candidates_from_test_assertions(
    fn, source_file, file_content: str, findings: list, test_dirs: list,
) -> list:
    """Build at most one candidate justified by failing test assertions.

    For each failed ASSERTION finding linked to this function, extract
    literal (args, expected) pairs from the test file and intersect the
    operators reproducing every expectation. A candidate is produced only
    when exactly one operator fits all pairs, differs from the current
    operator, and the current operator explains none of them. Bodies are
    limited to a single binop return, optionally through one traced
    `tmp = A op B` assignment over args/literals (evaluated directly —
    never exec). Anything else stays unsupported.
    """
    linked = [
        f for f in (findings or [])
        if getattr(f, "category", "") == "assertion"
        and any(getattr(loc, "qualified_name", "") in (fn.qualified_name, fn.name)
                for loc in (getattr(f, "linked_locations", None) or []))
    ]
    if not linked:
        return []
    pairs: list[tuple[tuple, object]] = []
    by_path: dict[str, set[str]] = {}
    for finding in linked:
        path = _resolve_assertion_file(test_dirs, getattr(finding, "test_file", ""))
        if path is None:
            continue
        fname = (getattr(finding, "test_function", "") or "").split("[", 1)[0]
        if fname:
            by_path.setdefault(str(path), set()).add(fname)
    for path_str, test_names in by_path.items():
        try:
            tree = ast.parse(Path(path_str).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, SyntaxError, ValueError):
            continue
        pairs.extend(_assert_pairs(tree, fn.name, test_names))
    if not pairs:
        return []
    try:
        tree = ast.parse(file_content or "")
    except (SyntaxError, ValueError):
        return []
    target_node = None
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == fn.name
                and getattr(node, "lineno", None) == fn.line_start):
            target_node = node
            break
    if target_node is None:
        return []
    # Bind by position: temp/return operand names resolve against the
    # function signature, so keyword/reordered calls cannot smuggle values.
    shaped = _binop_shape(target_node)
    if shaped is None:
        return []
    temp_stmt, ret_stmt = shaped
    ret_op = _op_of(ret_stmt.value)
    if ret_op is None:
        return []
    ret_a = ret_stmt.value.left.id
    ret_b = ret_stmt.value.right.id
    temp_name: str | None = None
    temp_op: str | None = None
    temp_xy: tuple = ()
    if temp_stmt is not None:
        temp_name = temp_stmt.targets[0].id
        temp_op = _op_of(temp_stmt.value)
        if temp_op is None:
            return []
        temp_xy = (temp_stmt.value.left, temp_stmt.value.right)
        if ret_a not in set(fn.args) | {temp_name}:
            return []
        if ret_b not in set(fn.args) | {temp_name}:
            return []
    elif {ret_a, ret_b} != set(fn.args):
        # Plain shape keeps the legacy exact-arguments rule.
        return []
    line_no = getattr(ret_stmt, "lineno", 0) or 0
    if line_no < 1:
        return []
    agreed: set[str] | None = None
    for args, expected in pairs:
        if len(args) != len(fn.args):
            return []
        values = dict(zip(fn.args, args))
        if temp_name is not None:
            left_node, right_node = temp_xy
            vx = (values.get(left_node.id) if isinstance(left_node, ast.Name)
                  else _fold_number(left_node))
            vy = (values.get(right_node.id) if isinstance(right_node, ast.Name)
                  else _fold_number(right_node))
            if (vx is None or vy is None
                    or not isinstance(vx, (int, float))
                    or not isinstance(vy, (int, float))
                    or isinstance(vx, bool) or isinstance(vy, bool)):
                return []
            values[temp_name] = _arith(temp_op, vx, vy)
            if values[temp_name] is None:
                return []
        try:
            va, vb = values[ret_a], values[ret_b]
        except KeyError:
            return []
        if (not isinstance(va, (int, float)) or isinstance(va, bool)
                or not isinstance(vb, (int, float)) or isinstance(vb, bool)):
            return []
        fitting = {op for op in _ASSERT_OPS
                   if _arith(op, va, vb) is not None
                   and _arith(op, va, vb) == expected}
        agreed = fitting if agreed is None else (agreed & fitting)
        if not agreed:
            return []
    if agreed is None or len(agreed) != 1:
        return []
    chosen = next(iter(agreed))
    if chosen == ret_op:
        return []
    lines = (file_content or "").split("\n")
    before_line = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
    candidate = _generate_candidate(
        fn_name=fn.name,
        fn_args=list(fn.args),
        implied_op=chosen,
        line_no=line_no,
        before_line=before_line,
        current_op=ret_op,
        a=ret_a,
        b=ret_b,
        file_path=fn.file_path,
        rationale_source="linked failing test assertions",
        confidence=0.75,
    )
    return [candidate] if candidate is not None else []


# Comparison operators arbitrated by boolean assertion evidence (direct
# comparisons on extracted numbers only — never eval/exec of test code).
_COMPARE_OPS = (">", ">=", "<", "<=", "==", "!=")
_COMPARE_OP_AST = {
    ">": ast.Gt, ">=": ast.GtE, "<": ast.Lt, "<=": ast.LtE,
    "==": ast.Eq, "!=": ast.NotEq,
}
# Wrappers whose call sites may be safely evaluated by the bounded
# candidate evaluator (pure, deterministic builtins only).
_ROUND_WRAPPERS = {"round"}


def _compare_op_of(node) -> str | None:
    for symbol, cls in _COMPARE_OP_AST.items():
        if isinstance(node, cls):
            return symbol
    return None


def _compare(op: str, a, b) -> bool | None:
    """Direct comparison for one operator. None when undefined."""
    try:
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
    except TypeError:
        return None
    return None


def _linked_assertion_findings(fn, findings: list) -> list:
    """Failed assertion findings whose linked locations name this function."""
    return [
        f for f in (findings or [])
        if getattr(f, "category", "") == CATEGORY_ASSERTION
        and any(getattr(loc, "qualified_name", "") in (fn.qualified_name, fn.name)
                for loc in (getattr(f, "linked_locations", None) or []))
    ]


def _evidence_pairs(
    fn, findings: list, test_dirs: list, *, boolean: bool,
) -> list[tuple[tuple, object]]:
    """Pairs from EVERY test in the linked files that references the function.

    Only files named by linked failing findings are read, but within them all
    referencing tests contribute (failing AND passing). No linked finding or
    no parseable file yields no pairs — candidates stay fail-closed.
    """
    linked = _linked_assertion_findings(fn, findings)
    if not linked:
        return []
    extract = _assert_bool_pairs if boolean else _assert_pairs
    pairs: list[tuple[tuple, object]] = []
    paths: set[str] = set()
    for finding in linked:
        path = _resolve_assertion_file(test_dirs, getattr(finding, "test_file", ""))
        if path is not None:
            paths.add(str(path))
    for path_str in sorted(paths):
        try:
            tree = ast.parse(Path(path_str).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, SyntaxError, ValueError):
            continue
        test_names = _referencing_test_names(tree, fn.name)
        if test_names:
            pairs.extend(extract(tree, fn.name, test_names))
    return pairs


def _swap_operator_in_line(line: str, left, right, old_op: str, new_op: str) -> str | None:
    """Splice a new operator between two AST operands on one physical line.

    The text between the operands must be exactly the compiled operator
    (whitespace aside) so only the operator token changes; the surrounding
    formatting is preserved byte-for-byte. Returns None when the shape cannot
    be spliced safely (fail closed).
    """
    for node in (left, right):
        if getattr(node, "lineno", None) != getattr(node, "end_lineno", None):
            return None
        if getattr(node, "lineno", None) is None:
            return None
    if right.lineno != left.end_lineno:
        return None
    start = left.end_col_offset
    end = right.col_offset
    if start is None or end is None or start > end or end > len(line):
        return None
    between = line[start:end]
    if between.strip() != old_op:
        return None
    return line[:start] + between.replace(old_op, new_op, 1) + line[end:]


def _line_operator_candidate(
    fn_name: str, file_path: str, line_no: int, before_line: str,
    new_line: str, operation: str, rationale: str, confidence: float,
) -> RepairCandidate | None:
    """Build a single-line operator candidate from a spliced source line."""
    after = new_line.strip()
    before = before_line.strip()
    if not after or after == before:
        return None
    return RepairCandidate(
        candidate_id=_candidate_id(file_path, line_no, after),
        file_path=file_path,
        source_location=f"L{line_no}",
        operation=operation,
        before=before,
        after=after,
        rationale=rationale,
        confidence=confidence,
        target_function=fn_name,
    )


def _function_node(tree: ast.AST, fn):
    """The top-level function definition matching the CodeMap entry."""
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == fn.name
                and getattr(node, "lineno", None) == fn.line_start):
            return node
    return None


def _body_after_docstring(func_node) -> list:
    body = list(getattr(func_node, "body", []) or [])
    if (body and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)):
        body = body[1:]
    return body


def _is_raise_guard(stmt) -> bool:
    return (isinstance(stmt, ast.If) and not stmt.orelse
            and bool(stmt.body)
            and all(isinstance(s, ast.Raise) for s in stmt.body))


def _compare_return_shape(func_node):
    """Docstring + raise-only guards + exactly one `return A cmp B` body.

    Returns (compare_node, ret_stmt) only when both operands are plain names
    and the comparison is a single non-chained operator. Anything else
    returns None.
    """
    rets = []
    for stmt in _body_after_docstring(func_node):
        if _is_raise_guard(stmt):
            continue
        if (isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Compare)
                and len(stmt.value.ops) == 1 and len(stmt.value.comparators) == 1
                and isinstance(stmt.value.left, ast.Name)
                and isinstance(stmt.value.comparators[0], ast.Name)):
            rets.append(stmt)
            continue
        return None
    if len(rets) != 1:
        return None
    return rets[0].value, rets[0]


def _candidates_comparator(
    fn, source_file, file_content: str, findings: list, test_dirs: list,
) -> list[RepairCandidate]:
    """Comparator-boundary candidate from boolean test expectations.

    Only `return A op B` comparators over the function's own arguments are
    considered. The replacement operator must reproduce EVERY observed
    boolean expectation (failing and passing tests in the linked files) and
    be unique; ambiguity or disagreement yields no candidate.
    """
    pairs = _evidence_pairs(fn, findings, test_dirs, boolean=True)
    if not pairs:
        return []
    try:
        tree = ast.parse(file_content or "")
    except (SyntaxError, ValueError):
        return []
    target_node = _function_node(tree, fn)
    if target_node is None:
        return []
    shaped = _compare_return_shape(target_node)
    if shaped is None:
        return []
    compare, ret_stmt = shaped
    left, right = compare.left, compare.comparators[0]
    if left.id not in fn.args or right.id not in fn.args:
        return []
    current = _compare_op_of(compare.ops[0])
    if current is None:
        return []
    line_no = getattr(ret_stmt, "lineno", 0) or 0
    if line_no < 1:
        return []
    agreed: set[str] | None = None
    for args, expected in pairs:
        if len(args) != len(fn.args):
            return []
        values = dict(zip(fn.args, args))
        va, vb = values[left.id], values[right.id]
        fitting = {op for op in _COMPARE_OPS
                   if _compare(op, va, vb) is not None
                   and _compare(op, va, vb) == expected}
        agreed = fitting if agreed is None else (agreed & fitting)
        if not agreed:
            return []
    if agreed is None or len(agreed) != 1:
        return []
    chosen = next(iter(agreed))
    if chosen == current:
        return []
    lines = (file_content or "").split("\n")
    before_line = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
    new_line = _swap_operator_in_line(before_line, left, right, current, chosen)
    if new_line is None:
        return []
    candidate = _line_operator_candidate(
        fn_name=fn.name,
        file_path=fn.file_path,
        line_no=line_no,
        before_line=before_line,
        new_line=new_line,
        operation=f"replace_cmp_{current}_with_{chosen}",
        rationale=(
            f"Linked test assertions across the available suite uniquely "
            f"imply '{chosen}' for '{fn.name}', but the body compiles "
            f"'{current}'; the comparison boundary is aligned with the "
            f"observed contract."
        ),
        confidence=0.75,
    )
    return [candidate] if candidate is not None else []


def _module_numeric_constants(tree: ast.AST) -> dict[str, object]:
    """Unambiguous module-level numeric constants: name -> value.

    A name qualifies only when bound exactly once at module scope by a simple
    `NAME = <numeric literal>` (or annotated form). Any additional, nested,
    conditional, or unanalyzable binding disqualifies it (fail closed).
    """
    bindings: dict[str, int] = {}
    values: dict[str, object] = {}

    def mark(name: str, value) -> None:
        bindings[name] = bindings.get(name, 0) + 1
        if value is None:
            values.pop(name, None)
        elif name not in values:
            values[name] = value
        else:
            values.pop(name, None)

    def bound_names(target) -> list[str]:
        if isinstance(target, ast.Name):
            return [target.id]
        if isinstance(target, (ast.Tuple, ast.List)):
            names: list[str] = []
            for elt in target.elts:
                names.extend(bound_names(elt))
            return names
        return []

    def scan(stmts: list, top: bool) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.Assign):
                folded = _fold_number(stmt.value)
                single = len(stmt.targets) == 1
                for target in stmt.targets:
                    names = bound_names(target)
                    for name in names:
                        mark(name, folded if (top and single and len(names) == 1)
                             else None)
            elif isinstance(stmt, ast.AnnAssign):
                if isinstance(stmt.target, ast.Name):
                    folded = (_fold_number(stmt.value)
                              if stmt.value is not None else None)
                    mark(stmt.target.id, folded if top else None)
            elif isinstance(stmt, ast.AugAssign):
                for name in bound_names(stmt.target):
                    mark(name, None)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                for name in bound_names(stmt.target):
                    mark(name, None)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        for name in bound_names(item.optional_vars):
                            mark(name, None)
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    for name in bound_names(target):
                        mark(name, None)
            if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While,
                                 ast.With, ast.AsyncWith, ast.Try)):
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(stmt, attr, None)
                    if isinstance(sub, list):
                        scan(sub, False)
                for handler in getattr(stmt, "handlers", []) or []:
                    scan(getattr(handler, "body", []) or [], False)
            elif isinstance(stmt, ast.Match):
                for case in getattr(stmt, "cases", []) or []:
                    scan(getattr(case, "body", []) or [], False)

    scan(list(getattr(tree, "body", []) or []), True)
    return {
        name: values[name] for name in bindings
        if bindings[name] == 1
        and isinstance(values.get(name), (int, float))
        and not isinstance(values.get(name), bool)
    }


def _guarded_constant_shape(func_node):
    """Docstring + raise-only guards + `if A cmp B: return R1` + `return R2`.

    The `if` must be a single non-chained comparison with exactly one return
    and no else branch; the final return must be the last statement. Anything
    else returns None.
    """
    cond: ast.If | None = None
    final: ast.Return | None = None
    for stmt in _body_after_docstring(func_node):
        if _is_raise_guard(stmt):
            continue
        if (isinstance(stmt, ast.If) and cond is None and not stmt.orelse
                and len(stmt.body) == 1 and isinstance(stmt.body[0], ast.Return)
                and isinstance(stmt.test, ast.Compare)
                and len(stmt.test.ops) == 1
                and len(stmt.test.comparators) == 1):
            cond = stmt
            continue
        if isinstance(stmt, ast.Return) and final is None:
            final = stmt
            continue
        return None
    if cond is None or final is None:
        return None
    return cond, final


def _candidates_guarded_constants(
    fn, source_file, file_content: str, findings: list, test_dirs: list,
) -> list[RepairCandidate]:
    """Threshold-boundary candidate for `if A cmp B: return R1 / return R2`.

    Operands and return values resolve only from the function's arguments or
    unambiguous top-level numeric literals/constants. The replacement
    comparison operator must reproduce EVERY observed numeric expectation
    (failing and passing tests in the linked files) and be unique.
    """
    pairs = _evidence_pairs(fn, findings, test_dirs, boolean=False)
    if not pairs:
        return []
    try:
        tree = ast.parse(file_content or "")
    except (SyntaxError, ValueError):
        return []
    target_node = _function_node(tree, fn)
    if target_node is None:
        return []
    shaped = _guarded_constant_shape(target_node)
    if shaped is None:
        return []
    cond_stmt, final_stmt = shaped
    cond = cond_stmt.test
    left, right = cond.left, cond.comparators[0]
    current = _compare_op_of(cond.ops[0])
    if current is None or not isinstance(left, ast.Name) or left.id not in fn.args:
        return []
    constants = _module_numeric_constants(tree)

    def operand_ref(node):
        value = _fold_number(node)
        if value is not None and not isinstance(value, bool):
            return ("num", value)
        if isinstance(node, ast.Name):
            if node.id in fn.args:
                return ("arg", node.id)
            if node.id in constants:
                return ("num", constants[node.id])
        return None

    references = (
        operand_ref(right),
        operand_ref(cond_stmt.body[0].value),
        operand_ref(final_stmt.value),
    )
    if any(ref is None for ref in references):
        return []
    right_ref, r1_ref, r2_ref = references

    def resolve(ref, values: dict):
        return values[ref[1]] if ref[0] == "arg" else ref[1]

    line_no = getattr(cond_stmt, "lineno", 0) or 0
    if line_no < 1:
        return []
    agreed: set[str] | None = None
    for args, expected in pairs:
        if len(args) != len(fn.args):
            return []
        values = dict(zip(fn.args, args))
        va = values[left.id]
        vb = resolve(right_ref, values)
        r1 = resolve(r1_ref, values)
        r2 = resolve(r2_ref, values)
        if any(v is None or isinstance(v, bool)
               or not isinstance(v, (int, float)) for v in (va, vb, r1, r2)):
            return []
        fitting = set()
        for op in _COMPARE_OPS:
            truth = _compare(op, va, vb)
            if truth is not None and (r1 if truth else r2) == expected:
                fitting.add(op)
        agreed = fitting if agreed is None else (agreed & fitting)
        if not agreed:
            return []
    if agreed is None or len(agreed) != 1:
        return []
    chosen = next(iter(agreed))
    if chosen == current:
        return []
    lines = (file_content or "").split("\n")
    before_line = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
    new_line = _swap_operator_in_line(before_line, left, right, current, chosen)
    if new_line is None:
        return []
    candidate = _line_operator_candidate(
        fn_name=fn.name,
        file_path=fn.file_path,
        line_no=line_no,
        before_line=before_line,
        new_line=new_line,
        operation=f"replace_cmp_{current}_with_{chosen}",
        rationale=(
            f"Linked test assertions across the available suite uniquely "
            f"imply '{chosen}' at the threshold comparison in '{fn.name}', "
            f"but the body compiles '{current}'; the boundary is aligned "
            f"with the observed contract."
        ),
        confidence=0.75,
    )
    return [candidate] if candidate is not None else []


def _rounded_shape(func_node):
    """Docstring + raise-only guards + one temp assign + one rounded return.

    The return must be `return <wrapper>(A op B, <int literal>)` with plain
    name operands; the optional single-assignment temp is either `T = X op Y`
    over args/literals or one positional helper call `T = h(...)` with
    name/literal arguments. Anything else returns None.
    """
    temp = None
    rets = []
    for stmt in _body_after_docstring(func_node):
        if _is_raise_guard(stmt):
            continue
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)):
            value = stmt.value
            simple_binop = (
                isinstance(value, ast.BinOp)
                and type(value.op) in _ASSERT_OP_AST.values()
                and all(isinstance(o, (ast.Name, ast.Constant, ast.UnaryOp))
                        for o in (value.left, value.right))
            )
            helper_call = (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and not value.keywords
                and all(isinstance(a, (ast.Name, ast.Constant, ast.UnaryOp))
                        for a in value.args)
            )
            if (not (simple_binop or helper_call)) or temp is not None:
                return None
            temp = stmt
            continue
        if (isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Name)
                and len(stmt.value.args) == 2
                and not stmt.value.keywords
                and isinstance(stmt.value.args[1], ast.Constant)
                and isinstance(stmt.value.args[1].value, int)
                and not isinstance(stmt.value.args[1].value, bool)):
            inner = stmt.value.args[0]
            if (isinstance(inner, ast.BinOp)
                    and type(inner.op) in _ASSERT_OP_AST.values()
                    and isinstance(inner.left, ast.Name)
                    and isinstance(inner.right, ast.Name)):
                rets.append(stmt)
                continue
        return None
    if len(rets) != 1:
        return None
    return temp, rets[0]


def _helper_call_value(tree: ast.AST, call_node: ast.Call, fn_args: list[str], values: dict):
    """Value of a single-level helper call with fully numeric arguments.

    The helper must be defined exactly once in the module, take the call's
    positional arguments, and its body must be raise-only guards followed by
    `return A op B` or `return round(A op B, <int>)` over its own parameters.
    Ambiguity, deeper calls, non-numeric arguments, or any unsupported
    grammar yield None (fail closed).
    """
    if call_node.keywords:
        return None
    defs = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == call_node.func.id
    ]
    if len(defs) != 1:
        return None
    helper = defs[0]
    params = [a.arg for a in list(helper.args.posonlyargs) + list(helper.args.args)]
    if (helper.args.vararg is not None or helper.args.kwarg is not None
            or helper.args.kwonlyargs or len(call_node.args) != len(params)):
        return None
    bound = []
    for node in call_node.args:
        if isinstance(node, ast.Name) and node.id in fn_args:
            value = values.get(node.id)
        else:
            value = _fold_number(node)
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        bound.append(value)
    body = [stmt for stmt in _body_after_docstring(helper)
            if not _is_raise_guard(stmt)]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return None
    ret = body[0].value
    ndigits = None
    if isinstance(ret, ast.Call):
        if (not isinstance(ret.func, ast.Name) or ret.func.id not in _ROUND_WRAPPERS
                or len(ret.args) != 2 or ret.keywords
                or not isinstance(ret.args[1], ast.Constant)
                or not isinstance(ret.args[1].value, int)
                or isinstance(ret.args[1].value, bool)):
            return None
        ndigits = ret.args[1].value
        ret = ret.args[0]
    if (not isinstance(ret, ast.BinOp) or type(ret.op) not in _ASSERT_OP_AST.values()
            or not isinstance(ret.left, ast.Name) or not isinstance(ret.right, ast.Name)):
        return None
    scope = dict(zip(params, bound))
    if ret.left.id not in scope or ret.right.id not in scope:
        return None
    op = _op_of(ret)
    if op is None:
        return None
    value = _arith(op, scope[ret.left.id], scope[ret.right.id])
    if value is None:
        return None
    if ndigits is not None:
        value = round(value, ndigits)
    return value


def _candidates_wrapped_arithmetic(
    fn, source_file, file_content: str, findings: list, test_dirs: list,
) -> list[RepairCandidate]:
    """Rounded-arithmetic candidate from numeric test expectations.

    Only `return round(A op B, n)` bodies (allowlisted wrapper) with argument
    or traced-temp operands are considered. A temp assigned from a helper
    call is evaluated at depth one, and only when the helper is uniquely
    resolved in the module and matches the restricted evaluable grammar. The
    replacement operator must reproduce EVERY observed numeric expectation
    (failing and passing tests in the linked files) and be unique.
    """
    pairs = _evidence_pairs(fn, findings, test_dirs, boolean=False)
    if not pairs:
        return []
    try:
        tree = ast.parse(file_content or "")
    except (SyntaxError, ValueError):
        return []
    target_node = _function_node(tree, fn)
    if target_node is None:
        return []
    shaped = _rounded_shape(target_node)
    if shaped is None:
        return []
    temp_stmt, ret_stmt = shaped
    call = ret_stmt.value
    if call.func.id not in _ROUND_WRAPPERS:
        return []
    ndigits = call.args[1].value
    inner = call.args[0]
    current = _op_of(inner)
    if current is None:
        return []
    ret_a, ret_b = inner.left.id, inner.right.id
    temp_name: str | None = None
    temp_xy: tuple | None = None
    temp_op: str | None = None
    temp_call: ast.Call | None = None
    if temp_stmt is not None:
        temp_name = temp_stmt.targets[0].id
        if isinstance(temp_stmt.value, ast.Call):
            temp_call = temp_stmt.value
        else:
            temp_op = _op_of(temp_stmt.value)
            if temp_op is None:
                return []
            temp_xy = (temp_stmt.value.left, temp_stmt.value.right)
    allowed = set(fn.args) | ({temp_name} if temp_name else set())
    if ret_a not in allowed or ret_b not in allowed:
        return []
    if temp_name is None and {ret_a, ret_b} != set(fn.args):
        return []
    line_no = getattr(ret_stmt, "lineno", 0) or 0
    if line_no < 1:
        return []
    agreed: set[str] | None = None
    for args, expected in pairs:
        if len(args) != len(fn.args):
            return []
        values = dict(zip(fn.args, args))
        if temp_call is not None:
            temp_value = _helper_call_value(tree, temp_call, fn.args, values)
            if temp_value is None:
                return []
            values[temp_name] = temp_value
        elif temp_xy is not None:
            lnode, rnode = temp_xy
            vx = (values.get(lnode.id) if isinstance(lnode, ast.Name)
                  else _fold_number(lnode))
            vy = (values.get(rnode.id) if isinstance(rnode, ast.Name)
                  else _fold_number(rnode))
            if (vx is None or vy is None
                    or not isinstance(vx, (int, float))
                    or not isinstance(vy, (int, float))
                    or isinstance(vx, bool) or isinstance(vy, bool)):
                return []
            temp_value = _arith(temp_op, vx, vy)
            if temp_value is None:
                return []
            values[temp_name] = temp_value
        va, vb = values.get(ret_a), values.get(ret_b)
        if (va is None or vb is None
                or not isinstance(va, (int, float))
                or not isinstance(vb, (int, float))
                or isinstance(va, bool) or isinstance(vb, bool)):
            return []
        fitting = set()
        for op in _ASSERT_OPS:
            value = _arith(op, va, vb)
            if value is None:
                continue
            try:
                if round(value, ndigits) == expected:
                    fitting.add(op)
            except (TypeError, ValueError, OverflowError):
                continue
        agreed = fitting if agreed is None else (agreed & fitting)
        if not agreed:
            return []
    if agreed is None or len(agreed) != 1:
        return []
    chosen = next(iter(agreed))
    if chosen == current:
        return []
    lines = (file_content or "").split("\n")
    before_line = lines[line_no - 1] if 0 < line_no <= len(lines) else ""
    new_line = _swap_operator_in_line(before_line, inner.left, inner.right,
                                      current, chosen)
    if new_line is None:
        return []
    candidate = _line_operator_candidate(
        fn_name=fn.name,
        file_path=fn.file_path,
        line_no=line_no,
        before_line=before_line,
        new_line=new_line,
        operation=f"replace_wrapped_op_{current}_with_{chosen}",
        rationale=(
            f"Linked test assertions across the available suite uniquely "
            f"imply '{chosen}' inside the rounded expression of '{fn.name}', "
            f"but the body compiles '{current}'; the operator is aligned "
            f"with the observed contract."
        ),
        confidence=0.70 if temp_call is not None else 0.75,
    )
    return [candidate] if candidate is not None else []


# ---------------------------------------------------------------------------
# Repair workspace + candidate application
# ---------------------------------------------------------------------------

def _apply_candidate_to_text(content: str, candidate: RepairCandidate) -> tuple[str, bool]:
    """Apply a candidate's single-line replacement to source text.

    Returns (new_content, applied_ok). Only the exact line at the candidate's
    source_location whose stripped content equals candidate.before is replaced
    (preserving indentation). No other change is made.
    """
    line_no = _parse_line_no(candidate.source_location)
    if line_no is None:
        return content, False
    lines = content.split("\n")
    if line_no > len(lines):
        return content, False
    original = lines[line_no - 1]
    if original.strip() != candidate.before.strip():
        return content, False
    indent = original[: len(original) - len(original.lstrip())]
    lines[line_no - 1] = f"{indent}{candidate.after}"
    return "\n".join(lines), True


def _apply_candidate_to_file(path: Path, candidate: RepairCandidate) -> bool:
    content = path.read_text(encoding="utf-8")
    updated, ok = _apply_candidate_to_text(content, candidate)
    if not ok:
        return False
    path.write_text(updated, encoding="utf-8")
    return True


class _RepairWorkspace:
    """Fresh isolated workspace for one candidate validation attempt.

    Layout:
        <tmp>/source/   copy of the project source with the candidate applied
        <tmp>/tests/    copy of the generated tests under validation

    Created per attempt and destroyed afterwards so candidates never
    contaminate one another.
    """

    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="repair_"))
        self.source = self.root / "source"
        self.tests = self.root / "tests"

    def setup(
        self,
        source_root: Path,
        generated_test_dir: Path,
        candidates: list[RepairCandidate],
    ) -> str:
        """Populate the workspace: copy source+tests and apply candidates.

        Returns an error string on failure ('' on success). Only candidates
        that resolve to a contained file inside the copied source are applied.
        """
        _copy_tree(source_root, self.source)
        for cand in candidates:
            target = _resolve_source_file(self.source, cand.file_path)
            if target is None:
                return f"candidate {cand.candidate_id} resolved outside copied source"
            if not _apply_candidate_to_file(target, cand):
                return f"candidate {cand.candidate_id} did not match expected 'before'"
        if not generated_test_dir.is_dir():
            return "generated tests directory not found"
        _copy_tree(generated_test_dir, self.tests)
        return ""

    def destroy(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


# ---------------------------------------------------------------------------
# Validation (via the single M6 Docker execution mechanism)
# ---------------------------------------------------------------------------

def _validated_exec(*, test_dir: Path, project_id: str, source_root: Path,
                    container_tag: str | None = None) -> TestExecutionResult:
    from app.execution.runner import execute_tests

    return execute_tests(test_dir, project_id, source_root=source_root,
                         container_tag=container_tag)


def _parse_test_statuses(exec_result: TestExecutionResult | None) -> dict[str, str]:
    """Parse per-test-function statuses from pytest -v stdout lines.

    Line contract is the M6 runner's own:
        "<file>::<test_function> PASSED|FAILED|ERROR|SKIPPED"
    The worst status wins per test name (an ambiguous name fails closed).
    Keyed by the bare test function name, matching the retest comparisons.
    """
    from app.execution.runner import _PROGRESS_RE

    statuses: dict[str, str] = {}
    if exec_result is None or not exec_result.stdout:
        return statuses
    priority = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}
    for line in exec_result.stdout.splitlines():
        line = _PROGRESS_RE.sub("", line.rstrip()).rstrip()
        if "::" not in line:
            continue
        status = None
        for word in ("PASSED", "FAILED", "ERROR", "SKIPPED"):
            if line.endswith(word):
                status = word.lower()
                break
        if status is None:
            continue
        test_name = line.rsplit("::", 1)[1][: -len(status)].strip()
        if not test_name:
            continue
        prev = statuses.get(test_name)
        if prev is None or priority[status] > priority.get(prev, 0):
            statuses[test_name] = status
    return statuses


_FILE_SCOPED_STATUS_PRIORITY = {
    "passed": 0, "skipped": 1, "failed": 2, "error": 3,
}


def _normalize_tests_rel_path(raw: object) -> str | None:
    """Normalize a runner file path to a posix tests-relative path.

    Returns None for missing, absolute, drive-prefixed, or traversing paths so
    a caller can never attribute a status row to a guessed file identity.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or "\x00" in text:
        return None
    text = text.replace("\\", "/")
    if text.startswith("/") or (len(text) > 1 and text[1] == ":"):
        return None
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _split_file_nodeid(raw: object) -> tuple[str, str] | None:
    """Split a file field that may carry a pytest class-nodeid suffix."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or "\x00" in text:
        return None
    file_part, sep, class_part = text.replace("\\", "/").partition("::")
    tests_rel_path = _normalize_tests_rel_path(file_part)
    if tests_rel_path is None:
        return None
    return tests_rel_path, class_part.strip() if sep else ""


def _normalize_file_scoped_function(
    raw: object, tests_rel_path: str, class_prefix: str,
) -> str | None:
    """Normalize a test function while preserving class and parameter suffixes."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or "\x00" in text:
        return None
    head, sep, tail = text.partition("::")
    if sep and head.endswith(".py"):
        head_path = _normalize_tests_rel_path(head)
        if head_path is None or head_path != tests_rel_path:
            return None
        text = tail.strip()
        if not text:
            return None
    if class_prefix:
        if text == class_prefix or text.startswith(class_prefix + "::"):
            return text
        return f"{class_prefix}::{text}"
    return text


def _parse_file_scoped_statuses(
    exec_result: TestExecutionResult | None,
) -> dict[tuple[str, str], str]:
    """Parse per-test statuses keyed by (tests_rel_path, test_function).

    Derived only from the runner's structured ``file_results`` rows; stdout is
    never re-parsed and filenames are never interpreted as provenance. Class
    nodeids normalize to ``(file, "Class::func")`` and parametrized suffixes
    are preserved verbatim. Rows lacking a safe file identity, function, or
    recognized status are omitted rather than guessed; duplicate keys keep the
    worst status. Missing keys are absent evidence, never a pass.
    """
    statuses: dict[tuple[str, str], str] = {}
    if exec_result is None:
        return statuses
    file_results = getattr(exec_result, "file_results", None)
    if not isinstance(file_results, (list, tuple)):
        return statuses
    for file_result in file_results:
        split = _split_file_nodeid(getattr(file_result, "file_path", None))
        if split is None:
            continue
        tests_rel_path, class_prefix = split
        rows = getattr(file_result, "test_functions", None)
        if not isinstance(rows, (list, tuple)):
            continue
        for row in rows:
            test_function = _normalize_file_scoped_function(
                getattr(row, "test_function", None), tests_rel_path, class_prefix,
            )
            raw_status = getattr(row, "status", None)
            status = (
                raw_status.strip().lower()
                if isinstance(raw_status, str) else None
            )
            if (
                test_function is None
                or status not in _FILE_SCOPED_STATUS_PRIORITY
            ):
                continue
            key = (tests_rel_path, test_function)
            prev = statuses.get(key)
            if (
                prev is None
                or _FILE_SCOPED_STATUS_PRIORITY[status]
                > _FILE_SCOPED_STATUS_PRIORITY[prev]
            ):
                statuses[key] = status
    return statuses


# ---------------------------------------------------------------------------
# Provenance-aware file-scoped decisions (P5, Design 02 §1-§3)
#
# These helpers compute the file-scoped evidence and the §3.2 decision table
# from explicit provenance records. They are additive: Strategy A remains the
# only active policy, and nothing here is consulted by the shipped decision
# path (`_has_target_transition` / `_find_regressions` above stay unchanged).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileScopedProvenance:
    """Resolved explicit provenance for the executed test files.

    ``by_path`` maps each executed ``tests_rel_path`` to its origin label.
    Files with no record, conflicting records, or an unusable path resolve to
    ``unknown_legacy``: missing or ambiguous evidence never becomes trust.
    """

    by_path: dict[str, str]
    content_sha256: dict[str, str]
    conflicts: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()

    @property
    def records_complete(self) -> bool:
        return not self.conflicts and not self.missing


def _provenance_trust(origin: str) -> str:
    """Trust class for an origin label: trusted | generated | unknown."""
    if origin in (
        INGEST_ORIGIN_USER_UPLOAD, INGEST_ORIGIN_USER_PATH,
        PROVENANCE_ORIGIN_USER,
    ):
        return "trusted"
    if origin in (PLATFORM_ORIGIN_DETERMINISTIC, PLATFORM_ORIGIN_AI):
        return "generated"
    return "unknown"


def _resolve_file_scoped_provenance(
    merge_map: dict[str, MergeMapEntry] | None,
    generation_ledger: dict[str, GenerationLedgerEntry] | None,
    executed_paths,
) -> FileScopedProvenance:
    """Resolve executed test files against the P2 merge map and P3 ledger.

    Exactly one record per executed path assigns provenance (merged user tests
    are user-authored; ledger entries carry their creation-path platform
    origin). Records in both maps, unusable executed paths, or no record at all
    resolve ``unknown_legacy`` and mark the evidence incomplete. Provenance is
    never inferred from filenames or bare test-function names.
    """
    user_records: dict[str, str] = {}
    for name, entry in (merge_map or {}).items():
        normalized = _normalize_tests_rel_path(name)
        if normalized is not None:
            user_records.setdefault(normalized, entry.content_sha256)
    platform_records: dict[str, tuple[str, str]] = {}
    for name, entry in (generation_ledger or {}).items():
        normalized = _normalize_tests_rel_path(name)
        if normalized is not None:
            platform_records.setdefault(
                normalized, (entry.origin, entry.content_sha256),
            )

    by_path: dict[str, str] = {}
    hashes: dict[str, str] = {}
    conflicts: list[str] = []
    missing: list[str] = []
    for raw_path in sorted({str(path) for path in executed_paths}):
        normalized = _normalize_tests_rel_path(raw_path)
        if normalized is None:
            by_path[raw_path] = "unknown_legacy"
            conflicts.append(raw_path)
            continue
        in_user = normalized in user_records
        in_platform = normalized in platform_records
        if in_user and in_platform:
            by_path[normalized] = "unknown_legacy"
            conflicts.append(normalized)
            continue
        if in_user:
            by_path[normalized] = PROVENANCE_ORIGIN_USER
            hashes[normalized] = user_records[normalized]
            continue
        if in_platform:
            origin, digest = platform_records[normalized]
            by_path[normalized] = origin
            hashes[normalized] = digest
            continue
        by_path[normalized] = "unknown_legacy"
        missing.append(normalized)
    return FileScopedProvenance(
        by_path=by_path,
        content_sha256=hashes,
        conflicts=tuple(sorted(conflicts)),
        missing=tuple(sorted(missing)),
    )


def load_file_scoped_provenance(
    workspace: Path, project_id: str, executed_paths,
) -> FileScopedProvenance:
    """Load persisted P2/P3 records and resolve executed-file provenance.

    Missing artifacts are legacy (every file ``unknown_legacy``). Corrupt,
    unsupported, or conflicting artifacts resolve every executed file to
    ``unknown_legacy`` and mark the evidence incomplete: the decision layer
    must never trust unreadable or ambiguous provenance.
    """
    from app.services import project_ingestion as ingestion

    merge_map = None
    ledger = None
    corrupt = False
    try:
        merge_map = ingestion.read_merge_map(workspace, project_id)
    except (ingestion.IngestionError, OSError):
        corrupt = True
    try:
        ledger = ingestion.read_generation_ledger(workspace, project_id)
    except (ingestion.IngestionError, OSError):
        corrupt = True
    provenance = _resolve_file_scoped_provenance(
        merge_map, ledger, executed_paths,
    )
    if not corrupt:
        return provenance
    return FileScopedProvenance(
        by_path={path: "unknown_legacy" for path in provenance.by_path},
        content_sha256={},
        conflicts=tuple(sorted(set(provenance.conflicts) | set(provenance.by_path))),
        missing=provenance.missing,
    )


def _compute_provenance_digest(provenance: FileScopedProvenance) -> str:
    """SHA256 over the canonical provenance summary, or "" when incomplete."""
    if not provenance.records_complete:
        return ""
    payload = {
        "schema": "repair-provenance-1",
        "policy_version": TRUSTED_POLICY_VERSION,
        "files": sorted(
            [path, provenance.by_path[path], provenance.content_sha256.get(path, "")]
            for path in provenance.by_path
        ),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _file_scoped_status_entries(
    statuses: dict[tuple[str, str], str],
) -> list[FileScopedStatus]:
    """Serialize a file-scoped status map into sorted additive entries."""
    return [
        FileScopedStatus(tests_rel_path=path, test_function=func, status=status)
        for (path, func), status in sorted(statuses.items())
    ]


def _file_scoped_test_refs(keys) -> list[FileScopedTestRef]:
    """Serialize file-scoped identity keys into sorted additive refs."""
    return [
        FileScopedTestRef(tests_rel_path=path, test_function=func)
        for path, func in sorted(keys)
    ]


def _file_scoped_function_matches(key_function: str, bare_name: str) -> bool:
    """Match a file-scoped function key against a bare linked test name.

    Class-scoped nodeids (``Class::func``) and parametrized suffixes
    (``func[param]``) belong to the same bare test function; the caller still
    distinguishes the file-scoped identities by their full key.
    """
    base = key_function.split("[", 1)[0]
    return base == bare_name or base.endswith("::" + bare_name)


def _link_file_scoped_targets(
    evidence_keys, linked_test_functions,
) -> tuple[frozenset[tuple[str, str]], bool]:
    """Resolve bare target-linked test names to file-scoped identities.

    A bare name matching the same function in more than one file, or matching
    nothing at all, is ambiguous/unresolved (fail closed): the caller treats
    it as insufficient provenance. Class/parametrized variants within one file
    all link to the target. Returns (keys, resolution_ok).
    """
    evidence = list(evidence_keys)
    keys: set[tuple[str, str]] = set()
    ok = True
    for name in sorted({str(n) for n in linked_test_functions}):
        if not name:
            continue
        paths = {
            path for path, func in evidence
            if _file_scoped_function_matches(func, name)
        }
        if not paths:
            ok = False
            continue
        if len(paths) > 1:
            ok = False
            continue
        keys.update(
            (path, func) for path, func in evidence
            if path in paths and _file_scoped_function_matches(func, name)
        )
    return frozenset(keys), ok


def _file_scoped_regression_keys(
    baseline: dict[tuple[str, str], str],
    candidate: dict[tuple[str, str], str],
) -> set[tuple[str, str]]:
    """File-scoped regression rule (same semantics as the bare-name rule).

    Candidate status not passed AND (baseline passed OR unknown at baseline).
    A test that was already failing at baseline and is still failing is not a
    regression.
    """
    regressions: set[tuple[str, str]] = set()
    for key, cand_status in candidate.items():
        if cand_status == STATUS_PASSED:
            continue
        if baseline.get(key) == STATUS_PASSED or key not in baseline:
            regressions.add(key)
    return regressions


@dataclass(frozen=True)
class FileScopedEvidence:
    """File-scoped decision evidence split by explicit provenance class."""

    target_keys: tuple[tuple[str, str], ...]
    any_target_transition: bool
    any_regression: bool
    trusted_transitions: tuple[tuple[str, str], ...]
    trusted_regressions: tuple[tuple[str, str], ...]
    generated_regressions: tuple[tuple[str, str], ...]
    trusted_evidence_present: bool


def _file_scoped_evidence(
    baseline: dict[tuple[str, str], str],
    candidate: dict[tuple[str, str], str],
    target_keys,
    provenance_by_path: dict[str, str],
) -> FileScopedEvidence:
    """Compute the §3.1 inputs from file-scoped maps and provenance."""
    targets = frozenset(target_keys)
    transitions = {
        key for key in targets
        if (
            baseline.get(key)
            and baseline.get(key) != STATUS_PASSED
            and candidate.get(key) == STATUS_PASSED
        )
    }
    regressions = _file_scoped_regression_keys(baseline, candidate)
    observed = set(baseline) | set(candidate)

    def trust(key: tuple[str, str]) -> str:
        return _provenance_trust(
            provenance_by_path.get(key[0], "unknown_legacy")
        )

    trusted = {key for key in observed if trust(key) == "trusted"}
    generated = {key for key in observed if trust(key) == "generated"}
    return FileScopedEvidence(
        target_keys=tuple(sorted(targets)),
        any_target_transition=bool(transitions),
        any_regression=bool(regressions),
        trusted_transitions=tuple(sorted(transitions & trusted)),
        trusted_regressions=tuple(sorted(regressions & trusted)),
        generated_regressions=tuple(sorted(regressions & generated)),
        trusted_evidence_present=bool(targets & trusted),
    )


def _diagnostics_from_evidence(
    evidence: FileScopedEvidence,
    baseline: dict[tuple[str, str], str],
    candidate: dict[tuple[str, str], str],
) -> list[RepairDiagnostic]:
    """Platform-generated conflicts, sorted by (tests_rel_path, function)."""
    return [
        RepairDiagnostic(
            tests_rel_path=path,
            test_function=func,
            baseline_status=baseline.get((path, func), ""),
            candidate_status=candidate.get((path, func), ""),
        )
        for path, func in evidence.generated_regressions
    ]


@dataclass(frozen=True)
class TrustedDecision:
    """Outcome of the §3.2 table (never the active policy in P5)."""

    decision: str
    reason: str = ""
    flags: tuple[str, ...] = ()
    a_decision: str = ""


def decide_trusted_repair(
    *,
    run_usable: bool,
    provenance_complete: bool,
    trusted_evidence_present: bool,
    trusted_transition: bool,
    trusted_regression: bool,
    generated_regression: bool,
    a_decision: str,
) -> TrustedDecision:
    """Design 02 §3.2 truth table.

    Expected-fix metadata appears in no predicate; the function signature
    accepts no expected-fix/label input by construction.
    """
    if not run_usable:
        return TrustedDecision(TRUSTED_DECISION_INCONCLUSIVE)
    if not provenance_complete or not trusted_evidence_present:
        flags: list[str] = []
        if not provenance_complete:
            flags.append(TRUSTED_FLAG_PROVENANCE_INSUFFICIENT)
        if not trusted_evidence_present:
            flags.append(TRUSTED_FLAG_TRUSTED_EVIDENCE_ABSENT)
        return TrustedDecision(
            TRUSTED_DECISION_A_FALLBACK,
            flags=tuple(flags),
            a_decision=a_decision,
        )
    if trusted_regression:
        return TrustedDecision(
            TRUSTED_DECISION_REJECT,
            reason=TRUSTED_REASON_TRUSTED_REGRESSION,
        )
    if not trusted_transition:
        return TrustedDecision(
            TRUSTED_DECISION_REJECT,
            reason=TRUSTED_REASON_NO_TRUSTED_TRANSITION,
        )
    if generated_regression:
        return TrustedDecision(TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS)
    return TrustedDecision(TRUSTED_DECISION_ACCEPT)


def evaluate_trusted_candidate(
    *,
    run_usable: bool,
    baseline: dict[tuple[str, str], str],
    candidate: dict[tuple[str, str], str],
    provenance: FileScopedProvenance,
    linked_test_functions,
    execution_binding_verified: bool = False,
) -> tuple[TrustedDecision, FileScopedEvidence]:
    """Compute the §3.2 decision and its file-scoped evidence.

    ``execution_binding_verified`` stays False until execution-time content
    binding exists (P6). Without it provenance records are not verified and
    the decision falls back to Strategy A; this function never changes the
    active policy and its output is additive metadata only.
    """
    evidence_keys = set(baseline) | set(candidate)
    target_keys, resolution_ok = _link_file_scoped_targets(
        evidence_keys, linked_test_functions,
    )
    evidence = _file_scoped_evidence(
        baseline, candidate, target_keys, provenance.by_path,
    )
    a_decision = (
        TRUSTED_DECISION_ACCEPT
        if evidence.any_target_transition and not evidence.any_regression
        else TRUSTED_DECISION_REJECT
    )
    decision = decide_trusted_repair(
        run_usable=run_usable,
        provenance_complete=(
            provenance.records_complete
            and execution_binding_verified
            and resolution_ok
        ),
        trusted_evidence_present=evidence.trusted_evidence_present,
        trusted_transition=bool(evidence.trusted_transitions),
        trusted_regression=bool(evidence.trusted_regressions),
        generated_regression=bool(evidence.generated_regressions),
        a_decision=a_decision,
    )
    if not resolution_ok:
        decision = TrustedDecision(
            decision.decision,
            reason=decision.reason,
            flags=decision.flags + (TRUSTED_FLAG_TARGET_RESOLUTION_AMBIGUOUS,),
            a_decision=decision.a_decision,
        )
    return decision, evidence


def _acknowledgement_attempt_created_at(result: RepairResult) -> str:
    """Latest validation attempt that produced the selected candidate set.

    The digest binds an acknowledgement to the exact validation attempt: a
    re-validation rewrites ``attempt_created_at`` and therefore the digest.
    """
    candidates = list(result.selected_batch)
    if not candidates and result.selected_candidate is not None:
        candidates = [result.selected_candidate]
    candidate_ids = {c.candidate_id for c in candidates}
    relevant = [a for a in result.attempts if a.candidate_id in candidate_ids]
    if not relevant:
        relevant = list(result.attempts)
    if not relevant:
        return ""
    latest = max(relevant, key=lambda a: (a.created_at, a.attempt_number))
    return latest.created_at.isoformat()


def compute_validation_digest(result: RepairResult) -> str:
    """Canonical evidence digest binding an acknowledgement (Design 02 §2.2).

    Covers every decision-relevant artifact: the exact candidate patch set,
    the diagnostic evidence, the content-bound executed test files, the
    recorded policy version, the project, and the validation attempt identity.
    Changing any input changes the digest; the digest is recomputed from the
    persisted artifact and never trusted from the client.
    """
    candidates = list(result.selected_batch)
    if not candidates and result.selected_candidate is not None:
        candidates = [result.selected_candidate]
    payload = {
        "schema": ACK_DIGEST_SCHEMA,
        "project_id": result.project_id,
        "policy_version": result.policy_version,
        "attempt_created_at": _acknowledgement_attempt_created_at(result),
        "candidate_patches": sorted(
            [c.file_path, c.source_location, c.before, c.after]
            for c in candidates
        ),
        "diagnostics": sorted(
            [d.tests_rel_path, d.test_function, d.baseline_status, d.candidate_status]
            for d in result.diagnostics
        ),
        "evidence_files": sorted(
            [f.tests_rel_path, f.content_sha256] for f in result.evidence_files
        ),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _apply_trusted_decision_metadata(
    result: RepairResult,
    *,
    decision: TrustedDecision,
    evidence: FileScopedEvidence,
    baseline: dict[tuple[str, str], str],
    candidate: dict[tuple[str, str], str],
    provenance: FileScopedProvenance,
    execution_binding: "ExecutionBinding | None" = None,
) -> RepairResult:
    """Attach P5/P6/P7 metadata additively to a repair result.

    Only the new fields are written; ``status``, attempts, acceptance and
    approval state are never touched. When the decision is
    ``accept_with_diagnostics`` (row 30), the P7 acknowledgement binding is
    issued here, at validation time: the persisted ``required_digest`` is the
    canonical digest of the result that carries it (Design 02 §2.2/§2.3/§3.4).
    P6 records the execution identity and the content-bound evidence files
    the decision was derived from.
    """
    diagnostics = _diagnostics_from_evidence(evidence, baseline, candidate)
    if execution_binding is not None:
        run_id = execution_binding.run_id
        evidence_files = [
            ExecutedTestFile(tests_rel_path=path, content_sha256=digest)
            for path, digest in sorted(execution_binding.verified.items())
        ]
    else:
        run_id = ""
        evidence_files = []
    updated = result.model_copy(update={
        "policy_version": TRUSTED_POLICY_VERSION,
        "trusted_decision": decision.decision,
        "trusted_decision_reason": decision.reason,
        "trusted_decision_flags": list(decision.flags),
        "file_scoped_baseline": _file_scoped_status_entries(baseline),
        "file_scoped_targets": _file_scoped_test_refs(evidence.target_keys),
        "provenance_summary": dict(sorted(provenance.by_path.items())),
        "provenance_digest": _compute_provenance_digest(provenance),
        "diagnostics": diagnostics,
        "ack_state": (
            ACK_REQUIRED
            if decision.decision == TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS
            else ACK_NOT_REQUIRED
        ),
        "required_digest": "",
        "acknowledged_digest": "",
        "acknowledged_at": None,
        "execution_run_id": run_id,
        "evidence_files": evidence_files,
    })
    if updated.ack_state == ACK_REQUIRED:
        updated = updated.model_copy(
            update={"required_digest": compute_validation_digest(updated)}
        )
    return updated


# ---------------------------------------------------------------------------
# Execution-time content binding (P6, Design 02 §1.2.4 / §1.4 item 6)
#
# The runner hashes the executed tests directory host-side before and after
# each run and emits only files whose bytes were unchanged (the execution
# identity is `(run_id, tests_rel_path, content_sha256)`). These helpers
# compare those bound hashes against the persisted P1-P3 provenance records
# and refuse to trust anything that is stale, missing, unbound, or ambiguous:
# affected files downgrade to `unknown_legacy`, which forces the P5 decision
# layer back to Strategy A. Nothing here is consulted by the shipped decision
# path; Strategy A remains the only active repair policy.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExecutionBinding:
    """Verified execution-content binding for one execution result (P6)."""

    run_id: str
    verified: dict[str, str]
    stale: tuple[str, ...] = ()
    unbound: tuple[str, ...] = ()
    unrecorded: tuple[str, ...] = ()
    ambiguous: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        """True only when every decision-relevant file is hash-bound to a record."""
        return bool(self.run_id) and not (
            self.stale or self.unbound or self.unrecorded or self.ambiguous
        )


def _executed_file_hashes(exec_result) -> tuple[dict[str, str], set[str]]:
    """Extract host-side rows from an execution result (legacy safe)."""
    executed: dict[str, str] = {}
    ambiguous: set[str] = set()
    rows = getattr(exec_result, "executed_files", None)
    if not isinstance(rows, (list, tuple)):
        return executed, ambiguous
    for row in rows:
        path = _normalize_tests_rel_path(getattr(row, "tests_rel_path", None))
        digest = getattr(row, "content_sha256", "")
        if path is None or not isinstance(digest, str):
            continue
        digest = digest.lower()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        previous = executed.get(path)
        if previous is None:
            if path not in ambiguous:
                executed[path] = digest
        elif previous != digest:
            # Duplicate rows with different hashes are ambiguous evidence.
            ambiguous.add(path)
            executed.pop(path, None)
    return executed, ambiguous


def verify_execution_binding(
    exec_result, provenance: FileScopedProvenance, executed_paths,
) -> ExecutionBinding:
    """Verify executed-file content hashes against persisted provenance.

    A path is ``verified`` only when the run bound its host-side bytes
    (pre-run == post-run hash) AND the persisted record is present AND the
    recorded ``content_sha256`` equals the executed hash. Anything else is
    stale, unbound, unrecorded, or ambiguous, and can never be trusted input
    to the P5 decision layer.
    """
    executed, ambiguous_rows = _executed_file_hashes(exec_result)
    run_id = getattr(exec_result, "run_id", "")
    run_id = run_id if isinstance(run_id, str) else ""

    verified: dict[str, str] = {}
    stale: set[str] = set()
    unbound: set[str] = set()
    unrecorded: set[str] = set()
    seen: set[str] = set()
    for raw_path in executed_paths:
        path = _normalize_tests_rel_path(raw_path)
        if path is None:
            unbound.add(str(raw_path))
            continue
        if path in seen:
            continue
        seen.add(path)
        if path in ambiguous_rows:
            unbound.add(path)
            continue
        digest = executed.get(path)
        if digest is None:
            unbound.add(path)
            continue
        origin = provenance.by_path.get(path)
        record_hash = provenance.content_sha256.get(path)
        if not origin or origin == "unknown_legacy" or not record_hash:
            unrecorded.add(path)
            continue
        if record_hash.lower() != digest:
            stale.add(path)
            continue
        verified[path] = digest
    return ExecutionBinding(
        run_id=run_id,
        verified=verified,
        stale=tuple(sorted(stale)),
        unbound=tuple(sorted(unbound)),
        unrecorded=tuple(sorted(unrecorded)),
        ambiguous=tuple(sorted(ambiguous_rows)),
    )


def bind_file_scoped_provenance(
    provenance: FileScopedProvenance, exec_result, executed_paths,
) -> tuple[FileScopedProvenance, ExecutionBinding]:
    """Downgrade provenance to ``unknown_legacy`` unless content is bound.

    Only files whose executed bytes match their persisted record keep their
    recorded trust class. Every other executed file becomes ``unknown_legacy``
    and is recorded as a conflict, so ``records_complete`` is false and the
    P5 decision layer cannot treat the evidence as trusted.
    """
    binding = verify_execution_binding(exec_result, provenance, executed_paths)
    by_path = dict(provenance.by_path)
    hashes = dict(provenance.content_sha256)
    conflicts = set(provenance.conflicts)
    missing = set(provenance.missing)
    for raw_path in executed_paths:
        path = _normalize_tests_rel_path(raw_path)
        if path is None:
            continue
        if path in binding.verified:
            hashes[path] = binding.verified[path]
            continue
        by_path[path] = "unknown_legacy"
        hashes.pop(path, None)
        conflicts.add(path)
        missing.discard(path)
    return FileScopedProvenance(
        by_path=by_path,
        content_sha256=hashes,
        conflicts=tuple(sorted(conflicts)),
        missing=tuple(sorted(missing)),
    ), binding


def load_bound_file_scoped_provenance(
    workspace: Path, project_id: str, exec_result,
) -> tuple[FileScopedProvenance, ExecutionBinding]:
    """Resolve P1-P3 records for P4 file-scoped identities and bind hashes.

    Executed paths come from the P4 parser (never stdout or filenames), the
    records come from the persisted P1-P3 artifacts, and the result is
    downgraded wherever the run's host-side hashes do not verify.
    """
    statuses = _parse_file_scoped_statuses(exec_result)
    executed_paths = sorted({path for path, _ in statuses})
    provenance = load_file_scoped_provenance(
        workspace, project_id, executed_paths,
    )
    return bind_file_scoped_provenance(provenance, exec_result, executed_paths)


def evaluate_bound_trusted_candidate(
    *,
    run_usable: bool,
    exec_result,
    baseline: dict[tuple[str, str], str],
    candidate: dict[tuple[str, str], str],
    provenance: FileScopedProvenance,
    linked_test_functions,
) -> tuple[TrustedDecision, FileScopedEvidence, ExecutionBinding, FileScopedProvenance]:
    """P6 entry point to the P5 decision layer.

    The execution-binding flag passed to P5 is derived exclusively from the
    verified host-side hashes; stale, missing, or ambiguous evidence can only
    force the A-fallback, never enable trusted acceptance. Returns the bound
    provenance alongside the decision so callers persist the evidence the
    decision actually used (never the unbounded records).
    """
    executed_paths = sorted({path for path, _ in set(baseline) | set(candidate)})
    bound, binding = bind_file_scoped_provenance(
        provenance, exec_result, executed_paths,
    )
    decision, evidence = evaluate_trusted_candidate(
        run_usable=run_usable,
        baseline=baseline,
        candidate=candidate,
        provenance=bound,
        linked_test_functions=linked_test_functions,
        execution_binding_verified=binding.complete,
    )
    return decision, evidence, binding, bound


def _mapped_target_names(
    codemap, idx: dict[str, SourceFunction], test_function: str,
) -> list[str]:
    """Resolve a test function to its CodeMap-mapped source target names.

    Returns the target's bare and qualified names when it resolves to a real
    top-level function. This is the linkage that supports user-written test
    names like `test_add_returns_sum` that the M8 naming grammar can never
    derive (grammar only strips `_basic`/`_usage`/`_edge_*` suffixes).
    """
    if codemap is None:
        return []
    names: list[str] = []
    seen: set[str] = set()
    for m in codemap.test_mappings:
        if m.test_function != test_function or not m.source_target:
            continue
        tgt = idx.get(m.source_target)
        if isinstance(tgt, SourceFunction):
            for cand in (tgt.name, tgt.qualified_name):
                if cand and cand not in seen:
                    seen.add(cand)
                    names.append(cand)
    return names


def _still_failing_tests_for_target(
    comparisons, codemap=None, idx: dict[str, SourceFunction] | None = None,
) -> dict[str, set[str]]:
    """Map source target name -> set of M9 still-failing test functions linked.

    Uses both the CodeMap `test_mappings` (primary: resolves user behavioral
    test names) and the M8 deterministic naming grammar that
    `_resolve_repair_targets` relies on, so the linkage covers every resolution
    path frozen into the repair contract.
    """
    from app.services.improvement import _candidate_target_keys, _source_index

    if idx is None:
        idx = _source_index(codemap)
    result: dict[str, set[str]] = {}
    for comp in comparisons or []:
        if comp.verdict != "still_failing":
            continue
        keys = list(_mapped_target_names(codemap, idx, comp.test_function))
        keys.extend(_candidate_target_keys(comp.test_function))
        for key in keys:
            result.setdefault(key, set()).add(comp.test_function)
    return result


def _relevant_tests_for_target(fn, still_by_target, behavioral_tests, diagnosis):
    """Union of retest-comparison and diagnosis-assertion evidence per target.

    Retest comparisons contribute still-failing tests that are behavioral
    (existing rule, unchanged). Diagnosis contributes failed ASSERTION
    findings linked to this function — user behavioral tests never enter
    retest comparisons, so without this their transitions are invisible to
    acceptance. Exception/timeout/collection findings never qualify (only
    assertions carry oracle evidence); unlinked findings never qualify.
    Finding test names already match pytest status keys verbatim,
    including parametrized `[..]` suffixes, so no normalization is applied.
    """
    relevant = {
        t for t in (still_by_target or {}).get(fn.name, set())
        if t in (behavioral_tests or set())
    }
    for finding in (getattr(diagnosis, "findings", None) or []):
        if getattr(finding, "category", "") != CATEGORY_ASSERTION:
            continue
        locs = getattr(finding, "linked_locations", None) or []
        if not any(getattr(loc, "qualified_name", "")
                   in (fn.qualified_name, fn.name) for loc in locs):
            continue
        test_function = getattr(finding, "test_function", "") or ""
        if test_function:
            relevant.add(test_function)
    return relevant


def _behavioral_test_functions(
    generated_test_dir: Path, funcs_by_file: dict[str, set[str]],
) -> set[str]:
    """Return test functions that are NOT still NotImplementedError scaffolds.

    A scaffold raises inside the *test body* and can never be resolved by any
    source repair, so it carries no evidence about a candidate. Reading the
    generated test file M11 actually copies is ground truth. When a file cannot
    be read/parsed, the test is treated as behavioral (fail closed).
    """
    import ast

    from app.services.improvement import _safe_generated_rel_path

    behavioral: set[str] = set()
    for test_file, func_names in (funcs_by_file or {}).items():
        rel = _safe_generated_rel_path(test_file)
        if rel is None:
            behavioral.update(func_names)
            continue
        test_path = generated_test_dir / rel
        if not test_path.is_file():
            behavioral.update(func_names)
            continue
        try:
            content = test_path.read_text(encoding="utf-8")
            tree = ast.parse(content)
        except (OSError, SyntaxError):
            behavioral.update(func_names)
            continue
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in func_names:
                found.add(node.name)
                snippet = ast.get_source_segment(content, node) or ""
                if "raise NotImplementedError" not in snippet:
                    behavioral.add(node.name)
        behavioral.update(func_names - found)  # unlocatable -> conservative
    return behavioral


def _has_target_transition(
    baseline: dict[str, str], candidate: dict[str, str], target_tests: set[str],
) -> bool:
    """True when at least one target-linked test moved failing -> passing.

    A candidate that only ['changes the source line', 'runs', 'passes an
    already-passing test'] cannot show a failing -> passing transition and is
    therefore not evidence-supported. Unfixable pre-existing failures are
    permitted to remain failing only when they never passed at baseline.
    """
    if not target_tests:
        return False
    for test in target_tests:
        if (
            baseline.get(test, "")
            and baseline.get(test) != STATUS_PASSED
            and candidate.get(test) == STATUS_PASSED
        ):
            return True
    return False


def _find_regressions(
    baseline: dict[str, str], candidate: dict[str, str],
) -> list[str]:
    """Tests that were passing at baseline but fail (or vanish) in the candidate run."""
    regressions: set[str] = set()
    for test, base_status in baseline.items():
        if base_status == STATUS_PASSED and candidate.get(test) != STATUS_PASSED:
            regressions.add(test)
    for test, cand_status in candidate.items():
        if cand_status != STATUS_PASSED and test not in baseline:
            regressions.add(test)  # unknown at baseline -> fail closed
    return sorted(regressions)


def trusted_policy_enabled() -> bool:
    """Feature gate for Strategy C (Design 02 §6.1). Default off.

    Off is the shipped behavior: no provenance reads, no file-scoped parsing,
    and no acknowledgement states are produced by the repair path.
    """
    return bool(getattr(config, "REPAIR_TRUSTED_POLICY", False))


def _trusted_policy_decision(
    exec_result,
    *,
    baseline_exec,
    workspace,
    project_id: str,
    linked_test_functions,
):
    """Evaluate the file-scoped C decision for one validation run.

    Returns ``(decision, evidence, binding, bound_provenance)`` or ``None``
    when the gate is off, the workspace/baseline is unavailable, or the
    evidence cannot be evaluated (legacy artifacts, unreadable records,
    unexpected errors). ``None`` means the caller keeps the unchanged
    Strategy A outcome; this helper never raises and never fabricates
    evidence (Design 02 §4.1/§4.3).
    """
    if (
        not trusted_policy_enabled()
        or workspace is None
        or baseline_exec is None
        or exec_result is None
    ):
        return None
    try:
        baseline = _parse_file_scoped_statuses(baseline_exec)
        candidate = _parse_file_scoped_statuses(exec_result)
        if not baseline or not candidate:
            return None
        executed_paths = sorted(
            {path for path, _ in baseline} | {path for path, _ in candidate}
        )
        provenance = load_file_scoped_provenance(workspace, project_id, executed_paths)
        run_usable = getattr(exec_result, "overall_status", "") not in (
            STATUS_TIMEOUT, STATUS_ERROR,
        )
        return evaluate_bound_trusted_candidate(
            run_usable=run_usable,
            exec_result=exec_result,
            baseline=baseline,
            candidate=candidate,
            provenance=provenance,
            linked_test_functions=linked_test_functions,
        )
    except Exception:
        return None


def _trusted_decision_override(decision) -> bool | None:
    """Map a §3.2 decision onto the boolean validation outcome.

    ``True`` accepts, ``False`` refuses, ``None`` keeps Strategy A's outcome
    (the A-fallback rows). No other policy input is consulted.
    """
    if decision.decision in (
        TRUSTED_DECISION_ACCEPT, TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS,
    ):
        return True
    if decision.decision in (TRUSTED_DECISION_REJECT, TRUSTED_DECISION_INCONCLUSIVE):
        return False
    return None


def _trusted_metadata_failure(result: RepairResult, reason: str) -> RepairResult:
    """Fail an accepted run closed when trusted metadata cannot persist.

    Used when the validation-time §3.2 decision cannot be re-derived or
    persisted at selection time: the run is failed so no approval is possible
    without the acknowledgement the recorded decision requires.
    """
    return result.model_copy(update={
        "status": REPAIR_FAILED,
        "approval_state": APPROVAL_REJECTED,
        "reasons": [*result.reasons, reason],
    })


def _attach_selection_trusted_metadata(
    result: RepairResult,
    attempt: RepairAttempt | None,
    *,
    baseline_exec,
    workspace,
    project_id: str,
    linked_test_functions,
) -> RepairResult:
    """Additively persist the C decision metadata for the selected candidate set.

    Recomputed from the persisted attempt's execution result at selection
    time; a no-op when the gate is off, for A-fallback/reject decisions, or
    when the execution evidence cannot be re-read (C never fabricates
    evidence). Only accepted candidates receive file-scoped metadata, and
    only a row-30 ``accept_with_diagnostics`` outcome issues the
    acknowledgement requirement (Design 02 §2.2/§2.3/§3.4). If the metadata
    cannot be persisted for an accepted candidate the run fails closed —
    no approval is possible without the recorded evidence.
    """
    if not trusted_policy_enabled() or workspace is None or baseline_exec is None:
        return result
    if attempt is None or attempt.execution_result is None:
        return result
    try:
        exec_result = TestExecutionResult.model_validate(attempt.execution_result)
    except Exception:
        return result
    trusted = _trusted_policy_decision(
        exec_result,
        baseline_exec=baseline_exec,
        workspace=workspace,
        project_id=project_id,
        linked_test_functions=linked_test_functions,
    )
    recorded = getattr(attempt, "trusted_decision", "") or ""
    if recorded in (
        TRUSTED_DECISION_ACCEPT, TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS,
    ):
        # Validation accepted this candidate under the trusted policy, so its
        # exact decision must be re-derived here: a silent None/A-fallback
        # would discard the metadata (and any acknowledgement) the recorded
        # decision requires. Fail closed instead (Design 02 §4.1/§4.3).
        if trusted is None or trusted[0].decision != recorded:
            return _trusted_metadata_failure(
                result,
                "Trusted decision metadata could not be re-derived consistently "
                f"at selection time (recorded {recorded!r}); failing closed "
                "(no approval is possible for this run).",
            )
    elif trusted is None or _trusted_decision_override(trusted[0]) is not True:
        return result
    decision, evidence, binding, bound = trusted
    try:
        return _apply_trusted_decision_metadata(
            result,
            decision=decision,
            evidence=evidence,
            baseline=_parse_file_scoped_statuses(baseline_exec),
            candidate=_parse_file_scoped_statuses(exec_result),
            provenance=bound,
            execution_binding=binding,
        )
    except Exception:
        return _trusted_metadata_failure(
            result,
            "Trusted decision metadata could not be persisted; failing closed "
            "(no approval is possible for this run).",
        )


def _validate_one_candidate(
    candidate,
    *,
    target_funcs: set[str],
    baseline_statuses: dict[str, str],
    source_dir: Path,
    generated_test_dir: Path,
    project_id: str,
    attempt_no: int,
    container_tag: str | None = None,
    baseline_exec=None,
    workspace: Path | None = None,
) -> tuple[RepairAttempt, bool, bool]:
    """Validate one candidate in a fresh isolated workspace.

    Returns (attempt, passed, unavailable). Unexpected execution errors
    propagate exactly as in the sequential loop (the stage fails closed
    upstream). Used by both the sequential loop and the parallel executor
    so decisions are identical in either path.

    With the trusted gate enabled and a workspace/baseline available, the
    §3.2 decision may override the bare-name outcome: accept /
    accept_with_diagnostics accept, reject / inconclusive refuse, and
    a_fallback keeps Strategy A exactly as computed above.
    """
    base_attempt = dict(
        attempt_number=attempt_no,
        candidate_id=candidate.candidate_id,
        file_path=candidate.file_path,
        source_location=candidate.source_location,
        operation=candidate.operation,
        before=candidate.before,
        after=candidate.after,
        rationale=candidate.rationale,
        created_at=_now(),
    )
    workspace_obj = _RepairWorkspace()
    try:
        err = workspace_obj.setup(source_dir, generated_test_dir, [candidate])
        if err:
            return (RepairAttempt(
                **base_attempt,
                validation_status=VALIDATION_FAILED,
                failure_reason=f"workspace setup failed: {err}",
            ), False, False)
        exec_result = _validated_exec(
            test_dir=workspace_obj.tests, project_id=project_id,
            source_root=workspace_obj.source,
            container_tag=container_tag,
        )
    finally:
        workspace_obj.destroy()
    if exec_result.overall_status == STATUS_UNAVAILABLE:
        return (RepairAttempt(
            **base_attempt,
            validation_status=VALIDATION_UNAVAILABLE,
            execution_result=exec_result.model_dump(),
            failure_reason="Docker execution environment unavailable; candidate not validated.",
        ), False, True)

    cand_statuses = _parse_test_statuses(exec_result)
    run_unusable = exec_result.overall_status in (STATUS_TIMEOUT, STATUS_ERROR)
    resolved = _has_target_transition(baseline_statuses, cand_statuses, target_funcs)
    regressions = _find_regressions(baseline_statuses, cand_statuses)
    passed = (not run_unusable and resolved and not regressions)
    if not passed:
        if not resolved and regressions:
            failure_reason = (
                f"Candidate validation rejected: target failure(s) not resolved and "
                f"{len(regressions)} regression(s) in previously-passing tests: "
                f"{', '.join(regressions)}."
            )
        elif not resolved:
            failure_reason = (
                "Candidate validation rejected: target failure(s) not resolved "
                "(no evidence the repaired source moved any target test from "
                "failing to passing)."
            )
        elif regressions:
            failure_reason = (
                f"Candidate validation rejected: {len(regressions)} regression(s) "
                f"in previously-passing tests: {', '.join(regressions)}."
            )
        else:
            failure_reason = (
                f"Candidate validation rejected: overall={exec_result.overall_status}, "
                f"passed={exec_result.summary.passed}, failed={exec_result.summary.failed}, "
                f"errors={exec_result.summary.errors}."
            )
    else:
        failure_reason = ""

    trusted = _trusted_policy_decision(
        exec_result,
        baseline_exec=baseline_exec,
        workspace=workspace,
        project_id=project_id,
        linked_test_functions=target_funcs,
    )
    trusted_decision = trusted[0].decision if trusted is not None else ""
    if trusted is not None:
        outcome = _trusted_decision_override(trusted[0])
        if outcome is True:
            passed = True
            failure_reason = ""
        elif outcome is False:
            passed = False
            note = f"trusted policy: {trusted[0].reason or trusted[0].decision}"
            if failure_reason:
                failure_reason = f"{failure_reason} ({note})"
            else:
                failure_reason = f"Candidate validation rejected under the {note}."
    return (RepairAttempt(
        **base_attempt,
        validation_status=VALIDATION_PASSED if passed else VALIDATION_FAILED,
        execution_result=exec_result.model_dump(),
        failure_reason=failure_reason,
        trusted_decision=trusted_decision,
    ), passed, False)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _max_attempts() -> int:
    clamped = max(1, min(int(config.REPAIR_MAX_ATTEMPTS), config.REPAIR_MAX_ATTEMPTS_HARD_MAX))
    return clamped


def _resolve_repair_targets(
    codemap, re_test_, diagnosis, suggested_names: dict[str, str],
):
    """Resolve still-failing test functions to their source functions.

    Uses improvement's `_resolve_target`, which prefers the CodeMap's
    `test_mappings` (the only linkage that resolves user behavioral test names
    like `test_add_returns_sum`) and falls back to the M8 deterministic naming
    grammar for generated `test_<target>_basic`/`_edge_*` names. Ambiguous
    matches resolve to nothing (fail closed, matching M8/M11 boundaries).

    Diagnosis assertion findings contribute targets too: user behavioral tests
    never enter retest comparisons, so their oracle evidence would otherwise
    be invisible here. Only failed assertions with linked locations qualify;
    parametrized `[..]` suffixes are stripped before resolution (mappings
    record bare names). Exception/timeout/collection findings never qualify.

    Linked locations are consumed directly (exact qualified-name match only):
    the diagnosis linker already resolved the failing call to a source
    function, so that resolution is honoured even when the test name matches
    no mapping or naming-grammar form. The test-name path still runs as a
    fallback for findings whose links do not resolve.
    """
    from app.services.improvement import _is_top_level_function, _resolve_target, _source_index

    idx = _source_index(codemap)
    targeted: list = []
    seen: set[str] = set()

    def _consider(test_function: str) -> None:
        base = (test_function or "").split("[", 1)[0]
        if not base:
            return
        qn, fn = _resolve_target(base, codemap, idx)
        if fn is None or not isinstance(fn, SourceFunction):
            return
        if qn not in seen:
            seen.add(qn)
            targeted.append(fn)

    def _consider_location(loc) -> None:
        """Resolve a linked source location to its top-level function.

        The location's qualified_name is emitted by the diagnosis linker from
        the CodeMap itself, so the collapsed name index may only be trusted
        when the entry's own qualified_name matches exactly and it is a
        top-level function; bare/ambiguous keys are refused (fail closed).
        """
        qn = getattr(loc, "qualified_name", "") or ""
        fn = idx.get(qn) if qn else None
        if fn is None or not isinstance(fn, SourceFunction):
            return
        if fn.qualified_name != qn or not _is_top_level_function(codemap, qn):
            return
        if qn not in seen:
            seen.add(qn)
            targeted.append(fn)

    comparisons = re_test_.comparisons if re_test_ is not None else []
    for comp in comparisons:
        if comp.verdict != "still_failing":
            continue
        _consider(comp.test_function)
    for finding in (getattr(diagnosis, "findings", None) or []):
        if getattr(finding, "status", "") != "failed":
            continue
        if getattr(finding, "category", "") != CATEGORY_ASSERTION:
            continue
        linked = getattr(finding, "linked_locations", None) or []
        if not linked:
            continue
        for loc in linked:
            _consider_location(loc)
        _consider(getattr(finding, "test_function", ""))
    return targeted


def repair_from_artifacts(
    diagnosis,
    codemap,
    test_plan,
    re_test,
    source_dir: Path,
    generated_test_dir: Path,
    project_id: str = "",
    workspace: Path | None = None,
) -> RepairResult:
    """Run the bounded repair loop from in-memory artifacts.

    Returns a RepairResult; the original source is NEVER modified. Raises
    nothing for expected states (missing inputs surface as blocked reasons).
    ``workspace`` enables the trusted policy's persisted P1-P3 provenance
    reads and additive metadata; ``None`` keeps the Strategy A path exactly
    as shipped.
    """
    warnings: list[str] = []
    reasons: list[str] = []

    if codemap is None:
        return RepairResult(
            project_id=project_id, status=REPAIR_BLOCKED,
            retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
            warnings=["CodeMap missing."],
            reasons=["repair blocked: no CodeMap evidence available."],
            created_at=_now(),
        )

    suggested_names: dict[str, str] = {}
    if test_plan is not None:
        for spec in test_plan.specs:
            suggested_names[spec.target_qualified_name] = spec.suggested_test_name

    # --- Resolve still-failing targets from M9 comparisons ---
    targets = _resolve_repair_targets(codemap, re_test, diagnosis, suggested_names)
    if not targets:
        return RepairResult(
            project_id=project_id, status=REPAIR_BLOCKED,
            retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
            warnings=["No still-failing target resolvable from M9 re-test."],
            reasons=["no justified repair candidate exists (no resolvable still-failing target)."],
            created_at=_now(),
        )

    # --- Target-linkage evidence (frozen M8 naming grammar) ---
    # For each still-failing target function, collect the generated tests that
    # actually carry behavioural evidence: tests whose bodies are NOT still
    # `raise NotImplementedError` scaffolds. Scaffolds raise inside the test
    # itself and can never be resolved by a source repair.
    still_by_target = _still_failing_tests_for_target(
        re_test.comparisons if re_test is not None else [],
        codemap=codemap,
    )
    funcs_by_file: dict[str, set[str]] = {}
    for comp in (re_test.comparisons if re_test is not None else []):
        if comp.verdict == "still_failing":
            funcs_by_file.setdefault(comp.test_file, set()).add(comp.test_function)
    behavioral_tests = _behavioral_test_functions(generated_test_dir, funcs_by_file)
    target_tests: dict[str, set[str]] = {}
    for fn in targets:
        target_tests[fn.qualified_name] = _relevant_tests_for_target(
            fn, still_by_target, behavioral_tests, diagnosis)

    # Phase 3/8: expose the repair targets this run discovered (grouped
    # assertion evidence merged with the resolved, attempted targets).
    planning_targets = _build_planning_targets(diagnosis, codemap, targets, target_tests)
    diagnosis_findings = diagnosis.findings if diagnosis is not None else []

    # --- Build the candidate pool (bounded + evidence-supported) ---
    pool: list[RepairCandidate] = []
    cand_to_fn: dict[str, object] = {}  # candidate_id -> source function it repairs
    seen_cands: set[str] = set()
    for fn in sorted(targets, key=lambda f: (f.file_path, f.line_start)):
        source_file = _resolve_source_file(source_dir, fn.file_path)
        if source_file is None:
            warnings.append(f"source unreachable/unsafe for {fn.qualified_name}.")
            continue
        try:
            content = source_file.read_text(encoding="utf-8-sig")
        except OSError as exc:
            warnings.append(f"could not read source for {fn.qualified_name}: {exc}")
            continue
        for cand in _generate_candidates_for_function(
            fn, suggested_names.get(fn.qualified_name, ""), source_file, content,
        ):
            if cand.candidate_id not in seen_cands:
                seen_cands.add(cand.candidate_id)
                pool.append(cand)
                cand_to_fn[cand.candidate_id] = fn
        # Assertion-established candidates: failing test contracts that
        # uniquely determine one operator (bounded shapes only; never
        # invents constants or logic). Comparison boundaries, threshold
        # guards, and rounded arithmetic are arbitrated with passing AND
        # failing evidence from the linked files. Same pool, same gates.
        for builder in (
            _candidates_from_test_assertions,
            _candidates_comparator,
            _candidates_guarded_constants,
            _candidates_wrapped_arithmetic,
        ):
            for cand in builder(
                fn, source_file, content, diagnosis_findings,
                [generated_test_dir, source_dir],
            ):
                if cand.candidate_id not in seen_cands:
                    seen_cands.add(cand.candidate_id)
                    pool.append(cand)
                    cand_to_fn[cand.candidate_id] = fn

    # --- M17-C3: optional AI-suggested candidates (same pool, same gates) ---
    # AI candidates join the deterministic pool below and face the identical
    # isolated-copy validation, acceptance, human approval, source-integrity,
    # and final-validation gates. A model patch can never reach the source
    # without sandbox proof plus explicit approval.
    try:
        from app.services import ai_repair as ai_fix

        ai_pairs, ai_warnings = ai_fix.suggest_ai_candidates(
            targets=targets,
            source_root=source_dir,
            codemap=codemap,
            re_test=re_test,
            diagnosis=diagnosis,
        )
        warnings.extend(ai_warnings)
        for ai_cand, ai_fn in ai_pairs:
            if ai_cand.candidate_id not in seen_cands:
                seen_cands.add(ai_cand.candidate_id)
                pool.append(ai_cand)
                cand_to_fn[ai_cand.candidate_id] = ai_fn
    except Exception as exc:  # fail-safe: deterministic pool stands
        warnings.append(f"AI repair suggestion skipped: {exc}")

    if not pool:
        return RepairResult(
            project_id=project_id, status=REPAIR_BLOCKED,
            retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
            warnings=warnings + ["No evidence-supported repair candidate exists for still-failing targets."],
            reasons=["no justified candidate exists; refusing to invent arbitrary patches."],
            targets=planning_targets,
            created_at=_now(),
        )

    # --- Bounded validation loop ---
    attempts: list[RepairAttempt] = []
    selected: RepairCandidate | None = None
    max_attempts = _max_attempts()
    tried: set[str] = set()
    unavailable = False

    # Deterministic order: confidence desc, then file/numeric line for stability.
    pool.sort(key=_pool_order_key)

    # --- Deterministic status-quo baseline run (tests against the UNMODIFIED
    # source), executed once and reused for every candidate. It provides the
    # per-test "before" state: previously-passing tests that a candidate must
    # not break, and target failures it must resolve. ---
    baseline_exec = _validated_exec(
        test_dir=generated_test_dir, project_id=project_id,
        source_root=source_dir,
    )
    if baseline_exec.overall_status == STATUS_UNAVAILABLE:
        return RepairResult(
            project_id=project_id, status=REPAIR_UNAVAILABLE,
            retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
            warnings=warnings + ["Docker execution environment unavailable for repair baseline."],
            reasons=["repair blocked: Docker execution environment unavailable."],
            targets=planning_targets,
            created_at=_now(),
        )
    if baseline_exec.overall_status in (STATUS_TIMEOUT, STATUS_ERROR):
        return RepairResult(
            project_id=project_id, status=REPAIR_UNAVAILABLE,
            retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
            warnings=warnings + ["Repair baseline execution errored/timed out; candidates cannot be validated safely."],
            reasons=["repair blocked: baseline execution unusable."],
            targets=planning_targets,
            created_at=_now(),
        )
    baseline_statuses = _parse_test_statuses(baseline_exec)
    if not baseline_statuses:
        warnings.append(
            "Baseline execution produced no parseable per-test statuses; "
            "candidate validation will fail closed."
        )

    return _finish_repair_validation(
        pool, tried, cand_to_fn, target_tests, max_attempts, baseline_statuses,
        source_dir, generated_test_dir, project_id, warnings, reasons,
        attempts, re_test, planning_targets=planning_targets,
        baseline_exec=baseline_exec, workspace=workspace,
    )


def _build_planning_targets(diagnosis, codemap, targets, target_tests) -> list[RepairTarget]:
    """Repair targets discovered for this run (Phase 3 grouping + resolution).

    Merges the planning layer's grouped assertion evidence (confidence,
    categories, depends_on) with the resolved targets actually considered;
    resolution-only targets carry their still-failing test evidence.
    """
    from app.services.repair_planning import build_repair_targets

    grouped, _ungrouped = build_repair_targets(diagnosis, codemap)
    by_name = {t.qualified_name: t for t in grouped}
    out: list[RepairTarget] = []
    for fn in targets:
        tests = sorted(target_tests.get(fn.qualified_name, set()))
        planned = by_name.get(fn.qualified_name) or by_name.get(fn.name)
        if planned is not None:
            out.append(planned.model_copy(update={
                "test_functions": sorted(set(planned.test_functions) | set(tests)),
            }))
            continue
        out.append(RepairTarget(
            qualified_name=fn.qualified_name,
            file_path=fn.file_path,
            line_start=fn.line_start,
            line_end=fn.line_end,
            test_functions=tests,
            evidence=[f"still-failing tests: {', '.join(tests)}"] if tests
            else ["resolved from re-test comparisons (no linked assertion evidence)"],
        ))
    return out

def _validate_candidates(
    jobs: list,
    *,
    baseline_statuses: dict[str, str],
    source_dir: Path,
    generated_test_dir: Path,
    project_id: str,
    start_no: int = 1,
    workers: int = 1,
    baseline_exec=None,
    workspace: Path | None = None,
):
    """Validate candidates, sequentially or concurrently, in pool order.

    `jobs` is a list of (candidate, target_funcs). Yields
    (candidate, attempt, passed, unavailable) in pool order. With
    workers<=1 validation is lazy: each item validates on demand as the
    generator is drained (the Phase 5A consumer always drains the whole
    slice so every independently passing candidate is available). Otherwise
    a ThreadPoolExecutor validates the wave
    concurrently — each validation owns a fresh isolated workspace AND a
    uniquely-named container, so workers never share state or kill each
    other's containers. A worker-level error falls back to sequential
    validation for that item; unexpected errors otherwise propagate like
    the sequential path (stage fails closed upstream).
    """
    if workers <= 1:
        for offset, (cand, funcs) in enumerate(jobs):
            attempt, passed, unav = _validate_one_candidate(
                cand, target_funcs=funcs, baseline_statuses=baseline_statuses,
                source_dir=source_dir, generated_test_dir=generated_test_dir,
                project_id=project_id, attempt_no=start_no + offset,
                container_tag=None,
                baseline_exec=baseline_exec, workspace=workspace,
            )
            yield (cand, attempt, passed, unav)
        return
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool_ex:
        futs = []
        for offset, (cand, funcs) in enumerate(jobs):
            tag = f"w{offset}-{cand.candidate_id[:8]}"
            futs.append(pool_ex.submit(
                _validate_one_candidate,
                cand, target_funcs=funcs, baseline_statuses=baseline_statuses,
                source_dir=source_dir, generated_test_dir=generated_test_dir,
                project_id=project_id, attempt_no=start_no + offset,
                container_tag=tag,
                baseline_exec=baseline_exec, workspace=workspace,
            ))
        try:
            for offset, ((cand, funcs), fut) in enumerate(zip(jobs, futs)):
                try:
                    yield (cand,) + fut.result()
                except Exception:
                    attempt, passed, unav = _validate_one_candidate(
                        cand, target_funcs=funcs,
                        baseline_statuses=baseline_statuses,
                        source_dir=source_dir,
                        generated_test_dir=generated_test_dir,
                        project_id=project_id, attempt_no=start_no + offset,
                        container_tag=None,
                        baseline_exec=baseline_exec, workspace=workspace,
                    )
                    yield (cand, attempt, passed, unav)
        finally:
            for fut in futs:
                fut.cancel()


def validate_repair_batch(
    candidates: list,
    *,
    target_tests: dict[str, set[str]],
    cand_to_fn,
    baseline_statuses: dict[str, str],
    source_dir: Path,
    generated_test_dir: Path,
    project_id: str,
    attempt_no: int,
    batch_tag: str = "batch",
    baseline_exec=None,
    workspace: Path | None = None,
) -> tuple[bool, RepairAttempt, str]:
    """Validate a combined patch of conflict-free candidates as one unit.

    Refuses (without running anything destructive) when members conflict.
    Otherwise applies ALL members to one fresh isolated workspace and runs
    the full suite once: every member must resolve at least one of its own
    target failures, and no previously-passing test may regress. A passing
    batch proves the combination is safe; a failing batch never blocks the
    single-candidate flow (divide-and-conquer fallback happens upstream).

    Under the trusted gate the per-member transition requirement stays
    unchanged; the §3.2 decision may only change regression treatment —
    trusted regressions still reject, recorded generated-test regressions
    become acknowledgement-requiring diagnostics, and incomplete evidence
    keeps Strategy A.
    """
    from app.services.repair_planning import conflict_graph

    member_ids = [c.candidate_id for c in candidates]
    graph = conflict_graph(candidates)
    for cid in member_ids:
        clashes = sorted((graph.get(cid) or set()) & set(member_ids))
        if clashes:
            return (False, RepairAttempt(
                attempt_number=attempt_no,
                candidate_id=f"batch:{'+'.join(member_ids)}",
                file_path="", source_location="", operation="batch",
                before="", after="",
                rationale=f"batch refused: {cid} conflicts with {clashes}",
                validation_status=VALIDATION_FAILED,
                failure_reason=f"batch refused: conflicting edits between {cid} and {clashes}",
                created_at=_now(),
            ), f"batch refused: conflicting edits between {cid} and {clashes}")

    def _member_targets(cand) -> set[str]:
        fn = (cand_to_fn or {}).get(cand.candidate_id)
        if fn is None:
            return set()
        return set((target_tests or {}).get(fn.qualified_name, set()))

    base_record = dict(
        attempt_number=attempt_no,
        candidate_id=f"batch:{'+'.join(member_ids)}",
        file_path=candidates[0].file_path if len({c.file_path for c in candidates}) == 1 else "",
        source_location="",
        operation="batch",
        before="",
        after="",
        rationale="combined validation of " + ", ".join(member_ids),
        created_at=_now(),
    )
    workspace_obj = _RepairWorkspace()
    try:
        err = workspace_obj.setup(source_dir, generated_test_dir, list(candidates))
        if err:
            return (False, RepairAttempt(
                **base_record,
                validation_status=VALIDATION_FAILED,
                failure_reason=f"batch workspace setup failed: {err}",
            ), f"batch workspace setup failed: {err}")
        exec_result = _validated_exec(
            test_dir=workspace_obj.tests, project_id=project_id,
            source_root=workspace_obj.source,
            container_tag=batch_tag,
        )
    finally:
        workspace_obj.destroy()
    if exec_result.overall_status == STATUS_UNAVAILABLE:
        return (False, RepairAttempt(
            **base_record,
            validation_status=VALIDATION_UNAVAILABLE,
            execution_result=exec_result.model_dump(),
            failure_reason="Docker execution environment unavailable; batch not validated.",
        ), "batch unavailable: Docker execution environment unavailable")
    combined = _parse_test_statuses(exec_result)
    run_unusable = exec_result.overall_status in (STATUS_TIMEOUT, STATUS_ERROR)
    dead = [c.candidate_id for c in candidates
            if not _has_target_transition(
                baseline_statuses, combined, _member_targets(c))]
    regressions = _find_regressions(baseline_statuses, combined)
    trusted = None
    if not run_unusable and not dead:
        union_targets: set[str] = set()
        for member in candidates:
            union_targets |= _member_targets(member)
        trusted = _trusted_policy_decision(
            exec_result,
            baseline_exec=baseline_exec,
            workspace=workspace,
            project_id=project_id,
            linked_test_functions=union_targets,
        )
    trusted_override = (
        _trusted_decision_override(trusted[0]) if trusted is not None else None
    )
    if trusted_override is True:
        ok = True
    elif trusted_override is False:
        ok = False
    else:
        ok = not (run_unusable or dead or regressions)
    if not ok:
        parts = []
        if run_unusable:
            parts.append(f"overall={exec_result.overall_status}")
        if dead:
            parts.append(f"members without a transition: {dead}")
        if regressions:
            parts.append(f"{len(regressions)} regression(s): {', '.join(regressions)}")
        reason = "batch validation rejected: " + "; ".join(parts) + "."
        if trusted_override is False:
            reason += (
                f" (trusted policy: {trusted[0].reason or trusted[0].decision})"
            )
        return (False, RepairAttempt(
            **base_record,
            validation_status=VALIDATION_FAILED,
            execution_result=exec_result.model_dump(),
            failure_reason=reason,
            trusted_decision=(trusted[0].decision if trusted is not None else ""),
        ), reason)
    if regressions:
        detail = (
            "batch validated under the trusted policy: recorded generated-test "
            f"conflict(s) require acknowledgement ({', '.join(regressions)})"
        )
    else:
        detail = "batch validated: every member resolved a target failure with no regressions"
    return (True, RepairAttempt(
        **base_record,
        validation_status=VALIDATION_PASSED,
        execution_result=exec_result.model_dump(),
        failure_reason="",
        trusted_decision=(trusted[0].decision if trusted is not None else ""),
    ), detail)


def _approved_batch_result(
    batch_members, batch_attempt, *, project_id, retest_diagnosis_id,
    attempts, target_tests, cand_to_fn, warnings, reasons,
    baseline_statuses, targets=None, baseline_exec=None, workspace=None,
):
    """Build the approval-pending result for a validated batch."""
    first = batch_members[0]
    union_targets: set[str] = set()
    for member in batch_members:
        fn = (cand_to_fn or {}).get(member.candidate_id)
        if fn is not None:
            union_targets |= set((target_tests or {}).get(fn.qualified_name, set()))
    cand_for_result = first.model_copy(
        update={"attempt_number": batch_attempt.attempt_number,
                "target_function": first.target_function},
    )
    reasons.append(
        f"Batch of {len(batch_members)} candidates validated together "
        f"({', '.join(c.candidate_id for c in batch_members)}); "
        "no member interactions, no regressions."
    )
    result = RepairResult(
        project_id=project_id,
        status=REPAIR_VALIDATED_PENDING_APPROVAL,
        retest_diagnosis_id=retest_diagnosis_id,
        attempts=attempts,
        selected_candidate=cand_for_result,
        selected_batch=list(batch_members),
        approval_state=APPROVAL_PENDING,
        application_state=APPLICATION_NOT_APPLIED,
        baseline_statuses=dict(baseline_statuses),
        target_test_functions=sorted(union_targets),
        targets=list(targets or []),
        warnings=warnings,
        reasons=reasons,
        created_at=_now(),
    )
    return _attach_selection_trusted_metadata(
        result,
        batch_attempt,
        baseline_exec=baseline_exec,
        workspace=workspace,
        project_id=project_id,
        linked_test_functions=union_targets,
    )
def _largest_compatible_batch(passers: list) -> list:
    """Largest conflict-free subset of independently passing candidates.

    Uses the planning layer's greedy packing (pool order preserved, so the
    result is deterministic); the first batch with the strictly greatest
    size wins. Returns [] when no batch of two or more exists, preserving
    the single-candidate flow. ``passers`` are already in pool order.
    """
    if len(passers) < 2:
        return []
    from app.services.repair_planning import compose_batches

    cap = max(1, min(int(config.REPAIR_MAX_BATCH_SIZE), 8))
    best: list = []
    for batch in compose_batches(list(passers), max_size=cap):
        if len(batch) > len(best):
            best = batch
    return best if len(best) >= 2 else []


def _finish_repair_validation(
    pool, tried, cand_to_fn, target_tests, max_attempts, baseline_statuses,
    source_dir, generated_test_dir, project_id, warnings, reasons,
    attempts, re_test, planning_targets=None, baseline_exec=None,
    workspace=None,
):
    """Validate the pool slice, select or batch-approve, or report failure.

    Extracted as a module-level helper so repair_from_artifacts stays a
    straight-line orchestrator. Mutates attempts/reasons/warnings in place
    and returns the terminal RepairResult.

    Phase 5A scheduling: every candidate in the slice is validated, in pool
    order, regardless of earlier outcomes — a first pass no longer
    short-circuits the remaining candidates, so independent passing members
    can combine. Independently passing candidates are partitioned by the
    planning layer's conflict-aware packing; the largest compatible batch
    is re-validated through the existing combined gate and offered for
    approval. When no batch of 2+ validates, the first passer falls back to
    the historical single-candidate flow. No gate is weakened: each member
    still needs its own failing->passing transition with zero regressions.
    """
    unavailable = False
    # --- Validation slice: candidates in pool order, bounded like before ---
    workers = max(1, min(int(config.REPAIR_MAX_WORKERS), 8))
    untried = [c for c in pool if c.candidate_id not in tried]
    slice_jobs: list[tuple] = []
    for cand in untried:
        tried.add(cand.candidate_id)
        target_fn = cand_to_fn.get(cand.candidate_id)
        target_funcs = (
            target_tests.get(target_fn.qualified_name, set())
            if target_fn is not None else set()
        )
        slice_jobs.append((cand, target_funcs))
        if len(slice_jobs) >= max_attempts:
            break
    passers: list[tuple] = []
    if not slice_jobs:
        reasons.append("No additional evidence-supported candidate available; stopped early.")
    else:
        if workers > 1:
            warnings.append(
                f"Validating {len(slice_jobs)} candidate(s) across "
                f"{workers} workers; decisions follow pool order.")
            # Materialize the wave: every executed attempt must be recorded
            # and the full result set feeds batch composition.
            ordered = list(_validate_candidates(
                slice_jobs,
                baseline_statuses=baseline_statuses,
                source_dir=source_dir,
                generated_test_dir=generated_test_dir,
                project_id=project_id,
                start_no=1,
                workers=workers,
                baseline_exec=baseline_exec,
                workspace=workspace,
            ))
        else:
            # Drain the lazy generator: Phase 5A validates the whole slice
            # (was: stop at the first pass) so every independently passing
            # candidate is available for batch composition.
            ordered = _validate_candidates(
                slice_jobs,
                baseline_statuses=baseline_statuses,
                source_dir=source_dir,
                generated_test_dir=generated_test_dir,
                project_id=project_id,
                start_no=1,
                workers=workers,
                baseline_exec=baseline_exec,
                workspace=workspace,
            )
        for cand, attempt, passed, unav in ordered:
            attempts.append(attempt)
            attempt_no = attempt.attempt_number
            if unav:
                unavailable = True
                break
            if passed:
                passers.append((cand, attempt_no))
                reasons.append(
                    f"Candidate {cand.candidate_id} validated in attempt "
                    f"{attempt_no} (target failure resolved, no regressions).")
            else:
                reasons.append(
                    f"Attempt {attempt_no} failed; candidate {cand.candidate_id} rejected.")
        if not passers and not unavailable and len(slice_jobs) >= len(untried):
            # Validated everything available without a pass: pool drained.
            reasons.append("No additional evidence-supported candidate available; stopped early.")

    if passers and not unavailable:
        batch_members = _largest_compatible_batch([c for c, _ in passers])
        if len(batch_members) >= 2:
            ok, batch_attempt, detail = validate_repair_batch(
                batch_members,
                target_tests=target_tests,
                cand_to_fn=cand_to_fn,
                baseline_statuses=baseline_statuses,
                source_dir=source_dir,
                generated_test_dir=generated_test_dir,
                project_id=project_id,
                attempt_no=max(a.attempt_number for a in attempts) + 1,
                batch_tag=f"batch-{passers[0][1]}",
                baseline_exec=baseline_exec,
                workspace=workspace,
            )
            attempts.append(batch_attempt)
            if ok:
                return _approved_batch_result(
                    batch_members, batch_attempt,
                    project_id=project_id,
                    retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
                    attempts=attempts,
                    target_tests=target_tests,
                    cand_to_fn=cand_to_fn,
                    warnings=warnings,
                    reasons=reasons,
                    baseline_statuses=baseline_statuses,
                    targets=planning_targets or [],
                    baseline_exec=baseline_exec,
                    workspace=workspace,
                )
            warnings.append(detail + "; falling back to single-candidate flow.")
        cand, attempt_no = passers[0]
        target_fn = cand_to_fn.get(cand.candidate_id)
        target_funcs = (
            target_tests.get(target_fn.qualified_name, set())
            if target_fn is not None else set()
        )
        cand_for_result = cand.model_copy(
            update={"attempt_number": attempt_no,
                    "target_function": cand.target_function},
        )
        selected_attempt = next(
            (a for a in attempts
             if a.candidate_id == cand.candidate_id
             and a.attempt_number == attempt_no),
            None,
        )
        return _attach_selection_trusted_metadata(
            RepairResult(
                project_id=project_id,
                status=REPAIR_VALIDATED_PENDING_APPROVAL,
                retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
                attempts=attempts,
                selected_candidate=cand_for_result,
                approval_state=APPROVAL_PENDING,
                application_state=APPLICATION_NOT_APPLIED,
                baseline_statuses=dict(baseline_statuses),
                target_test_functions=sorted(target_funcs),
                targets=planning_targets or [],
                warnings=warnings,
                reasons=reasons,
                created_at=_now(),
            ),
            selected_attempt,
            baseline_exec=baseline_exec,
            workspace=workspace,
            project_id=project_id,
            linked_test_functions=target_funcs,
        )

    # --- Never reached a pass ---
    if unavailable:
        status = REPAIR_UNAVAILABLE
        reasons.append("repair blocked: Docker execution environment unavailable.")
    elif not attempts:
        status = REPAIR_BLOCKED
        reasons.append("no repair attempt could be prepared.")
    else:
        status = REPAIR_FAILED
        reasons.append("all evidence-supported candidates failed validation; source left untouched.")

    return RepairResult(
        project_id=project_id,
        status=status,
        retest_diagnosis_id=(re_test.diagnosis_id if re_test else ""),
        attempts=attempts,
        approval_state=APPROVAL_PENDING,
        application_state=APPLICATION_NOT_APPLIED,
        targets=planning_targets or [],
        warnings=warnings,
        reasons=reasons,
        created_at=_now(),
    )


def repair_project(
    project_id: str,
    workspace: Path | None = None,
) -> RepairResult:
    """Orchestrate bounded source repair from persisted .meta artifacts.

    Serialized on the same per-project lock the pipeline uses
    (``pipeline._project_lock``, reentrant): concurrent repair runs and
    approvals for one project can never interleave or overwrite each other's
    persisted repair state. Reads M7 diagnosis, M3 CodeMap, M4 TestPlan, and
    M9 re-test result. Raises FileNotFoundError when a required artifact does
    not exist. The original source is never modified here.
    """
    from app.services import pipeline as pipeline_service

    with pipeline_service._project_lock(project_id):
        return _repair_project_unlocked(project_id, workspace)


def _repair_project_unlocked(
    project_id: str,
    workspace: Path | None = None,
) -> RepairResult:
    from app.services import project_ingestion as ingestion

    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    meta = ingestion.read_meta(ws, project_id)
    raw_diag = ingestion.read_diagnosis(ws, project_id)
    if raw_diag is None:
        raise FileNotFoundError("No diagnosis result. Run /diagnose first.")
    from app.models.diagnosis import DiagnosisResult
    diagnosis = DiagnosisResult.model_validate_json(raw_diag)

    raw_codemap = ingestion.read_codemap(ws, project_id)
    if raw_codemap is None:
        raise FileNotFoundError("No CodeMap result. Run /discover first.")
    from app.models.codemap import CodeMap
    codemap = CodeMap.model_validate_json(raw_codemap)

    test_plan = None
    raw_plan = ingestion.read_test_plan(ws, project_id)
    if raw_plan is not None:
        from app.models.test_plan import TestPlan
        test_plan = TestPlan.model_validate_json(raw_plan)

    raw_retest = ingestion.read_retest(ws, project_id)
    if raw_retest is None:
        raise FileNotFoundError("No re-test result. Run /retest first.")
    from app.models.retest import ReTestResult
    re_test = ReTestResult.model_validate_json(raw_retest)

    src_dir = Path(meta.source_path) if meta.origin == "path" else ingestion.source_dir(ws, project_id)
    result = repair_from_artifacts(
        diagnosis, codemap, test_plan, re_test,
        source_dir=src_dir,
        generated_test_dir=Path(ws) / project_id / "generated_tests",
        project_id=project_id,
        workspace=ws,
    )
    ingestion.save_repair(ws, result.model_dump_json())
    return result


# ---------------------------------------------------------------------------
# Approval + application + final validation
# ---------------------------------------------------------------------------

_APPROVAL_REJECTED_SOURCE_CHANGED = "Original source changed since candidate validation; approval invalidated."

_JOURNAL_CORRUPT_GUIDANCE = (
    "Inspect and remove the journal at .meta/repair_transaction.json to "
    "discard the interrupted transaction."
)


class RepairEvidenceCorruptError(Exception):
    """Persisted repair evidence exists but is unreadable (corrupt).

    The standalone approval path can NEVER act on corrupt evidence: we refuse
    to fabricate a result or to touch the source. Surfaced as a recoverable
    conflict (409) with a safe reason.
    """


ACK_REASON_REQUIRED = "acknowledgement_required"
ACK_REASON_MISMATCH = "ack_digest_mismatch"
ACK_REASON_NOT_REQUIRED = "acknowledgement_not_required"
ACK_REASON_NO_PENDING = "no_pending_validated_candidate"


class RepairAcknowledgementError(Exception):
    """Refusal of an acknowledgement or approval (Design 02 §2.4/§3.4).

    ``reason`` is the stable machine-readable conflict reason
    (``acknowledgement_required`` / ``ack_digest_mismatch`` / ...). The
    candidate is never consumed by a refusal: the persisted artifact stays
    ``validated_pending_approval`` so a re-review/re-ack can resume.
    """

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _ack_record_is_consistent(result: RepairResult) -> None:
    """Fail closed on a missing/unsupported/inconsistent ack record.

    Legacy artifacts carry ``ack_state=not_required`` with empty ack fields and
    remain readable. An artifact that claims an acknowledgement state must
    carry a complete, digest-bound record for the supported policy version;
    anything else is treated as corrupt evidence, never silently downgraded.
    """
    state = result.ack_state
    if state not in VALID_ACK_STATES:
        raise RepairEvidenceCorruptError(
            f"Persisted repair result has an unsupported acknowledgement state "
            f"({state!r}); refusing to acknowledge or approve."
        )
    if state == ACK_NOT_REQUIRED:
        if (
            result.required_digest
            or result.acknowledged_digest
            or result.acknowledged_at is not None
        ):
            raise RepairEvidenceCorruptError(
                "Persisted repair result has acknowledgement evidence while its "
                "state is not_required (inconsistent); refusing to acknowledge "
                "or approve."
            )
        if result.trusted_decision == TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS:
            # Design 02 §3.4: a row-30 validation can never be not_required;
            # the server treats such a record as required (fail closed).
            raise RepairEvidenceCorruptError(
                "Persisted repair result is a trusted accept-with-diagnostics "
                "validation but carries no acknowledgement requirement "
                "(inconsistent); refusing to acknowledge or approve."
            )
        return
    if result.policy_version != TRUSTED_POLICY_VERSION:
        raise RepairEvidenceCorruptError(
            "Persisted repair result requires acknowledgement under unsupported "
            f"policy version {result.policy_version!r} (expected "
            f"{TRUSTED_POLICY_VERSION!r}); refusing to acknowledge or approve."
        )
    if not _SHA256_HEX_RE.match(result.required_digest):
        raise RepairEvidenceCorruptError(
            "Persisted repair result is missing a valid required evidence "
            "digest; refusing to acknowledge or approve."
        )
    if state == ACK_REQUIRED:
        if result.acknowledged_digest or result.acknowledged_at is not None:
            raise RepairEvidenceCorruptError(
                "Persisted repair result is required-acknowledgement state but "
                "also carries acknowledgement data (inconsistent); refusing to "
                "acknowledge or approve."
            )
        return
    if not _SHA256_HEX_RE.match(result.acknowledged_digest):
        raise RepairEvidenceCorruptError(
            "Persisted repair result is acknowledged but carries no valid "
            "acknowledged digest; refusing to approve."
        )
    if result.acknowledged_at is None:
        raise RepairEvidenceCorruptError(
            "Persisted repair result is acknowledged but carries no "
            "acknowledgement timestamp; refusing to approve."
        )


def _assert_approval_acknowledged(result: RepairResult) -> None:
    """Enforce the Design 02 §2.4 approval precondition (server-side).

    Runs after the recovery branches and before any source verification or
    apply. The digest is always recomputed from the persisted result; a stale
    acknowledgement (evidence changed since the ack) is refused. Strategy-A /
    legacy results are ``not_required`` and take the unchanged path.
    """
    _ack_record_is_consistent(result)
    if result.ack_state == ACK_NOT_REQUIRED:
        return
    recomputed = compute_validation_digest(result)
    if result.required_digest != recomputed:
        raise RepairAcknowledgementError(
            ACK_REASON_MISMATCH,
            "The persisted acknowledgement evidence no longer matches this "
            "validation (stale or tampered); re-review and acknowledge again.",
        )
    if result.ack_state == ACK_REQUIRED:
        if result.acknowledged_digest != recomputed:
            raise RepairAcknowledgementError(
                ACK_REASON_REQUIRED,
                "This repair carries generated-test diagnostics that require an "
                "explicit acknowledgement bound to the current evidence digest "
                "before approval.",
            )
        return
    if result.acknowledged_digest != recomputed:
        raise RepairAcknowledgementError(
            ACK_REASON_MISMATCH,
            "The persisted acknowledgement digest does not match the current "
            "validation evidence (stale); re-review and acknowledge again.",
        )


def acknowledge_repair(
    project_id: str,
    digest: str,
    workspace: Path | None = None,
) -> RepairResult:
    """Record a server-validated acknowledgement for a pending repair.

    Restart-safe by construction (Design 02 §2.3/§2.6/§4.2): the persisted
    artifact is re-read and the evidence digest recomputed under the same
    reentrant per-project lock validation and approval use. The client digest
    is only a confirmation token — it must equal both the persisted
    ``required_digest`` and the recomputed digest, so replaying an old digest
    after re-validation fails. The candidate and approval state are unchanged;
    only the acknowledgement fields are persisted.
    """
    from app.services import pipeline as pipeline_service

    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    with pipeline_service._project_lock(project_id):
        from app.services import project_ingestion as ingestion

        result = _read_latest_repair(ws, project_id)
        _ack_record_is_consistent(result)
        if (
            result.status != REPAIR_VALIDATED_PENDING_APPROVAL
            or result.selected_candidate is None
            or result.application_state == APPLICATION_APPLIED
        ):
            raise RepairAcknowledgementError(
                ACK_REASON_NO_PENDING,
                "No validated candidate is pending approval; there is nothing "
                "to acknowledge.",
            )
        if result.ack_state == ACK_NOT_REQUIRED:
            raise RepairAcknowledgementError(
                ACK_REASON_NOT_REQUIRED,
                "This repair carries no acknowledgement-requiring diagnostics.",
            )
        recomputed = compute_validation_digest(result)
        if (
            not isinstance(digest, str)
            or not _SHA256_HEX_RE.match(digest)
            or digest != result.required_digest
            or result.required_digest != recomputed
        ):
            raise RepairAcknowledgementError(
                ACK_REASON_MISMATCH,
                "The supplied acknowledgement digest does not match the current "
                "validation evidence; re-fetch the repair and acknowledge the "
                "current required digest.",
            )
        if (
            result.ack_state == ACK_ACKNOWLEDGED
            and result.acknowledged_digest == digest
        ):
            return result
        updated = result.model_copy(update={
            "ack_state": ACK_ACKNOWLEDGED,
            "acknowledged_digest": digest,
            "acknowledged_at": _now(),
        })
        ingestion.save_repair(ws, updated.model_dump_json())
        return updated


def ensure_approval_acknowledgement(
    project_id: str, workspace: Path | None = None,
) -> None:
    """Pre-approval acknowledgement check with recovery precedence preserved.

    Read-only companion to the in-approval gate (Design 02 §2.4 step 6) used
    by the pipeline approval action so a blocked acknowledgement surfaces as
    the same 409 conflict contract instead of a failed stage. Recovery
    conditions (journal on disk, interrupted final validation) take
    precedence exactly as in ``_approve_repair_unlocked``: the pre-check
    steps aside so reconciliation still runs first. Raises
    ``RepairAcknowledgementError`` / ``RepairEvidenceCorruptError``;
    ``FileNotFoundError`` when no repair result exists (the approval stage
    reports that as before).
    """
    from app.services import project_ingestion as ingestion

    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    result = _read_latest_repair(ws, project_id)
    try:
        tx_raw = ingestion.read_repair_transaction(ws, project_id)
    except OSError:
        tx_raw = None
    if tx_raw is not None:
        return  # reconciliation runs first; ack is irrelevant to recovery
    if (
        result.application_state == APPLICATION_APPLIED
        and result.final_validation.status
        in (FINAL_VALIDATION_NOT_RUN, FINAL_VALIDATION_UNAVAILABLE)
    ):
        return  # interrupted final validation re-runs without re-applying
    if result.status != REPAIR_VALIDATED_PENDING_APPROVAL or result.selected_candidate is None:
        return  # the approval stage rejects this case as before
    if result.application_state == APPLICATION_APPLIED:
        return
    _assert_approval_acknowledged(result)


def _read_latest_repair(workspace: Path, project_id: str) -> RepairResult:
    from app.services import project_ingestion as ingestion

    try:
        raw = ingestion.read_repair(workspace, project_id)
    except OSError as exc:
        raise RepairEvidenceCorruptError(
            f"Persisted repair result cannot be read: {exc}"
        ) from exc
    if raw is None:
        raise FileNotFoundError("No repair result. Run /repair first.")
    try:
        return RepairResult.model_validate_json(raw)
    except ValidationError as exc:
        raise RepairEvidenceCorruptError(
            "Persisted repair result is unreadable (corrupt); refusing to "
            "approve or apply anything on corrupt evidence. This is a "
            "recoverable condition: re-run /repair."
        ) from exc


def _stage_write(path: Path, content: str) -> Path:
    """Write content to a sibling .tmp file; the real file is untouched."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    return tmp


def _commit_write(tmp: Path, path: Path) -> None:
    """Atomically move a staged .tmp file over the real file."""
    os.replace(tmp, path)


def _journal_rel_path_safe(file_path: str) -> bool:
    """Path hygiene for a journal-recorded source path.

    Mirrors the approval path rules: no empty/absolute/drive-prefixed paths,
    no traversal components, no overlong components. Real containment inside
    the source root is enforced separately by ``_resolve_source_file``.
    """
    if not file_path or not file_path.strip():
        return False
    if "\x00" in file_path:
        return False
    cleaned = file_path.replace("\\", "/").strip()
    if len(cleaned) > 1 and cleaned[1] == ":":
        return False
    cleaned = cleaned.lstrip("/")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or any(len(p) > 255 for p in parts):
        return False
    return True


def _parse_repair_transaction(raw: str, project_id: str) -> RepairTransaction:
    """Parse and shape-validate the journal; malformed evidence fails closed."""
    try:
        transaction = RepairTransaction.model_validate_json(raw)
    except ValidationError as exc:
        raise RepairEvidenceCorruptError(
            "Repair transaction journal is unreadable (corrupt); refusing to "
            "reconcile or modify source. " + _JOURNAL_CORRUPT_GUIDANCE
        ) from exc
    if transaction.project_id != project_id:
        raise RepairEvidenceCorruptError(
            "Repair transaction journal belongs to a different project; "
            "refusing to reconcile. " + _JOURNAL_CORRUPT_GUIDANCE
        )
    if transaction.schema_version != REPAIR_TRANSACTION_SCHEMA_VERSION:
        raise RepairEvidenceCorruptError(
            "Repair transaction journal schema version "
            f"{transaction.schema_version} is not supported (expected "
            f"{REPAIR_TRANSACTION_SCHEMA_VERSION}); refusing to reconcile or "
            "modify source. " + _JOURNAL_CORRUPT_GUIDANCE
        )
    return transaction


def _classify_transaction_file(
    source_root: Path, entry: RepairTransactionFile
) -> tuple[str, Path | None]:
    """Classify one journal file against the current on-disk source.

    Returns (state, resolved_path) where state is one of:
    - "malformed": recorded path fails hygiene checks (never trusted);
    - "conflict": missing/escaping at resolution time or content matches
      neither the recorded original nor the recorded replacement;
    - "replaced": current content equals the recorded replacement;
    - "original": current content equals the recorded original.
    """
    if not _journal_rel_path_safe(entry.rel_path):
        return "malformed", None
    resolved = _resolve_source_file(source_root, entry.rel_path)
    if resolved is None:
        return "conflict", None
    try:
        current = resolved.read_text(encoding="utf-8")
    except OSError:
        return "conflict", resolved
    if current == entry.replacement_content:
        return "replaced", resolved
    if current == entry.original_content:
        return "original", resolved
    return "conflict", resolved


def _recover_from_transaction(
    ws: Path,
    project_id: str,
    result: RepairResult,
    source_root: Path,
    transaction: RepairTransaction,
) -> RepairResult:
    """Reconcile an interrupted application from its durable journal.

    Never guesses: every recorded file must still match either the recorded
    original (safe to complete) or the recorded replacement (already done).
    Anything else fails closed naming the conflicting files, and no source
    file is overwritten. Completion of the verified remainder re-runs final
    validation once the whole batch is on disk; the journal is removed only
    after the outcome has been durably persisted.
    """
    from app.services import project_ingestion as ingestion

    current_ids = {
        c.candidate_id
        for c in (
            list(result.selected_batch)
            or ([result.selected_candidate] if result.selected_candidate else [])
        )
    }
    journal_ids = set(transaction.candidate_ids)
    if not current_ids or journal_ids != current_ids:
        if result.status == REPAIR_VALIDATED_PENDING_APPROVAL:
            result.status = REPAIR_REJECTED
            result.approval_state = APPROVAL_REJECTED
        result.reasons.append(
            "Interrupted-application recovery refused: the transaction journal "
            f"belongs to candidate(s) {sorted(journal_ids)} but the current "
            f"repair record is for candidate(s) {sorted(current_ids)}; refusing "
            "to reconcile. The journal was discarded."
        )
        ingestion.save_repair(ws, result.model_dump_json())
        ingestion.delete_repair_transaction(ws, project_id)
        return result

    classified = [
        (entry, *_classify_transaction_file(source_root, entry))
        for entry in transaction.files
    ]
    malformed = [
        entry.rel_path for entry, state, _ in classified if state == "malformed"
    ]
    if malformed:
        raise RepairEvidenceCorruptError(
            "Repair transaction journal contains unsafe source path(s) "
            f"{malformed}; refusing to reconcile or modify source. "
            + _JOURNAL_CORRUPT_GUIDANCE
        )

    replaced = [
        entry.rel_path for entry, state, _ in classified if state == "replaced"
    ]
    original_paths = [
        entry.rel_path for entry, state, _ in classified if state == "original"
    ]
    conflicts = [
        entry.rel_path for entry, state, _ in classified if state == "conflict"
    ]
    if conflicts:
        result.status = REPAIR_FAILED
        result.approval_state = APPROVAL_REJECTED
        result.reasons.append(
            "Interrupted-application recovery refused: file(s) "
            f"{conflicts} match neither the recorded original nor the recorded "
            "replacement (third-party edits). Already replaced: "
            f"{replaced}. Not replaced: {original_paths}. No files were "
            "modified by this recovery."
        )
        ingestion.save_repair(ws, result.model_dump_json())
        ingestion.delete_repair_transaction(ws, project_id)
        return result

    # Stale journal for a fully applied, fully validated transaction whose
    # journal cleanup crashed: the outcome is already durable — just clean up.
    if (
        not original_paths
        and result.application_state == APPLICATION_APPLIED
        and result.final_validation.status
        in (FINAL_VALIDATION_PASSED, FINAL_VALIDATION_FAILED)
    ):
        ingestion.delete_repair_transaction(ws, project_id)
        return result

    result.status = REPAIR_APPROVED
    result.approval_state = APPROVAL_APPROVED
    staged: list[tuple[RepairTransactionFile, Path, Path]] = []
    completed: list[str] = []
    try:
        for entry, state, path in classified:
            if state == "original" and path is not None:
                staged.append(
                    (entry, _stage_write(path, entry.replacement_content), path)
                )
        for entry, tmp, path in staged:
            _commit_write(tmp, path)
            completed.append(entry.rel_path)
    except Exception as exc:  # never corrupt the source; journal stays for retry
        for _, tmp, _ in staged:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        result.status = REPAIR_FAILED
        result.approval_state = APPROVAL_REJECTED
        already = replaced + completed
        not_replaced = [p for p in original_paths if p not in completed]
        if already:
            result.reasons.append(
                "Patch application failed PARTIALLY: the validated patch "
                f"reached some files. Already replaced: {already}. "
                f"Not replaced: {not_replaced}. Error: {exc}"
            )
        else:
            result.reasons.append(
                f"Could not complete the interrupted patch: {exc}"
            )
        ingestion.save_repair(ws, result.model_dump_json())
        return result

    result.application_state = APPLICATION_APPLIED
    result.status = REPAIR_APPLIED
    result.reasons.append(
        "Recovered an interrupted repair application from the transaction "
        f"journal: {len(replaced)} file(s) already replaced, "
        f"{len(completed)} file(s) completed now; final validation re-run."
    )
    return _finalize_applied_repair(ws, project_id, result, source_root)


def _a_final_outcome(result: RepairResult, final_exec) -> tuple[str, str]:
    """Strategy-A final-validation rule (unchanged shipped semantics).

    Same justified acceptance boundary as candidate validation: the target-
    linked behavioural failure must now pass and no previously-passing test
    may regress. Unrelated pre-existing failures (e.g. generated scaffold
    placeholders) present at baseline are tolerated.
    """
    final_statuses = _parse_test_statuses(final_exec)
    baseline = dict(result.baseline_statuses)
    target_tests = set(result.target_test_functions)
    run_unusable = final_exec.overall_status in (STATUS_TIMEOUT, STATUS_ERROR)
    resolved = _has_target_transition(baseline, final_statuses, target_tests)
    regressions = _find_regressions(baseline, final_statuses)

    if run_unusable:
        return FINAL_VALIDATION_FAILED, (
            f"Final validation could not be verified (overall={final_exec.overall_status}); "
            "repair applied but validation fails closed."
        )
    if not resolved and regressions:
        return FINAL_VALIDATION_FAILED, (
            f"Final validation failed: target behavioural failure(s) not resolved and "
            f"{len(regressions)} regression(s) in previously-passing tests: "
            f"{', '.join(regressions)}."
        )
    if not resolved:
        return FINAL_VALIDATION_FAILED, (
            "Final validation failed: the repaired target's behavioural test(s) "
            "did not transition from failing to passing against the applied source."
        )
    if regressions:
        return FINAL_VALIDATION_FAILED, (
            f"Final validation failed: {len(regressions)} regression(s) in "
            f"previously-passing tests: {', '.join(regressions)}."
        )
    pre_existing = sum(
        1 for test, st in baseline.items()
        if st != STATUS_PASSED and final_statuses.get(test) != STATUS_PASSED
    )
    return FINAL_VALIDATION_PASSED, (
        "Final validation passed against applied source: target behavioural "
        f"failure resolved and no regressions introduced "
        f"({pre_existing} pre-existing failure(s) tolerated)."
    )


def _trusted_final_outcome(
    result: RepairResult, final_exec, ws: Path, project_id: str,
) -> tuple[str, str] | None:
    """Final validation under the recorded trusted-c-1 policy (§4.3).

    Used only for results whose validation issued file-scoped C metadata with
    an accepting decision. Recorded generated-test diagnostics are tolerated
    (acceptance criterion 8); trusted regressions and unverifiable evidence
    fail closed — returning ``None`` hands the decision back to Strategy A
    semantics, which is never weaker.
    """
    baseline = {
        (e.tests_rel_path, e.test_function): e.status
        for e in result.file_scoped_baseline
    }
    target_keys = {
        (r.tests_rel_path, r.test_function) for r in result.file_scoped_targets
    }
    if not baseline or not target_keys:
        return None
    final_statuses = _parse_file_scoped_statuses(final_exec)
    if not final_statuses:
        return None
    if final_exec.overall_status in (STATUS_TIMEOUT, STATUS_ERROR):
        return FINAL_VALIDATION_FAILED, (
            f"Final validation could not be verified (overall={final_exec.overall_status}); "
            "repair applied but validation fails closed."
        )
    provenance, binding = load_bound_file_scoped_provenance(ws, project_id, final_exec)
    if not provenance.records_complete or not binding.complete:
        return None  # unverifiable C evidence -> Strategy A semantics
    resolved = any(
        baseline.get(key) != STATUS_PASSED
        and final_statuses.get(key) == STATUS_PASSED
        for key in target_keys
    )
    recorded = {(d.tests_rel_path, d.test_function) for d in result.diagnostics}
    regressions: list[str] = []
    for path, func in sorted(_file_scoped_regression_keys(baseline, final_statuses)):
        trust = _provenance_trust(provenance.by_path.get(path, "unknown_legacy"))
        if trust == "generated" and (path, func) in recorded:
            continue  # recorded diagnostic: tolerated under the recorded policy
        regressions.append(f"{path}::{func}")
    if not resolved and regressions:
        return FINAL_VALIDATION_FAILED, (
            f"Final validation failed under the trusted policy: target behavioural "
            f"failure(s) not resolved and {len(regressions)} regression(s): "
            f"{', '.join(regressions)}."
        )
    if not resolved:
        return FINAL_VALIDATION_FAILED, (
            "Final validation failed under the trusted policy: the repaired "
            "target's behavioural test(s) did not transition from failing to "
            "passing against the applied source."
        )
    if regressions:
        return FINAL_VALIDATION_FAILED, (
            f"Final validation failed under the trusted policy: {len(regressions)} "
            f"regression(s) in previously-passing tests: {', '.join(regressions)}."
        )
    return FINAL_VALIDATION_PASSED, (
        "Final validation passed under the recorded trusted policy: target "
        "behavioural failure resolved; recorded generated-test diagnostics "
        "tolerated; no trusted regressions introduced."
    )


def settled_acknowledged_diagnostics(
    workspace: Path, project_id: str, repair_artifact: dict | None,
) -> set[str]:
    """Bare failing names settled by a valid, acknowledged trusted decision.

    Used by post-approval pipeline routing so an acknowledged generated-test
    diagnostic cannot open another repair round, while every genuine failure
    stays actionable. A name is settled only when all of the following hold
    on the persisted evidence; anything missing, stale, corrupt, ambiguous,
    or mismatched yields an empty set (fail closed):

    - the artifact records ``trusted-c-1`` with an accepting decision, was
      applied, and its acknowledgement record is consistent (row 30 needs an
      acknowledgement bound to the recomputed validation digest);
    - final validation passed under that recorded policy and persisted its
      execution result;
    - the failing row matches the diagnostic by file-scoped identity, the
      file's validated provenance is ``generated``, and the run's host-side
      content binding verifies;
    - no OTHER failing file-scoped row shares that bare test name, so a
      user-authored (or colliding) failure is never suppressed.

    Returned names are mapped to the routing layer's shape (class prefix
    dropped, parametrized suffix preserved) only after every file-scoped
    check above has passed, so the pipeline subtraction stays exact-identity.
    """
    from app.models.execution import TestExecutionResult
    from app.models.repair import (
        ACK_ACKNOWLEDGED,
        APPLICATION_APPLIED,
        FINAL_VALIDATION_PASSED,
        TRUSTED_POLICY_VERSION,
        RepairResult,
    )

    try:
        result = RepairResult.model_validate(repair_artifact)
    except Exception:
        return set()
    if (
        result.policy_version != TRUSTED_POLICY_VERSION
        or result.trusted_decision
        not in (TRUSTED_DECISION_ACCEPT, TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS)
        or result.application_state != APPLICATION_APPLIED
        or result.final_validation.status != FINAL_VALIDATION_PASSED
        or not result.diagnostics
    ):
        return set()
    try:
        _ack_record_is_consistent(result)
        if (
            result.ack_state != ACK_ACKNOWLEDGED
            or not result.acknowledged_digest
            or result.acknowledged_digest != result.required_digest
            or compute_validation_digest(result) != result.acknowledged_digest
        ):
            return set()
        final_exec = TestExecutionResult.model_validate(
            result.final_validation.execution_result
        )
        statuses = _parse_file_scoped_statuses(final_exec)
        if not statuses:
            return set()
        provenance, binding = load_bound_file_scoped_provenance(
            workspace, project_id, final_exec,
        )
        if not provenance.records_complete or not binding.complete:
            return set()
    except Exception:
        return set()

    failing = {
        (path, func)
        for (path, func), status in statuses.items()
        if status in (STATUS_FAILED, STATUS_ERROR)
    }
    covered: set[tuple[str, str]] = set()
    for diagnostic in result.diagnostics:
        key = (diagnostic.tests_rel_path, diagnostic.test_function)
        if key not in failing:
            continue
        if _provenance_trust(
            provenance.by_path.get(key[0], "unknown_legacy")
        ) != "generated":
            continue
        if key[0] not in binding.verified:
            continue
        covered.add(key)
    if not covered:
        return set()

    covered_names = {_settlement_route_name(func) for _path, func in covered}
    covered_bases = {name.split("[", 1)[0] for name in covered_names}
    conflicting: set[str] = set()
    for _path, func in failing - covered:
        name = _settlement_route_name(func)
        if name in covered_names or name.split("[", 1)[0] in covered_bases:
            conflicting.add(name.split("[", 1)[0])
    return {
        name for name in covered_names
        if name.split("[", 1)[0] not in conflicting
    }


def _settlement_route_name(test_function: str) -> str:
    """Map a file-scoped function key to the routing layer's bare-name shape.

    Pipeline routing identifies final-validation failures by the stdout parser
    (``_parse_test_statuses``), which drops the pytest class prefix but keeps
    any parametrized suffix. Settlement keys are file-scoped and class
    normalized (``Class::func`` / ``func[param]``); the returned name is used
    only for the routing subtraction AFTER the file-scoped identity,
    provenance, binding, and collision checks above have already passed.
    """
    return test_function.rsplit("::", 1)[-1]


def _finalize_applied_repair(
    ws: Path,
    project_id: str,
    result: RepairResult,
    source_root: Path,
) -> RepairResult:
    """Run final validation against the patched source, persist the outcome,
    and only then remove the transaction journal.

    The journal is deleted strictly AFTER each durable save: if persistence
    fails the journal remains on disk, keeping the interrupted transaction
    recoverable for a later attempt.
    """
    from app.services import project_ingestion as ingestion

    generated_test_dir = Path(ws) / project_id / "generated_tests"
    from app.execution.runner import execute_tests

    try:
        final_exec = execute_tests(generated_test_dir, project_id, source_root=source_root)
    except Exception as exc:  # application already persisted; never lose applied state
        result.final_validation = FinalValidation(
            status=FINAL_VALIDATION_UNAVAILABLE,
            reason=f"Final validation could not run: {exc}.",
        )
        result.reasons.append(f"Candidate applied but final validation could not run: {exc}")
        ingestion.save_repair(ws, result.model_dump_json())
        ingestion.delete_repair_transaction(ws, project_id)
        return result

    if final_exec.overall_status == STATUS_UNAVAILABLE:
        result.final_validation = FinalValidation(
            status=FINAL_VALIDATION_UNAVAILABLE,
            execution_result=final_exec.model_dump(),
            reason="Docker unavailable; final validation could not run.",
        )
        result.reasons.append("Candidate applied but final validation is unavailable.")
    elif not result.baseline_statuses:
        # Legacy/migration repair result with no persisted acceptance baseline:
        # the strict all-suite-pass gate is the only verifiable boundary.
        if (
            final_exec.overall_status == STATUS_PASSED
            and final_exec.summary.failed == 0
            and final_exec.summary.errors == 0
        ):
            result.final_validation = FinalValidation(
                status=FINAL_VALIDATION_PASSED,
                execution_result=final_exec.model_dump(),
                reason="Final validation passed against applied source.",
            )
            result.reasons.append("Candidate applied and final validation passed.")
        else:
            result.final_validation = FinalValidation(
                status=FINAL_VALIDATION_FAILED,
                execution_result=final_exec.model_dump(),
                reason=(
                    f"Final validation failed: overall={final_exec.overall_status}, "
                    f"failed={final_exec.summary.failed}, errors={final_exec.summary.errors}."
                ),
            )
            result.reasons.append("Candidate applied but final validation failed.")
    else:
        trusted_outcome = None
        if (
            result.policy_version == TRUSTED_POLICY_VERSION
            and result.trusted_decision in (
                TRUSTED_DECISION_ACCEPT, TRUSTED_DECISION_ACCEPT_WITH_DIAGNOSTICS,
            )
        ):
            trusted_outcome = _trusted_final_outcome(
                result, final_exec, ws, project_id,
            )
        if trusted_outcome is not None:
            status, reason = trusted_outcome
        else:
            status, reason = _a_final_outcome(result, final_exec)

        result.final_validation = FinalValidation(
            status=status,
            execution_result=final_exec.model_dump(),
            reason=reason,
        )
        result.reasons.append(
            "Candidate applied and final validation "
            f"{'passed' if status == FINAL_VALIDATION_PASSED else 'failed'}."
        )

    ingestion.save_repair(ws, result.model_dump_json())
    ingestion.delete_repair_transaction(ws, project_id)
    return result


def approve_repair(
    project_id: str,
    workspace: Path | None = None,
) -> RepairResult:
    """Explicit human approval: apply the validated candidate to original source.

    Applies ONLY the exact validated patch after verifying candidate state,
    application state, source existence/containment, and that the original
    source content still matches the candidate's expected ``before``. Refuses
    to overwrite newer user changes. Runs final validation afterwards.

    Crash-safe: the application writes a durable transaction journal after
    staging and before the first replacement. If a previous approval was
    interrupted, this call first reconciles the journal — completing the
    verified remainder or failing closed with the conflicting files named.
    An already-applied source whose final validation was interrupted only
    re-runs final validation; the patch is never applied twice.

    Serialized on the same reentrant per-project lock the pipeline uses
    (``pipeline._project_lock``): concurrent approvals for one project
    serialize, exactly one applies, and the persisted record can never
    contradict the applied source.
    """
    from app.services import pipeline as pipeline_service

    with pipeline_service._project_lock(project_id):
        return _approve_repair_unlocked(project_id, workspace)


def _approve_repair_unlocked(
    project_id: str,
    workspace: Path | None = None,
) -> RepairResult:
    from app.services import project_ingestion as ingestion

    ws = workspace if workspace is not None else config.WORKSPACE_DIR
    meta = ingestion.read_meta(ws, project_id)
    result = _read_latest_repair(ws, project_id)
    source_root = (
        Path(meta.source_path) if meta.origin == "path"
        else ingestion.source_dir(ws, project_id)
    )

    # --- Recovery 1: an interrupted transaction journal takes precedence ---
    # Inspected BEFORE the stale-candidate rejection below, so a crashed
    # multi-file replacement is reconciled (or explicitly refused) instead of
    # being mislabeled as a third-party source change.
    try:
        tx_raw = ingestion.read_repair_transaction(ws, project_id)
    except OSError as exc:
        raise RepairEvidenceCorruptError(
            f"Repair transaction journal cannot be read: {exc}"
        ) from exc
    if tx_raw is not None:
        transaction = _parse_repair_transaction(tx_raw, project_id)
        return _recover_from_transaction(
            ws, project_id, result, source_root, transaction
        )

    # --- Recovery 2: interrupted final validation (never re-applies) ---
    if (
        result.application_state == APPLICATION_APPLIED
        and result.final_validation.status
        in (FINAL_VALIDATION_NOT_RUN, FINAL_VALIDATION_UNAVAILABLE)
    ):
        result.status = REPAIR_APPLIED
        result.approval_state = APPROVAL_APPROVED
        result.reasons.append(
            "Source is already applied from an interrupted (or unavailable) "
            "final validation; re-running final validation without re-applying "
            "the patch."
        )
        return _finalize_applied_repair(ws, project_id, result, source_root)

    # --- Checks 1 & 6: a validated candidate exists and is not superseded ---
    if result.status != REPAIR_VALIDATED_PENDING_APPROVAL or result.selected_candidate is None:
        result.status = REPAIR_REJECTED
        result.approval_state = APPROVAL_REJECTED
        result.reasons.append("No valid candidate pending approval; approval rejected.")
        ingestion.save_repair(ws, result.model_dump_json())
        return result

    candidate = result.selected_candidate

    # --- Check 2: candidate has not already been applied ---
    if result.application_state == APPLICATION_APPLIED:
        result.status = REPAIR_REJECTED
        result.approval_state = APPROVAL_REJECTED
        result.reasons.append("Candidate has already been applied; approval rejected.")
        ingestion.save_repair(ws, result.model_dump_json())
        return result

    # --- Check 2b: acknowledgement gate (Design 02 §2.4 step 6) ---
    # Placed after the recovery branches and the candidate/applied checks and
    # before source verification/apply. Legacy and Strategy-A results are
    # ``not_required`` and take the unchanged path; the digest is always
    # recomputed from the persisted result, never trusted from a client.
    _assert_approval_acknowledged(result)

    # --- Checks 3 & 4: original source still exists, still contained ---
    # A validated batch applies atomically: every member is verified against
    # current source BEFORE any write, then all patches land in one write per
    # touched file. Any single mismatch rejects the whole batch.
    to_apply = list(result.selected_batch) or [candidate]
    verified: list[tuple] = []
    for member in to_apply:
        member_file = _resolve_source_file(source_root, member.file_path)
        if member_file is None:
            result.status = REPAIR_REJECTED
            result.approval_state = APPROVAL_REJECTED
            result.reasons.append(
                "Original source file missing or escapes the project source root; approval rejected."
            )
            ingestion.save_repair(ws, result.model_dump_json())
            return result
        member_no = _parse_line_no(member.source_location)
        if member_no is None:
            result.status = REPAIR_REJECTED
            result.approval_state = APPROVAL_REJECTED
            result.reasons.append("Candidate source location is malformed; approval rejected.")
            ingestion.save_repair(ws, result.model_dump_json())
            return result
        try:
            member_lines = member_file.read_text(encoding="utf-8").split("\n")
        except OSError as exc:
            result.status = REPAIR_REJECTED
            result.approval_state = APPROVAL_REJECTED
            result.reasons.append(f"Could not read original source for approval: {exc}")
            ingestion.save_repair(ws, result.model_dump_json())
            return result
        if member_no > len(member_lines) or member_lines[member_no - 1].strip() != member.before.strip():
            result.status = REPAIR_REJECTED
            result.approval_state = APPROVAL_REJECTED
            result.reasons.append(_APPROVAL_REJECTED_SOURCE_CHANGED)
            ingestion.save_repair(ws, result.model_dump_json())
            return result
        verified.append((member, member_file))

    # --- Apply exactly the validated patch set ---
    # Every patched file's new content is built in memory and ALL .tmp
    # siblings are staged BEFORE the first replace: a failure while staging
    # leaves the original source completely untouched. Only when every file
    # staged successfully does the atomic replace pass run. A failure during
    # the replace pass is reported as an explicit PARTIAL application naming
    # the already-replaced files — it is never silently claimed as applied.
    result.status = REPAIR_APPROVED
    result.approval_state = APPROVAL_APPROVED
    staged: list[tuple[Path, Path]] = []
    replaced: list[str] = []
    try:
        by_file: dict[str, str] = {}
        originals: dict[str, str] = {}
        journal_rel: dict[str, str] = {}
        journal_ids: dict[str, list[str]] = {}
        for member, member_file in verified:
            key = str(member_file)
            if key not in by_file:
                by_file[key] = member_file.read_text(encoding="utf-8")
                originals[key] = by_file[key]
                journal_rel[key] = member.file_path
                journal_ids[key] = []
            updated, ok = _apply_candidate_to_text(by_file[key], member)
            if not ok:
                raise RuntimeError(
                    f"candidate {member.candidate_id} 'before' no longer matches the source line")
            by_file[key] = updated
            journal_ids[key].append(member.candidate_id)
        for key, text in by_file.items():
            path = Path(key)
            staged.append((_stage_write(path, text), path))
        # Durable transaction journal: written only after EVERY file staged
        # successfully and BEFORE the first replace, so a crash from here on
        # leaves a complete reconciliation record on disk.
        transaction = RepairTransaction(
            project_id=project_id,
            candidate_ids=[m.candidate_id for m, _ in verified],
            files=[
                RepairTransactionFile(
                    rel_path=journal_rel[key],
                    original_content=originals[key],
                    replacement_content=text,
                    candidate_ids=list(journal_ids[key]),
                )
                for key, text in by_file.items()
            ],
            created_at=_now(),
        )
        ingestion.save_repair_transaction(ws, transaction.model_dump_json())
        for tmp, path in staged:
            _commit_write(tmp, path)
            replaced.append(str(path))
    except Exception as exc:  # never corrupt the source
        for tmp, _ in staged:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        result.status = REPAIR_FAILED
        result.approval_state = APPROVAL_REJECTED
        if replaced:
            not_replaced = [str(p) for _, p in staged if str(p) not in replaced]
            result.reasons.append(
                "Patch application failed PARTIALLY: the validated patch "
                f"reached some files. Already replaced: {replaced}. "
                f"Not replaced: {not_replaced}. Error: {exc}"
            )
        else:
            result.reasons.append(f"Could not apply the validated patch: {exc}")
        ingestion.save_repair(ws, result.model_dump_json())
        return result

    result.application_state = APPLICATION_APPLIED
    result.status = REPAIR_APPLIED

    # --- Final validation against the patched original source ---
    return _finalize_applied_repair(ws, project_id, result, source_root)