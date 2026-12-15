"""P2 merge-map persistence and fail-closed validation tests.

Covers round-trip persistence, reload, malformed evidence, duplicate/ambiguous
mappings, unsafe paths, missing identities, and legacy artifact compatibility.
No repair/decision logic is exercised here (that is P4/P5).
"""

import hashlib
import json
from datetime import datetime, timezone

import pytest

from app.models.test_generation import (
    ASSET_ORIGIN_USER,
    MergeMapEntry,
    TestGenerationResult as GenerationResult,
    compute_asset_id,
)
from app.services import pipeline as pl
from app.services import project_ingestion as ingestion


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _project(_workspace, files=None):
    files = files or [("calc.py", b"def add(a, b):\n    return a + b\n")]
    return ingestion.save_upload(files, _workspace).project_id


def _entry(pid, merged_name, source_rel_path, content=b"def test_x():\n    pass\n"):
    return MergeMapEntry(
        merged_name=merged_name,
        source_rel_path=source_rel_path,
        asset_id=compute_asset_id(pid, ASSET_ORIGIN_USER, source_rel_path),
        content_sha256=_sha(content),
    )


def _artifact(pid, merged_user_files, merge_map, schema_version=1):
    return {
        "schema_version": schema_version,
        "project_id": pid,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": [],
        "summary": {},
        "warnings": [],
        "merged_user_files": merged_user_files,
        "merge_map": [entry.model_dump() for entry in merge_map],
    }


def _write_artifact(_workspace, pid, payload):
    ingestion.save_test_generation(_workspace, json.dumps(payload))


def _prepare_sources(_workspace, pid, files):
    src = ingestion.source_dir(_workspace, pid)
    for rel, content in files.items():
        path = src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    gen_dir = ingestion.project_dir(_workspace, pid) / "generated_tests"
    gen_dir.mkdir(parents=True, exist_ok=True)
    return gen_dir, src


def test_generate_persists_merge_map_and_reloads(_workspace):
    pid = _project(_workspace, [
        ("calc.py", b"def add(a, b):\n    return a + b\n"),
        ("test_calc.py", b"def test_add():\n    assert add(2, 3) == 5\n"),
    ])
    for stage in (pl._exec_profile, pl._exec_discover, pl._exec_plan):
        assert stage(_workspace, pid)[0] == pl.STAGE_SUCCESS
    status, _, _, _ = pl._exec_generate(_workspace, pid)
    assert status == pl.STAGE_SUCCESS

    raw = json.loads(ingestion.read_test_generation(_workspace, pid))
    assert raw["merged_user_files"] == ["user_test_calc.py"]
    dest = (
        ingestion.project_dir(_workspace, pid)
        / "generated_tests"
        / "user_test_calc.py"
    )
    expected = {
        "merged_name": "user_test_calc.py",
        "source_rel_path": "test_calc.py",
        "asset_id": compute_asset_id(pid, ASSET_ORIGIN_USER, "test_calc.py"),
        "content_sha256": _sha(dest.read_bytes()),
    }
    assert raw["merge_map"] == [expected]

    reloaded = ingestion.read_merge_map(_workspace, pid)
    assert reloaded is not None
    assert reloaded["user_test_calc.py"].model_dump() == expected
    assert reloaded["user_test_calc.py"].content_sha256 == _sha(dest.read_bytes())


def test_collision_suffixes_map_to_true_sources(_workspace):
    pid = _project(_workspace)
    gen_dir, src = _prepare_sources(_workspace, pid, {
        "a/test_calc.py": "def test_a():\n    assert True\n",
        "b/test_calc.py": "def test_b():\n    assert True\n",
    })
    entries = pl._merge_user_tests(
        gen_dir, src, ["a/test_calc.py", "b/test_calc.py"], pid
    )
    by_name = {entry.merged_name: entry for entry in entries}
    assert set(by_name) == {"user_test_calc.py", "user_2_test_calc.py"}
    assert by_name["user_test_calc.py"].source_rel_path == "a/test_calc.py"
    assert by_name["user_2_test_calc.py"].source_rel_path == "b/test_calc.py"
    assert by_name["user_test_calc.py"].asset_id != by_name["user_2_test_calc.py"].asset_id
    for entry in entries:
        assert entry.asset_id == compute_asset_id(
            pid, ASSET_ORIGIN_USER, entry.source_rel_path
        )
        assert entry.content_sha256 == _sha((gen_dir / entry.merged_name).read_bytes())


def test_content_hash_binds_exact_merged_bytes(_workspace):
    pid = _project(_workspace)
    gen_dir, src = _prepare_sources(_workspace, pid, {})
    (src / "test_bytes.py").write_bytes(
        b"\xef\xbb\xbfdef test_x():\r\n    assert 1 == 1\r\n"
    )
    entries = pl._merge_user_tests(gen_dir, src, ["test_bytes.py"], pid)
    assert len(entries) == 1
    dest_bytes = (gen_dir / "user_test_bytes.py").read_bytes()
    assert entries[0].content_sha256 == _sha(dest_bytes)


def test_remerge_is_stable_and_edit_supersedes(_workspace):
    pid = _project(_workspace)
    gen_dir, src = _prepare_sources(_workspace, pid, {
        "test_calc.py": "def test_a():\n    assert True\n",
    })
    first = pl._merge_user_tests(gen_dir, src, ["test_calc.py"], pid)
    second = pl._merge_user_tests(gen_dir, src, ["test_calc.py"], pid)
    assert first == second
    assert not (gen_dir / "user_2_test_calc.py").exists()

    (src / "test_calc.py").write_text(
        "def test_a():\n    assert 1 == 1\n", encoding="utf-8"
    )
    third = pl._merge_user_tests(gen_dir, src, ["test_calc.py"], pid)
    assert [entry.merged_name for entry in third] == ["user_2_test_calc.py"]
    assert third[0].source_rel_path == first[0].source_rel_path
    assert third[0].asset_id == first[0].asset_id
    assert third[0].content_sha256 != first[0].content_sha256


def test_rename_produces_new_asset_id(_workspace):
    pid = _project(_workspace)
    gen_dir, src = _prepare_sources(_workspace, pid, {
        "test_calc.py": "def test_a():\n    assert True\n",
    })
    original = pl._merge_user_tests(gen_dir, src, ["test_calc.py"], pid)
    (src / "test_calc.py").rename(src / "test_renamed.py")
    renamed = pl._merge_user_tests(gen_dir, src, ["test_renamed.py"], pid)
    assert original[0].source_rel_path != renamed[0].source_rel_path
    assert original[0].asset_id != renamed[0].asset_id


def test_missing_artifact_returns_none(_workspace):
    pid = _project(_workspace)
    assert ingestion.read_merge_map(_workspace, pid) is None


def test_legacy_artifact_without_map_is_compatible(_workspace):
    pid = _project(_workspace)
    payload = _artifact(pid, ["user_test_calc.py"], [])
    payload.pop("merge_map")
    _write_artifact(_workspace, pid, payload)

    parsed = GenerationResult.model_validate_json(
        ingestion.read_test_generation(_workspace, pid)
    )
    assert parsed.merged_user_files == ["user_test_calc.py"]
    assert parsed.merge_map == []
    assert ingestion.read_merge_map(_workspace, pid) == {}


def test_unsupported_schema_version_rejected(_workspace):
    pid = _project(_workspace)
    entry = _entry(pid, "user_test_calc.py", "test_calc.py")
    _write_artifact(
        _workspace, pid, _artifact(pid, ["user_test_calc.py"], [entry], schema_version=2)
    )
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


def test_project_id_mismatch_rejected(_workspace):
    pid = _project(_workspace)
    entry = _entry(pid, "user_test_calc.py", "test_calc.py")
    payload = _artifact(pid, ["user_test_calc.py"], [entry])
    payload["project_id"] = "some-other-project"
    gen_path = (
        ingestion.project_dir(_workspace, pid) / ".meta" / "test_generation.json"
    )
    gen_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


def test_corrupt_artifact_rejected(_workspace):
    pid = _project(_workspace)
    gen_path = (
        ingestion.project_dir(_workspace, pid) / ".meta" / "test_generation.json"
    )
    gen_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


MALFORMED_MUTATIONS = [
    lambda data: data.pop("asset_id"),
    lambda data: data.pop("content_sha256"),
    lambda data: data.pop("merged_name"),
    lambda data: data.pop("source_rel_path"),
    lambda data: data.update(content_sha256="abc"),
    lambda data: data.update(content_sha256="A" * 64),
    lambda data: data.update(content_sha256="g" * 64),
    lambda data: data.update(asset_id="0" * 63),
    lambda data: data.update(asset_id="Z" * 64),
]


@pytest.mark.parametrize("mutate", MALFORMED_MUTATIONS)
def test_malformed_merge_map_rejected(_workspace, mutate):
    pid = _project(_workspace)
    entry = _entry(pid, "user_test_calc.py", "test_calc.py")
    data = entry.model_dump()
    mutate(data)
    payload = _artifact(pid, ["user_test_calc.py"], [])
    payload["merge_map"] = [data]
    _write_artifact(_workspace, pid, payload)
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


def _conflict_cases(pid):
    first = _entry(pid, "user_test_calc.py", "a/test_calc.py")
    second = _entry(pid, "user_2_test_calc.py", "b/test_calc.py")
    duplicate_name = second.model_copy(update={"merged_name": first.merged_name})
    duplicate_source = second.model_copy(
        update={
            "source_rel_path": first.source_rel_path,
            "asset_id": compute_asset_id(pid, ASSET_ORIGIN_USER, first.source_rel_path),
        }
    )
    return {
        "duplicate_merged_name": ([first.merged_name], [first, duplicate_name]),
        "duplicate_source": (
            [first.merged_name, second.merged_name], [first, duplicate_source]
        ),
        "map_missing_entry": ([first.merged_name, second.merged_name], [first]),
        "map_extra_entry": ([first.merged_name], [first, second]),
        "duplicate_merged_list": (
            [first.merged_name, first.merged_name], [first]
        ),
    }


@pytest.mark.parametrize("case", [
    "duplicate_merged_name",
    "duplicate_source",
    "map_missing_entry",
    "map_extra_entry",
    "duplicate_merged_list",
])
def test_duplicate_or_inconsistent_mappings_rejected(_workspace, case):
    pid = _project(_workspace)
    merged_files, entries = _conflict_cases(pid)[case]
    _write_artifact(_workspace, pid, _artifact(pid, merged_files, entries))
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


UNSAFE_SOURCE_PATHS = [
    "../calc.py",
    "a/../calc.py",
    "C:/calc.py",
    "/calc.py",
    "a\\calc.py",
    "a//calc.py",
    "a/./calc.py",
    "./calc.py",
    "calc.py\x00",
]


@pytest.mark.parametrize("bad_path", UNSAFE_SOURCE_PATHS)
def test_unsafe_source_paths_rejected(_workspace, bad_path):
    pid = _project(_workspace)
    entry = MergeMapEntry(
        merged_name="user_test_calc.py",
        source_rel_path=bad_path,
        asset_id=compute_asset_id(pid, ASSET_ORIGIN_USER, bad_path),
        content_sha256=_sha(b"x"),
    )
    _write_artifact(_workspace, pid, _artifact(pid, ["user_test_calc.py"], [entry]))
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


UNSAFE_MERGED_NAMES = [
    "/user_test_calc.py",
    "a/user_test_calc.py",
    "a/../user_test_calc.py",
    "..\\user_test_calc.py",
    "./user_test_calc.py",
    "user_test_calc.py\x00",
]


@pytest.mark.parametrize("bad_name", UNSAFE_MERGED_NAMES)
def test_unsafe_merged_names_rejected(_workspace, bad_name):
    pid = _project(_workspace)
    entry = MergeMapEntry(
        merged_name=bad_name,
        source_rel_path="test_calc.py",
        asset_id=compute_asset_id(pid, ASSET_ORIGIN_USER, "test_calc.py"),
        content_sha256=_sha(b"x"),
    )
    _write_artifact(_workspace, pid, _artifact(pid, [bad_name], [entry]))
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


def test_asset_identity_mismatch_rejected(_workspace):
    pid = _project(_workspace)
    entry = _entry(pid, "user_test_calc.py", "test_calc.py").model_copy(
        update={"asset_id": compute_asset_id(pid, ASSET_ORIGIN_USER, "other.py")}
    )
    _write_artifact(_workspace, pid, _artifact(pid, ["user_test_calc.py"], [entry]))
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_merge_map(_workspace, pid)
    assert exc.value.status_code == 409


def test_asset_id_identity_rules():
    a = compute_asset_id("p1", ASSET_ORIGIN_USER, "test_a.py")
    assert a == compute_asset_id("p1", ASSET_ORIGIN_USER, "test_a.py")
    assert a != compute_asset_id("p2", ASSET_ORIGIN_USER, "test_a.py")
    assert a != compute_asset_id("p1", "platform", "test_a.py")
    assert a != compute_asset_id("p1", ASSET_ORIGIN_USER, "test_b.py")
    with pytest.raises(ValueError):
        compute_asset_id("p1", "unknown", "test_a.py")
