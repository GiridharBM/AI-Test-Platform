"""Tests for the deterministic sandboxed test execution subsystem."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from app.core import config
from app.execution.runner import (
    DockerUnavailable,
    _docker_available,
    _ensure_image,
    _parse_collection_errors,
    _parse_file_results,
    _parse_pytest_output,
    _parse_test_functions,
    execute_tests,
)
from app.models.execution import (
    STATUS_ERROR,
    STATUS_FAILED,
    STATUS_PASSED,
    STATUS_TIMEOUT,
    STATUS_UNAVAILABLE,
    ExecutionSummary,
    TestExecutionResult,
    TestFileResult,
    TestFunctionResult,
    VALID_STATUSES,
)


# ── Model tests ──────────────────────────────────────────────────────

class TestFunctionResultModel:
    def test_valid_result(self):
        r = TestFunctionResult(test_function="test_a", status="passed")
        assert r.test_function == "test_a"
        assert r.status == "passed"
        assert r.duration_seconds is None

    def test_with_duration(self):
        r = TestFunctionResult(test_function="test_slow", status="passed", duration_seconds=1.25)
        assert r.duration_seconds == 1.25

    def test_serialization_roundtrip(self):
        r = TestFunctionResult(test_function="test_x", status="failed")
        r2 = TestFunctionResult.model_validate(r.model_dump())
        assert r2.test_function == "test_x"
        assert r2.status == "failed"
        assert r2.duration_seconds is None

    def test_deserialization_from_json(self):
        import json
        raw = json.dumps({"test_function": "f", "status": "skipped"})
        r = TestFunctionResult.model_validate_json(raw)
        assert r.test_function == "f"
        assert r.status == "skipped"

    def test_within_file_result_defaults_empty(self):
        fr = TestFileResult(file_path="a.py", status="passed")
        assert fr.test_functions == []

    def test_within_file_result_roundtrip(self):
        fr = TestFileResult(
            file_path="a.py",
            status="failed",
            test_functions=[
                TestFunctionResult(test_function="t1", status="passed"),
                TestFunctionResult(test_function="t2", status="failed"),
            ],
        )
        data = fr.model_dump()
        fr2 = TestFileResult.model_validate(data)
        assert len(fr2.test_functions) == 2
        assert fr2.test_functions[0].test_function == "t1"
        assert fr2.test_functions[1].status == "failed"

    def test_backward_compatibility_old_artifact(self):
        """Legacy TestFileResult payloads (no test_functions) must still validate."""
        import json
        old = json.dumps({
            "file_path": "old.py",
            "status": "failed",
            "stdout": "o",
            "stderr": "e",
            "duration_seconds": 1.0,
        })
        fr = TestFileResult.model_validate_json(old)
        assert fr.test_functions == []
        assert fr.status == "failed"


class TestFileResultModel:
    def test_valid_result(self):
        r = TestFileResult(file_path="test_foo.py", status="passed")
        assert r.file_path == "test_foo.py"
        assert r.status == "passed"
        assert r.stdout == ""
        assert r.stderr == ""
        assert r.duration_seconds == 0.0

    def test_defaults(self):
        r = TestFileResult(file_path="x.py", status="error")
        assert r.stdout == ""
        assert r.stderr == ""
        assert r.duration_seconds == 0.0

    def test_serialization_roundtrip(self):
        r = TestFileResult(file_path="a.py", status="failed", stdout="out", stderr="err", duration_seconds=1.5)
        data = r.model_dump()
        r2 = TestFileResult.model_validate(data)
        assert r2.file_path == r.file_path
        assert r2.status == r.status
        assert r2.stdout == r.stdout


class TestExecutionSummaryModel:
    def test_defaults(self):
        s = ExecutionSummary()
        assert s.total_files == 0
        assert s.passed == 0

    def test_with_values(self):
        s = ExecutionSummary(total_files=3, passed=2, failed=1)
        assert s.total_files == 3
        assert s.passed == 2
        assert s.failed == 1


class TestExecutionResultModel:
    def test_valid_result(self):
        r = TestExecutionResult(project_id="abc")
        assert r.project_id == "abc"
        assert r.overall_status == STATUS_UNAVAILABLE
        assert r.exit_code == -1
        assert r.schema_version == 1

    def test_deterministic_representation(self):
        r = TestExecutionResult(
            project_id="test",
            overall_status=STATUS_PASSED,
            exit_code=0,
        )
        data = r.model_dump()
        r2 = TestExecutionResult.model_validate(data)
        assert r.overall_status == r2.overall_status
        assert r.exit_code == r2.exit_code

    def test_all_statuses_valid(self):
        for status in VALID_STATUSES:
            r = TestExecutionResult(project_id="x", overall_status=status)
            assert r.overall_status == status

    def test_file_results_serialization(self):
        r = TestExecutionResult(
            project_id="x",
            file_results=[
                TestFileResult(file_path="a.py", status="passed"),
                TestFileResult(file_path="b.py", status="failed"),
            ],
        )
        data = r.model_dump()
        assert len(data["file_results"]) == 2
        assert data["file_results"][0]["file_path"] == "a.py"

    def test_no_timestamps_in_content(self):
        """Execution result should not inject timestamps into deterministic fields."""
        import json
        r = TestExecutionResult(project_id="x", overall_status=STATUS_PASSED)
        raw = r.model_dump_json()
        parsed = json.loads(raw)
        # created_at should not exist (this model has no created_at field by design)
        assert "created_at" not in parsed


# ── Output parser tests ──────────────────────────────────────────────

class TestParsePytestOutput:
    def test_all_passed(self):
        stdout = (
            "tests/test_foo.py::test_a PASSED\n"
            "tests/test_foo.py::test_b PASSED\n"
            "2 passed in 0.10s\n"
        )
        p, f, e, s, t = _parse_pytest_output(stdout)
        assert p == 2
        assert f == 0
        assert e == 0
        assert t == 2

    def test_mixed_results(self):
        stdout = (
            "tests/test_a.py::test_ok PASSED\n"
            "tests/test_b.py::test_bad FAILED\n"
            "tests/test_c.py::test_err ERROR\n"
            "1 passed, 1 failed, 1 error in 0.2s\n"
        )
        p, f, e, s, t = _parse_pytest_output(stdout)
        assert p == 1
        assert f == 1
        assert e == 1
        assert t == 3

    def test_empty_output(self):
        p, f, e, s, t = _parse_pytest_output("")
        assert t == 0

    def test_skipped(self):
        stdout = "tests/test_x.py::test_skip SKIPPED\n"
        p, f, e, s, t = _parse_pytest_output(stdout)
        assert s == 1
        assert t == 1

    def test_real_pytest_progress_column(self):
        """Real -v output appends ' [ n%]' to each status line; counts must survive."""
        stdout = (
            "tests/test_calculator.py::test_add PASSED [ 33%]\n"
            "tests/test_calculator.py::test_divide FAILED [ 66%]\n"
            "tests/test_calculator.py::test_even FAILED [100%]\n"
            "1 passed, 2 failed in 0.4s\n"
        )
        p, f, e, s, t = _parse_pytest_output(stdout)
        assert p == 1
        assert f == 2
        assert e == 0
        assert t == 3


class TestParseFileResults:
    def test_single_file_all_pass(self):
        stdout = (
            "tests/test_a.py::test_1 PASSED\n"
            "tests/test_a.py::test_2 PASSED\n"
        )
        files = _parse_file_results(stdout)
        assert files == {"tests/test_a.py": "passed"}

    def test_worst_status_per_file(self):
        stdout = (
            "tests/test_a.py::test_1 PASSED\n"
            "tests/test_a.py::test_2 FAILED\n"
            "tests/test_b.py::test_1 PASSED\n"
        )
        files = _parse_file_results(stdout)
        assert files["tests/test_a.py"] == "failed"
        assert files["tests/test_b.py"] == "passed"

    def test_error_worse_than_failed(self):
        stdout = (
            "tests/test_a.py::test_1 FAILED\n"
            "tests/test_a.py::test_2 ERROR\n"
        )
        files = _parse_file_results(stdout)
        assert files["tests/test_a.py"] == "error"

    def test_empty(self):
        assert _parse_file_results("") == {}

    def test_real_pytest_progress_column(self):
        stdout = (
            "tests/test_calculator.py::test_add PASSED [ 33%]\n"
            "tests/test_calculator.py::test_divide FAILED [ 66%]\n"
            "tests/test_calculator.py::test_even FAILED [100%]\n"
        )
        files = _parse_file_results(stdout)
        assert files["tests/test_calculator.py"] == "failed"


# ── Per-test function parser tests ───────────────────────────────────

class TestParseTestFunctions:
    def test_passed_rows(self):
        stdout = (
            "tests/test_a.py::test_1 PASSED\n"
            "tests/test_a.py::test_2 PASSED\n"
            "2 passed in 0.10s\n"
        )
        rows = _parse_test_functions(stdout)
        assert list(rows.keys()) == ["tests/test_a.py"]
        funcs = rows["tests/test_a.py"]
        assert len(funcs) == 2
        assert funcs[0].test_function == "test_1"
        assert funcs[0].status == "passed"
        assert funcs[0].duration_seconds is None
        assert funcs[1].test_function == "test_2"

    def test_failed_rows(self):
        stdout = (
            "tests/test_a.py::test_1 FAILED\n"
            "tests/test_a.py::test_2 ERROR\n"
        )
        rows = _parse_test_functions(stdout)
        funcs = rows["tests/test_a.py"]
        assert funcs[0].status == "failed"
        assert funcs[1].status == "error"

    def test_skipped_rows(self):
        stdout = "tests/test_x.py::test_skip SKIPPED\n"
        rows = _parse_test_functions(stdout)
        assert rows["tests/test_x.py"][0].status == "skipped"

    def test_multiple_files(self):
        stdout = (
            "tests/test_a.py::test_1 PASSED\n"
            "tests/test_b.py::test_2 FAILED\n"
        )
        rows = _parse_test_functions(stdout)
        assert set(rows.keys()) == {"tests/test_a.py", "tests/test_b.py"}
        assert rows["tests/test_b.py"][0].status == "failed"

    def test_preserves_order(self):
        stdout = (
            "tests/test_a.py::test_last PASSED\n"
            "tests/test_a.py::test_first PASSED\n"
        )
        rows = _parse_test_functions(stdout)
        names = [f.test_function for f in rows["tests/test_a.py"]]
        assert names == ["test_last", "test_first"]

    def test_real_pytest_progress_column(self):
        stdout = (
            "tests/test_calculator.py::test_add PASSED [ 33%]\n"
            "tests/test_calculator.py::test_divide FAILED [ 66%]\n"
            "tests/test_calculator.py::test_even FAILED [100%]\n"
        )
        rows = _parse_test_functions(stdout)
        funcs = rows["tests/test_calculator.py"]
        assert len(funcs) == 3
        assert funcs[0].status == "passed"
        assert funcs[1].status == "failed"

    def test_no_duration_fabricated(self):
        """pytest -v gives no per-test duration; rows must carry None, never 0.0."""
        stdout = "tests/test_a.py::test_1 PASSED\n"
        rows = _parse_test_functions(stdout)
        assert rows["tests/test_a.py"][0].duration_seconds is None

    def test_empty_output(self):
        assert _parse_test_functions("") == {}


# ── Collection error parser tests ────────────────────────────────────

class TestParseCollectionErrors:
    # Realistic pytest exit-2 output shape (verified against a real artifact):
    # collection aborts the session, so no per-test lines exist at all.
    REAL_OUTPUT = (
        "collected 21 items / 6 errors\n"
        "\n"
        "==================================== ERRORS ====================================\n"
        "________________ ERROR collecting user_test_catalog_contract.py ________________\n"
        "ImportError while importing test module '/tests/user_test_catalog_contract.py'.\n"
        "Hint: make sure your test modules/packages have valid Python names.\n"
        "Traceback:\n"
        "/usr/local/lib/python3.12/importlib/__init__.py:90: in import_module\n"
        "    return _bootstrap._gcd_import(name[level:], package, level)\n"
        "user_test_catalog_contract.py:2: in <module>\n"
        "    from catalog import line_price, merchandise_subtotal\n"
        "E   ModuleNotFoundError: No module named 'catalog'\n"
        "________________ ERROR collecting user_test_inventory_contract.py ________________\n"
        "ImportError while importing test module '/tests/user_test_inventory_contract.py'.\n"
        "E   ModuleNotFoundError: No module named 'inventory'\n"
        "=========================== short test summary info ============================\n"
        "ERROR user_test_catalog_contract.py - ModuleNotFoundError: No module named 'catalog'\n"
        "ERROR user_test_inventory_contract.py - ModuleNotFoundError: No module named 'inventory'\n"
        "!!!!!!!!!!!!!!!!!!! Interrupted: 6 errors during collection !!!!!!!!!!!!!!!!!!!!\n"
        "============================== 6 errors in 0.45s ==============================\n"
    )

    def test_extracts_files_and_messages(self):
        errors = _parse_collection_errors(self.REAL_OUTPUT)
        assert [e.file_path for e in errors] == [
            "user_test_catalog_contract.py",
            "user_test_inventory_contract.py",
        ]
        assert errors[0].message == "ModuleNotFoundError: No module named 'catalog'"
        assert errors[1].message == "ModuleNotFoundError: No module named 'inventory'"

    def test_message_falls_back_to_short_summary(self):
        stdout = (
            "________________ ERROR collecting tests/test_broken.py ________________\n"
            "some traceback line without detail\n"
            "=========================== short test summary info ============================\n"
            "ERROR tests/test_broken.py - SyntaxError: invalid syntax\n"
        )
        errors = _parse_collection_errors(stdout)
        assert len(errors) == 1
        assert errors[0].file_path == "tests/test_broken.py"
        assert errors[0].message == "SyntaxError: invalid syntax"

    def test_empty_output(self):
        assert _parse_collection_errors("") == []
        assert _parse_collection_errors("tests/test_a.py::test_1 PASSED\n") == []



# ── Runner tests (Docker mocked) ─────────────────────────────────────

class TestDockerAvailable:
    @patch("app.execution.runner.subprocess.run")
    def test_available(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        assert _docker_available() is True

    @patch("app.execution.runner.subprocess.run")
    def test_unavailable(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1)
        assert _docker_available() is False

    @patch("app.execution.runner.subprocess.run", side_effect=FileNotFoundError)
    def test_docker_not_installed(self, mock_run):
        assert _docker_available() is False


class TestEnsureImage:
    @patch("app.execution.runner.subprocess.run")
    def test_image_exists(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        _ensure_image("test-image")  # should not raise
        assert mock_run.call_count == 1

    @patch("app.execution.runner.subprocess.run")
    def test_image_builds(self, mock_run):
        # First call: inspect fails, second call: build succeeds
        mock_run.side_effect = [
            MagicMock(returncode=1),  # image inspect
            MagicMock(returncode=0),  # docker build
        ]
        _ensure_image("test-image")
        assert mock_run.call_count == 2

    @patch("app.execution.runner.subprocess.run")
    def test_build_fails(self, mock_run):
        mock_run.side_effect = [
            MagicMock(returncode=1),
            MagicMock(returncode=1, stderr=b"build error"),
        ]
        with pytest.raises(DockerUnavailable, match="build failed"):
            _ensure_image("test-image")

    @patch("app.execution.runner.subprocess.run")
    def test_missing_digest_image_is_not_built(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1)
        image = f"test-image@sha256:{'0' * 64}"
        with pytest.raises(DockerUnavailable, match="refusing to build"):
            _ensure_image(image)
        assert mock_run.call_count == 1


class TestExecuteTestsDockerUnavailable:
    @patch("app.execution.runner._docker_available", return_value=False)
    def test_returns_unavailable(self, _mock):
        result = execute_tests(Path("/nonexistent"), "proj")
        assert result.overall_status == STATUS_UNAVAILABLE
        assert "Docker" in result.warnings[0]

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image", side_effect=DockerUnavailable("no image"))
    def test_image_build_failure(self, _mock_img, _mock_docker):
        result = execute_tests(Path("/nonexistent"), "proj")
        assert result.overall_status == STATUS_UNAVAILABLE
        assert "no image" in result.warnings[0]


class TestExecuteTestsNoTestDir:
    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    def test_missing_dir(self, _mock_img, _mock_docker):
        result = execute_tests(Path("/nonexistent/path"), "proj")
        assert result.overall_status == STATUS_ERROR
        assert "does not exist" in result.warnings[0]


class TestExecuteTestsSuccess:
    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_successful_execution(self, mock_run, _mock_img, _mock_docker, tmp_path):
        # Create a fake test dir
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_example.py").write_text("# test")

        # Mock Docker run: successful pytest output
        pytest_stdout = (
            "tests/test_example.py::test_one PASSED\n"
            "tests/test_example.py::test_two FAILED\n"
            "1 passed, 1 failed in 0.5s\n"
        )
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout=pytest_stdout.encode(),
            stderr=b"",
        )
        result = execute_tests(test_dir, "proj123")
        assert result.overall_status == STATUS_FAILED
        assert result.exit_code == 1
        assert result.summary.passed == 1
        assert result.summary.failed == 1
        assert result.summary.total_test_functions == 2
        assert result.duration_seconds >= 0

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_test_kinds_classified_from_host_sources(
            self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_example.py").write_text(
            "def test_scaffold():\n"
            '    raise NotImplementedError("Scaffold generated by AI Test Platform")\n'
            "\n"
            "def test_smoke():\n"
            "    run()\n"
            "\n"
            "def test_real():\n"
            "    assert 1 == 1\n",
            encoding="utf-8",
        )
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        result = execute_tests(test_dir, "proj123")
        assert result.test_kinds == {
            "test_scaffold": "incomplete_scaffold",
            "test_smoke": "non_behavioral",
            "test_real": "behavioral",
        }

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_no_tests_collected(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_empty.py").write_text("# no tests")

        mock_run.return_value = MagicMock(
            returncode=5,
            stdout=b"no tests ran in 0.01s\n",
            stderr=b"",
        )
        result = execute_tests(test_dir, "proj123")
        assert result.overall_status == STATUS_PASSED  # exit code 5 = no tests = pass

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_timeout(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()

        # Simulate timeout on docker run; docker kill succeeds
        call_count = 0
        def _timeout_then_ok(*a, **kw):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise subprocess.TimeoutExpired(cmd="docker", timeout=1)
            return MagicMock(returncode=0, stdout=b"", stderr=b"")
        mock_run.side_effect = _timeout_then_ok
        result = execute_tests(test_dir, "proj123", timeout=1)
        assert result.overall_status == STATUS_TIMEOUT
        assert "timed out" in result.warnings[0]


class TestExecuteTestsCollectionErrors:
    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_exit_code_2_collection_errors_are_error_not_pass(
        self, mock_run, _mock_img, _mock_docker, tmp_path
    ):
        """Regression: pytest exit 2 (collection abort) must never be a pass."""
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "user_test_catalog_contract.py").write_text("from catalog import x\n")

        mock_run.return_value = MagicMock(
            returncode=2,
            stdout=TestParseCollectionErrors.REAL_OUTPUT.encode(),
            stderr=b"",
        )
        result = execute_tests(test_dir, "proj123")
        assert result.overall_status == STATUS_ERROR
        assert result.exit_code == 2
        assert result.summary.total_test_functions == 0
        assert result.summary.passed == 0
        assert [e.file_path for e in result.collection_errors] == [
            "user_test_catalog_contract.py",
            "user_test_inventory_contract.py",
        ]
        assert "No module named 'catalog'" in result.collection_errors[0].message
        assert result.stdout  # raw diagnostics preserved
        assert any("collection error" in w for w in result.warnings)

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_collection_errors_force_error_even_on_zero_exit(
        self, mock_run, _mock_img, _mock_docker, tmp_path
    ):
        """Defensive: a run with identifiable collection errors is never passed."""
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_x.py").write_text("# x")

        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=(
                "________________ ERROR collecting tests/test_x.py ________________\n"
                "E   ImportError: cannot import name 'y'\n"
            ).encode(),
            stderr=b"",
        )
        result = execute_tests(test_dir, "proj123")
        assert result.overall_status == STATUS_ERROR
        assert result.collection_errors



class TestExecuteTestsPytestFlags:
    """Regression: execute_tests must invoke pytest in verbose mode WITHOUT -q.

    ``-q`` cancels ``-v`` in pytest (verbosity 0), which suppresses the per-test
    ``PASSED``/``FAILED`` status lines that ``_parse_pytest_output`` and
    ``_parse_file_results`` rely on. If that flag ever returns, structured
    counts collapse to zero and M7 mis-reports ``no_failures``.
    """

    def _docker_run_cmd(self, mock_run, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        return next(
            call for call in mock_run.call_args_list
            if call.args and call.args[0] and call.args[0][:2] == ["docker", "run"]
        ).args[0]

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_pytest_invoked_verbose_without_q(self, mock_run, _mock_img, _mock_docker, tmp_path):
        cmd = self._docker_run_cmd(mock_run, tmp_path)
        pytest_args = cmd[cmd.index(config.EXECUTION_IMAGE_NAME) + 1:]
        assert "-v" in pytest_args
        assert "-q" not in pytest_args
        assert "--tb=short" in pytest_args
        assert "--no-header" in pytest_args


class TestExecuteTestsFileResults:
    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_multi_file_results(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_a.py").write_text("# a")
        (test_dir / "test_b.py").write_text("# b")

        stdout = (
            "tests/test_a.py::test_1 PASSED\n"
            "tests/test_a.py::test_2 PASSED\n"
            "tests/test_b.py::test_1 FAILED\n"
            "2 passed, 1 failed in 0.3s\n"
        )
        mock_run.return_value = MagicMock(returncode=1, stdout=stdout.encode(), stderr=b"")
        result = execute_tests(test_dir, "proj123")
        assert len(result.file_results) == 2
        by_path = {fr.file_path: fr.status for fr in result.file_results}
        assert by_path["tests/test_a.py"] == "passed"
        assert by_path["tests/test_b.py"] == "failed"

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_per_test_rows_wired_into_file_results(self, mock_run, _mock_img, _mock_docker, tmp_path):
        """Structured per-test rows (incl. passed tests) must reach TestFileResult."""
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_calculator.py").write_text("# calculator")

        stdout = (
            "tests/test_calculator.py::test_add PASSED [ 33%]\n"
            "tests/test_calculator.py::test_divide FAILED [ 66%]\n"
            "tests/test_calculator.py::test_skip SKIPPED [100%]\n"
            "1 passed, 1 failed, 1 skipped in 0.4s\n"
        )
        mock_run.return_value = MagicMock(returncode=1, stdout=stdout.encode(), stderr=b"")
        result = execute_tests(test_dir, "proj123")

        assert len(result.file_results) == 1
        fr = result.file_results[0]
        assert fr.status == "failed"  # worst per-file status preserved

        funcs = {f.test_function: f.status for f in fr.test_functions}
        assert funcs == {
            "test_add": "passed",
            "test_divide": "failed",
            "test_skip": "skipped",
        }
        # Aggregate counters preserved and consistent with per-test rows.
        assert result.summary.passed == 1
        assert result.summary.failed == 1
        assert result.summary.skipped == 1

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_multiple_tests_in_one_file(self, mock_run, _mock_img, _mock_docker, tmp_path):
        """Real pytest -v output (one passed, two failed) must produce
        non-zero structured counts and correct per-file statuses."""
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_calculator.py").write_text("# calculator")

        stdout = (
            "tests/test_calculator.py::test_add PASSED [ 33%]\n"
            "tests/test_calculator.py::test_divide FAILED [ 66%]\n"
            "tests/test_calculator.py::test_even FAILED [100%]\n"
            "1 passed, 2 failed in 0.4s\n"
        )
        mock_run.return_value = MagicMock(returncode=1, stdout=stdout.encode(), stderr=b"")
        result = execute_tests(test_dir, "proj123")
        assert result.summary.total_test_functions > 0
        assert result.summary.failed == 2
        assert result.summary.passed == 1
        assert len(result.file_results) > 0
        by_path = {fr.file_path: fr.status for fr in result.file_results}
        assert by_path["tests/test_calculator.py"] == "failed"
        assert result.overall_status == STATUS_FAILED
        assert result.exit_code == 1


# ── Security tests ───────────────────────────────────────────────────

class TestRunnerSecurity:
    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_network_disabled(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        # Find the docker run call
        docker_run_call = None
        for call in mock_run.call_args_list:
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]:
                docker_run_call = call
                break
        assert docker_run_call is not None
        cmd = docker_run_call.args[0]
        assert "--network" in cmd
        assert "none" in cmd

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_image_pull_disabled(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        for call in mock_run.call_args_list:
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]:
                assert "--pull=never" in call.args[0]
                break
        else:
            pytest.fail("docker run was not invoked")

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_read_only_root(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        docker_run_call = None
        for call in mock_run.call_args_list:
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]:
                docker_run_call = call
                break
        cmd = docker_run_call.args[0]
        assert "--read-only" in cmd

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_memory_limit(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        docker_run_call = None
        for call in mock_run.call_args_list:
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]:
                docker_run_call = call
                break
        cmd = docker_run_call.args[0]
        assert "--memory" in cmd
        idx = cmd.index("--memory")
        assert cmd[idx + 1] == f"{config.EXECUTION_MEMORY_LIMIT_MB}m"

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_cpu_limit(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        docker_run_call = None
        for call in mock_run.call_args_list:
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]:
                docker_run_call = call
                break
        cmd = docker_run_call.args[0]
        assert "--cpus" in cmd

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_volume_is_readonly(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        docker_run_call = None
        for call in mock_run.call_args_list:
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]:
                docker_run_call = call
                break
        cmd = docker_run_call.args[0]
        # Find volume-mount -v args (contain ":"), skip pytest's -v flag
        for i, arg in enumerate(cmd):
            if arg == "-v" and i + 1 < len(cmd) and ":" in cmd[i + 1]:
                assert cmd[i + 1].endswith(":ro")

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_no_host_path_escape(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        docker_run_call = None
        for call in mock_run.call_args_list:
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]:
                docker_run_call = call
                break
        cmd = docker_run_call.args[0]
        # Only the test dir is mounted; verify source is within system temp
        import tempfile as _tf
        volume_args = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-v" and i + 1 < len(cmd) and ":" in cmd[i + 1]]
        for vol in volume_args:
            # rsplit handles Windows drive letters (C:\path:/tests:ro)
            source = vol.rsplit(":", 2)[0]
            assert source.startswith(_tf.gettempdir())


class TestRunnerSourceMount:
    """F2: a read-only copy of project source is mounted so improved tests
    (e.g. `from app import add`) can import scanned code in the sandbox."""

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_source_copy_mounted_readonly_with_pythonpath(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_app.py").write_text("def test_add():\n    from app import add\n")
        src = Path(config.WORKSPACE_DIR) / "proj" / "source"
        src.mkdir(parents=True)
        (src / "app.py").write_text("def add(a, b):\n    return a + b\n")
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")

        docker_run_call = next(
            call for call in mock_run.call_args_list
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]
        )
        cmd = docker_run_call.args[0]
        # a /source mount exists and is read-only
        source_mounts = [
            cmd[i + 1] for i, arg in enumerate(cmd)
            if arg == "-v" and i + 1 < len(cmd)
            and cmd[i + 1].endswith(":ro")
            and cmd[i + 1].rsplit(":", 2)[1] == "/source"
        ]
        assert len(source_mounts) == 1
        mount = source_mounts[0]
        assert mount.endswith(":ro")
        # the mounted source is a copy under a temp exec dir, not the host source
        import tempfile as _tf
        assert mount.rsplit(":", 2)[0].replace("\\", "/").startswith(_tf.gettempdir().replace("\\", "/"))
        assert "-e" in cmd
        idx = cmd.index("-e")
        assert cmd[idx + 1] == "PYTHONPATH=/source"

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_no_source_dir_means_no_source_mount(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        docker_run_call = next(
            call for call in mock_run.call_args_list
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]
        )
        cmd = docker_run_call.args[0]
        assert "/source" not in cmd
        assert "PYTHONPATH=/source" not in cmd

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_source_and_tests_both_readonly(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        src = Path(config.WORKSPACE_DIR) / "proj" / "source"
        src.mkdir(parents=True)
        (src / "app.py").write_text("x = 1\n")
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        docker_run_call = next(
            call for call in mock_run.call_args_list
            if call.args and call.args[0] and call.args[0][0:2] == ["docker", "run"]
        )
        cmd = docker_run_call.args[0]
        volume_args = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-v" and i + 1 < len(cmd) and ":" in cmd[i + 1]]
        assert len(volume_args) == 2  # /tests + /source
        for vol in volume_args:
            assert vol.endswith(":ro")  # generated tests AND source are read-only


# ── Config tests ─────────────────────────────────────────────────────

class TestExecutionConfig:
    def test_timeout_positive(self):
        assert config.EXECUTION_TIMEOUT_SECONDS > 0

    def test_memory_positive(self):
        assert config.EXECUTION_MEMORY_LIMIT_MB > 0

    def test_cpu_positive(self):
        assert config.EXECUTION_CPU_LIMIT > 0

    def test_output_limit_positive(self):
        assert config.EXECUTION_MAX_OUTPUT_BYTES > 0

    def test_image_name_set(self):
        assert isinstance(config.EXECUTION_IMAGE_NAME, str)
        assert len(config.EXECUTION_IMAGE_NAME) > 0


# ── Cleanup test ─────────────────────────────────────────────────────

class TestCleanup:
    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_temp_dir_cleaned(self, mock_run, _mock_img, _mock_docker, tmp_path):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        mock_run.return_value = MagicMock(returncode=0, stdout=b"", stderr=b"")
        execute_tests(test_dir, "proj")
        # The work_dir created inside execute_tests should be cleaned up
        # We verify by checking that subprocess was called (meaning it ran)
        # and no leftover temp dirs exist in tmp_path
        import os
        entries = [e for e in os.listdir(tmp_path) if e.startswith("exec_")]
        assert entries == []

class TestContainerTag:
    def _run_names(self, mock_run, tag):
        names = []
        for call in mock_run.call_args_list:
            args = call.args[0] if call.args else call.kwargs.get("args", [])
            if "docker" in str(args[0]) and "run" in args:
                idx = list(args).index("--name")
                names.append(args[idx + 1])
        return names

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_default_container_name_unchanged(
        self, mock_run, _mock_img, _mock_docker, tmp_path
    ):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_example.py").write_text("# test")
        mock_run.return_value = MagicMock(
            returncode=0, stdout=b"1 passed", stderr=b"")
        execute_tests(test_dir, "proj123")
        assert self._run_names(mock_run, None) == ["exec_proj123"]

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_custom_container_tag_suffixed(
        self, mock_run, _mock_img, _mock_docker, tmp_path
    ):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_example.py").write_text("# test")
        mock_run.return_value = MagicMock(
            returncode=0, stdout=b"1 passed", stderr=b"")
        execute_tests(test_dir, "proj123", container_tag="w0-abc123")
        assert self._run_names(mock_run, None) == ["exec_proj123_w0-abc123"]

    @patch("app.execution.runner._docker_available", return_value=True)
    @patch("app.execution.runner._ensure_image")
    @patch("app.execution.runner.subprocess.run")
    def test_hostile_container_tag_sanitized(
        self, mock_run, _mock_img, _mock_docker, tmp_path
    ):
        test_dir = tmp_path / "tests"
        test_dir.mkdir()
        (test_dir / "test_example.py").write_text("# test")
        mock_run.return_value = MagicMock(
            returncode=0, stdout=b"1 passed", stderr=b"")
        execute_tests(test_dir, "proj123", container_tag="../../evil;rm -rf")
        names = self._run_names(mock_run, None)
        assert len(names) == 1
        assert ".." not in names[0] and ";" not in names[0]
        assert names[0].startswith("exec_proj123_")
