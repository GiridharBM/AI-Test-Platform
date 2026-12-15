"""P4 file-scoped status parser tests.

The parser consumes the runner's structured ``file_results`` only. Keys are
``(tests_rel_path, test_function)`` so equal function names in different files
never collide. Malformed or incomplete evidence is omitted, never guessed.
"""

import json

from app.models.execution import (
    TestExecutionResult as ExecutionResult,
    TestFileResult as FileResult,
    TestFunctionResult as FunctionResult,
)
from app.services.repair import (
    _parse_file_scoped_statuses,
    _parse_test_statuses,
)


def _row(test_function, status):
    return FunctionResult(test_function=test_function, status=status)


def _file(file_path, rows=(), status="failed"):
    return FileResult(
        file_path=file_path,
        status=status,
        test_functions=[_row(name, state) for name, state in rows],
    )


def _exec(file_results=(), stdout=""):
    return ExecutionResult(
        project_id="p",
        stdout=stdout,
        file_results=list(file_results),
    )


def test_duplicate_function_names_in_different_files_stay_distinct():
    exec_result = _exec(
        [
            _file("test_ai_calc.py", [("test_dup", "failed")]),
            _file("user_test_calc.py", [("test_dup", "passed")]),
        ],
        stdout=(
            "test_ai_calc.py::test_dup FAILED\n"
            "user_test_calc.py::test_dup PASSED\n"
        ),
    )

    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_ai_calc.py", "test_dup"): "failed",
        ("user_test_calc.py", "test_dup"): "passed",
    }
    # Strategy A's bare-name view still collapses the names, as before.
    assert _parse_test_statuses(exec_result) == {"test_dup": "failed"}


def test_class_nodeids_normalize_to_file_and_class_function():
    exec_result = _exec([
        _file("test_calc.py", [("TestCalc::test_add", "passed")]),
        _file("pkg/test_math.py::TestMath", [("test_add", "failed")]),
        _file("test_other.py", [("test_other.py::TestOther::test_x", "passed")]),
        _file("test_dup.py::TestDup", [("TestDup::test_y", "skipped")]),
    ])

    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_calc.py", "TestCalc::test_add"): "passed",
        ("pkg/test_math.py", "TestMath::test_add"): "failed",
        ("test_other.py", "TestOther::test_x"): "passed",
        ("test_dup.py", "TestDup::test_y"): "skipped",
    }


def test_runner_class_rows_feed_the_file_scoped_parser_end_to_end():
    from app.execution.runner import _parse_test_functions

    per_file = _parse_test_functions(
        "test_calc.py::TestCalc::test_add PASSED\n"
        "test_calc.py::TestCalc::test_add[1] FAILED\n"
        "sub/test_math.py::test_mul SKIPPED\n"
    )
    exec_result = ExecutionResult(
        project_id="p",
        file_results=[
            FileResult(file_path=path, status="failed", test_functions=rows)
            for path, rows in per_file.items()
        ],
    )

    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_calc.py", "TestCalc::test_add"): "passed",
        ("test_calc.py", "TestCalc::test_add[1]"): "failed",
        ("sub/test_math.py", "test_mul"): "skipped",
    }


def test_parametrized_suffixes_are_preserved_verbatim():
    exec_result = _exec([
        _file("test_calc.py", [
            ("test_add", "passed"),
            ("test_add[1]", "failed"),
            ("test_add[case-2]", "skipped"),
            ("test_add[a b]", "error"),
            ("TestCalc::test_add[x-y]", "passed"),
        ]),
    ])

    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_calc.py", "test_add"): "passed",
        ("test_calc.py", "test_add[1]"): "failed",
        ("test_calc.py", "test_add[case-2]"): "skipped",
        ("test_calc.py", "test_add[a b]"): "error",
        ("test_calc.py", "TestCalc::test_add[x-y]"): "passed",
    }


def test_posix_paths_normalized_and_unsafe_paths_omitted():
    exec_result = _exec([
        _file("./sub\\test_calc.py", [("test_a", "passed")]),
        _file("a//b/./test_calc.py", [("test_norm", "passed")]),
        _file("", [("test_empty", "failed")]),
        _file("::TestMissing", [("test_no_file", "failed")]),
        _file("/abs/test_calc.py", [("test_abs", "failed")]),
        _file("../test_calc.py", [("test_traversal", "failed")]),
        _file("C:\\work\\test_calc.py", [("test_drive", "failed")]),
    ])

    assert _parse_file_scoped_statuses(exec_result) == {
        ("sub/test_calc.py", "test_a"): "passed",
        ("a/b/test_calc.py", "test_norm"): "passed",
    }


def test_missing_test_file_identity_is_not_recovered_from_stdout():
    exec_result = _exec(
        [_file("", [("test_a", "failed")])],
        stdout="test_a.py::test_a FAILED\n",
    )
    assert _parse_file_scoped_statuses(exec_result) == {}


def test_mismatched_full_nodeid_is_ambiguous_and_omitted():
    exec_result = _exec([
        _file("test_a.py", [("test_b.py::test_x", "failed")]),
        _file("test_a.py", [("test_x", "passed")]),
    ])
    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_a.py", "test_x"): "passed",
    }


def test_malformed_rows_are_omitted_without_synthesis():
    rows = [
        FunctionResult(test_function="", status="failed"),
        FunctionResult(test_function="   ", status="passed"),
        FunctionResult(test_function="test_ok", status="passed"),
        FunctionResult(test_function="test_unknown", status="FAILED?"),
        FunctionResult(test_function="test_upper", status="PASSED"),
        FunctionResult(test_function="test_space", status=" failed "),
        FunctionResult.model_construct(test_function="test_none_status", status=None),
        FunctionResult.model_construct(test_function=None, status="failed"),
    ]
    file_result = FileResult.model_construct(
        file_path="test_calc.py", status="failed", test_functions=rows,
    )
    exec_result = ExecutionResult.model_construct(
        project_id="p", file_results=[file_result],
    )

    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_calc.py", "test_ok"): "passed",
        ("test_calc.py", "test_upper"): "passed",
        ("test_calc.py", "test_space"): "failed",
    }


def test_malformed_file_results_are_ignored_safely():
    assert _parse_file_scoped_statuses(None) == {}
    assert _parse_file_scoped_statuses(
        ExecutionResult.model_construct(project_id="p", file_results=None)
    ) == {}
    assert _parse_file_scoped_statuses(
        ExecutionResult.model_construct(project_id="p", file_results="bad")
    ) == {}
    assert _parse_file_scoped_statuses(
        ExecutionResult.model_construct(project_id="p", file_results=[None])
    ) == {}
    assert _parse_file_scoped_statuses(
        ExecutionResult.model_construct(
            project_id="p",
            file_results=[
                FileResult.model_construct(
                    file_path="test_calc.py", status="failed", test_functions=None,
                )
            ],
        )
    ) == {}


def test_incomplete_evidence_yields_no_synthesized_keys():
    assert _parse_file_scoped_statuses(_exec([])) == {}
    assert _parse_file_scoped_statuses(
        _exec([_file("test_calc.py", [], status="error")])
    ) == {}
    assert _parse_file_scoped_statuses(
        _exec([_file("test_calc.py", [], status="failed")])
    ) == {}
    assert _parse_file_scoped_statuses(
        _exec([], stdout="test_calc.py::test_x FAILED\n")
    ) == {}


def test_duplicate_keys_keep_the_worst_status():
    exec_result = _exec([
        _file("test_calc.py", [
            ("test_a", "passed"),
            ("test_b", "passed"),
            ("test_c", "skipped"),
        ]),
        _file("test_calc.py", [
            ("test_a", "failed"),
            ("test_b", "skipped"),
            ("test_c", "error"),
        ]),
        _file("./test_calc.py", [("test_a", "passed")]),
    ])

    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_calc.py", "test_a"): "failed",
        ("test_calc.py", "test_b"): "skipped",
        ("test_calc.py", "test_c"): "error",
    }


def test_legacy_execution_artifacts_remain_readable_and_yield_no_rows():
    legacy = ExecutionResult.model_validate_json(
        json.dumps({"project_id": "p", "overall_status": "failed"})
    )
    assert legacy.file_results == []
    assert _parse_file_scoped_statuses(legacy) == {}

    legacy_file = ExecutionResult.model_validate_json(json.dumps({
        "project_id": "p",
        "overall_status": "failed",
        "file_results": [{"file_path": "test_calc.py", "status": "failed"}],
    }))
    assert legacy_file.file_results[0].test_functions == []
    assert _parse_file_scoped_statuses(legacy_file) == {}


def test_bare_name_parser_remains_the_strategy_a_view():
    exec_result = _exec(
        [
            _file("test_a.py", [("TestClass::test_x", "passed")]),
            _file("test_b.py", [("test_y", "passed")]),
        ],
        stdout=(
            "test_a.py::TestClass::test_x PASSED\n"
            "test_b.py::test_y FAILED\n"
        ),
    )

    assert _parse_test_statuses(exec_result) == {
        "test_x": "passed",
        "test_y": "failed",
    }
    assert _parse_file_scoped_statuses(exec_result) == {
        ("test_a.py", "TestClass::test_x"): "passed",
        ("test_b.py", "test_y"): "passed",
    }
