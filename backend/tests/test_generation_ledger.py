"""P3 generation-ledger persistence and fail-closed validation tests.

Covers creation-path origin classification (deterministic vs AI vs legacy),
round-trip persistence/reload, exact-byte hashing, malformed records, duplicate
identities, unsafe paths, missing provenance, and P1/P2 compatibility.
No repair/decision logic is exercised here (that is P4/P5).
"""

import hashlib
import json
from datetime import datetime, timezone

import pytest

from app.models.test_generation import (
    PLATFORM_ORIGIN_AI,
    PLATFORM_ORIGIN_DETERMINISTIC,
    GeneratedTestFile,
    GenerationLedgerEntry,
    TestGenerationResult as GenerationResult,
)
from app.models.test_plan import TestSpec
from app.services import ai_testgen as ai_gen
from app.services import pipeline as pl
from app.services import project_ingestion as ingestion
from app.services.test_generator import generate_test_scaffolds, write_generated_files


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mk_artifacts(ws):
    from app.services import project_discovery as discovery
    from app.services import project_profiler as profiler
    from app.services.call_graph import build_call_graph
    from app.services.test_planner import generate_test_plan

    pid = ingestion.save_upload(
        [("calc.py", b"def add(a, b):\n    return a + b\n")], ws
    ).project_id
    profile = profiler.profile_project(pid, ws)
    codemap = discovery.discover_project(pid, ws)
    source = (ingestion.source_dir(ws, pid) / "calc.py").read_text(encoding="utf-8")
    plan = generate_test_plan(codemap, profile, build_call_graph([("calc.py", source)]))
    return pid, plan, codemap, profile


def _run_generate(_workspace, files):
    pid = ingestion.save_upload(files, _workspace).project_id
    for stage in (pl._exec_profile, pl._exec_discover, pl._exec_plan):
        assert stage(_workspace, pid)[0] == pl.STAGE_SUCCESS
    status, _, _, _ = pl._exec_generate(_workspace, pid)
    assert status == pl.STAGE_SUCCESS
    return pid


def _file(path, content="def test_x():\n    pass\n", origin=PLATFORM_ORIGIN_DETERMINISTIC):
    return {
        "file_path": path,
        "content": content,
        "origin": origin,
    }


def _entry(path, origin=PLATFORM_ORIGIN_DETERMINISTIC, content=b"def test_x():\n    pass\n"):
    return GenerationLedgerEntry(
        tests_rel_path=path,
        content_sha256=_sha(content),
        origin=origin,
    )


def _artifact(pid, files, ledger, schema_version=1):
    return {
        "schema_version": schema_version,
        "project_id": pid,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": files,
        "summary": {},
        "warnings": [],
        "merged_user_files": [],
        "merge_map": [],
        "generation_ledger": [entry.model_dump() for entry in ledger],
    }


def _write_artifact(_workspace, pid, payload):
    ingestion.save_test_generation(_workspace, json.dumps(payload))


def _write_raw(_workspace, pid, payload):
    gen_path = (
        ingestion.project_dir(_workspace, pid) / ".meta" / "test_generation.json"
    )
    gen_path.write_text(json.dumps(payload), encoding="utf-8")


def test_pipeline_persists_deterministic_ledger_and_reloads(_workspace):
    pid = _run_generate(_workspace, [
        ("calc.py", b"def add(a, b):\n    return a + b\n"),
        ("test_calc.py", b"def test_add():\n    assert add(2, 3) == 5\n"),
    ])
    raw = json.loads(ingestion.read_test_generation(_workspace, pid))
    gen_dir = ingestion.project_dir(_workspace, pid) / "generated_tests"

    assert all(
        gf["origin"] == PLATFORM_ORIGIN_DETERMINISTIC for gf in raw["files"]
    )
    by_path = {entry["tests_rel_path"]: entry for entry in raw["generation_ledger"]}
    assert set(by_path) == {gf["file_path"] for gf in raw["files"]}
    for path, entry in by_path.items():
        assert entry["origin"] == PLATFORM_ORIGIN_DETERMINISTIC
        assert entry["content_sha256"] == _sha((gen_dir / path).read_bytes())

    ledger = ingestion.read_generation_ledger(_workspace, pid)
    assert ledger is not None
    assert set(ledger) == set(by_path)
    assert ledger[next(iter(ledger))].origin == PLATFORM_ORIGIN_DETERMINISTIC

    # P2 user provenance stays disjoint from the platform generation ledger.
    merge_map = ingestion.read_merge_map(_workspace, pid)
    assert merge_map is not None
    assert "user_test_calc.py" in merge_map
    assert "user_test_calc.py" not in ledger
    assert all("user_" not in path for path in ledger)


def test_ai_creation_path_marks_platform_ai_and_is_ledgered(_workspace):
    pid, plan, codemap, profile = _mk_artifacts(_workspace)
    result = generate_test_scaffolds(plan, codemap, profile)
    assert result.files
    assert all(
        gf.origin == PLATFORM_ORIGIN_DETERMINISTIC for gf in result.files
    )

    spec = TestSpec(
        target_qualified_name="add",
        target_file="calc.py",
        target_type="function",
        priority=2,
        test_type="unit",
        suggested_test_name="test_add_ai_basic",
        risk_score=0.5,
    )
    ai_files, _, _, _, _ = ai_gen.render_ai_files([spec], codemap, "pytest")
    assert ai_files
    assert all(gf.origin == PLATFORM_ORIGIN_AI for gf in ai_files)

    result.files.extend(ai_files)
    write_generated_files(result, _workspace)
    gen_dir = ingestion.project_dir(_workspace, pid) / "generated_tests"
    origins = {entry.tests_rel_path: entry.origin for entry in result.generation_ledger}
    assert origins[ai_files[0].file_path] == PLATFORM_ORIGIN_AI
    for entry in result.generation_ledger:
        assert entry.content_sha256 == _sha((gen_dir / entry.tests_rel_path).read_bytes())

    ingestion.save_test_generation(_workspace, result.model_dump_json())
    reloaded = ingestion.read_generation_ledger(_workspace, pid)
    assert reloaded is not None
    assert {e.origin for e in reloaded.values()} == {
        PLATFORM_ORIGIN_DETERMINISTIC,
        PLATFORM_ORIGIN_AI,
    }


def test_origin_comes_from_record_not_filename(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    content = b"def test_ai_named():\n    pass\n"
    payload = _artifact(
        pid,
        [_file("user_test_spoof.py", origin=PLATFORM_ORIGIN_AI)],
        [_entry("user_test_spoof.py", origin=PLATFORM_ORIGIN_AI, content=content)],
    )
    _write_artifact(_workspace, pid, payload)
    ledger = ingestion.read_generation_ledger(_workspace, pid)
    assert ledger is not None
    assert ledger["user_test_spoof.py"].origin == PLATFORM_ORIGIN_AI


def test_missing_artifact_returns_none(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    assert ingestion.read_generation_ledger(_workspace, pid) is None


def test_legacy_artifact_without_ledger_is_compatible(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    payload = _artifact(pid, [_file("test_calc.py")], [])
    payload.pop("generation_ledger")
    payload["files"][0].pop("origin")
    payload["merged_user_files"] = ["user_test_calc.py"]
    _write_artifact(_workspace, pid, payload)

    parsed = GenerationResult.model_validate_json(
        ingestion.read_test_generation(_workspace, pid)
    )
    assert parsed.files[0].origin == "unknown_legacy"
    assert parsed.generation_ledger == []
    assert ingestion.read_generation_ledger(_workspace, pid) == {}
    assert ingestion.read_merge_map(_workspace, pid) == {}


def test_unknown_origin_file_is_excluded_and_warned(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    result = GenerationResult(
        project_id=pid,
        created_at=datetime.now(timezone.utc),
        files=[GeneratedTestFile(file_path="test_unknown.py", content="def test_x():\n    pass\n")],
    )
    write_generated_files(result, _workspace)
    assert result.generation_ledger == []
    assert any("no explicit creation origin" in w for w in result.warnings)
    ingestion.save_test_generation(_workspace, result.model_dump_json())
    assert ingestion.read_generation_ledger(_workspace, pid) == {}


def test_platform_file_without_ledger_fails_closed(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    _write_artifact(_workspace, pid, _artifact(pid, [_file("test_calc.py")], []))
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_generation_ledger(_workspace, pid)
    assert exc.value.status_code == 409


def test_corrupt_artifact_rejected(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    gen_path = (
        ingestion.project_dir(_workspace, pid) / ".meta" / "test_generation.json"
    )
    gen_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_generation_ledger(_workspace, pid)
    assert exc.value.status_code == 409


def test_unsupported_schema_rejected(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    _write_artifact(
        _workspace,
        pid,
        _artifact(
            pid,
            [_file("test_calc.py")],
            [_entry("test_calc.py")],
            schema_version=2,
        ),
    )
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_generation_ledger(_workspace, pid)
    assert exc.value.status_code == 409


def test_project_id_mismatch_rejected(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    payload = _artifact(pid, [_file("test_calc.py")], [_entry("test_calc.py")])
    payload["project_id"] = "some-other-project"
    _write_raw(_workspace, pid, payload)
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_generation_ledger(_workspace, pid)
    assert exc.value.status_code == 409


MALFORMED_MUTATIONS = [
    lambda data: data.pop("tests_rel_path"),
    lambda data: data.pop("content_sha256"),
    lambda data: data.pop("origin"),
    lambda data: data.update(content_sha256="abc"),
    lambda data: data.update(content_sha256="A" * 64),
    lambda data: data.update(content_sha256="g" * 64),
    lambda data: data.update(origin="user_upload"),
    lambda data: data.update(origin="user_path"),
    lambda data: data.update(origin="unknown_legacy"),
    lambda data: data.update(origin="garbage"),
]


@pytest.mark.parametrize("mutate", MALFORMED_MUTATIONS)
def test_malformed_ledger_rejected(_workspace, mutate):
    pid, *_ = _mk_artifacts(_workspace)
    entry = _entry("test_calc.py")
    data = entry.model_dump()
    mutate(data)
    payload = _artifact(pid, [_file("test_calc.py")], [])
    payload["generation_ledger"] = [data]
    _write_artifact(_workspace, pid, payload)
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_generation_ledger(_workspace, pid)
    assert exc.value.status_code == 409


UNSAFE_LEDGER_PATHS = [
    "../test_calc.py",
    "/test_calc.py",
    "C:/test_calc.py",
    "a\\test_calc.py",
    "a//test_calc.py",
    "a/./test_calc.py",
    "./test_calc.py",
    "test_calc.py\x00",
]


@pytest.mark.parametrize("bad_path", UNSAFE_LEDGER_PATHS)
def test_unsafe_ledger_paths_rejected(_workspace, bad_path):
    pid, *_ = _mk_artifacts(_workspace)
    _write_artifact(
        _workspace,
        pid,
        _artifact(
            pid,
            [_file(bad_path)],
            [_entry(bad_path)],
        ),
    )
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_generation_ledger(_workspace, pid)
    assert exc.value.status_code == 409


def _conflict_cases(pid):
    return {
        "duplicate_ledger_identity": (
            [_file("test_calc.py")],
            [_entry("test_calc.py"), _entry("test_calc.py")],
        ),
        "duplicate_file_identity": (
            [_file("test_calc.py"), _file("test_calc.py")],
            [_entry("test_calc.py")],
        ),
        "ledger_without_file": (
            [],
            [_entry("test_calc.py")],
        ),
        "origin_conflict": (
            [_file("test_calc.py", origin=PLATFORM_ORIGIN_DETERMINISTIC)],
            [_entry("test_calc.py", origin=PLATFORM_ORIGIN_AI)],
        ),
        "missing_ledger_entry": (
            [_file("test_calc.py"), _file("test_other.py")],
            [_entry("test_calc.py")],
        ),
        "extra_ledger_entry": (
            [_file("test_calc.py")],
            [_entry("test_calc.py"), _entry("test_extra.py")],
        ),
    }


@pytest.mark.parametrize("case", [
    "duplicate_ledger_identity",
    "duplicate_file_identity",
    "ledger_without_file",
    "origin_conflict",
    "missing_ledger_entry",
    "extra_ledger_entry",
])
def test_duplicate_or_inconsistent_ledger_rejected(_workspace, case):
    pid, *_ = _mk_artifacts(_workspace)
    files, ledger = _conflict_cases(pid)[case]
    _write_artifact(_workspace, pid, _artifact(pid, files, ledger))
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_generation_ledger(_workspace, pid)
    assert exc.value.status_code == 409


def test_identical_content_hashes_are_not_ambiguous(_workspace):
    pid, *_ = _mk_artifacts(_workspace)
    content = b"def test_x():\n    pass\n"
    files = [_file("test_a.py"), _file("test_b.py", content=content.decode())]
    ledger = [
        _entry("test_a.py", content=content),
        _entry("test_b.py", content=content),
    ]
    _write_artifact(_workspace, pid, _artifact(pid, files, ledger))
    result = ingestion.read_generation_ledger(_workspace, pid)
    assert result is not None
    assert set(result) == {"test_a.py", "test_b.py"}
