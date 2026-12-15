"""Focused tests for the P1 ingest manifest (per-file provenance records).

Design reference: research-runs/repair-validation-design-02/design.md section 1.4 (P1).
The manifest is an additive artifact: it must never change upload or
path-registration behavior and must never grant trusted status on its own.
"""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core import config
from app.models.project import (
    INGEST_ORIGIN_USER_PATH,
    INGEST_ORIGIN_USER_UPLOAD,
    IngestManifest,
)
from app.services import project_ingestion as ingestion


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest_path(pid: str) -> Path:
    return config.WORKSPACE_DIR / pid / ".meta" / "ingest_manifest.json"


def _upload(client, files: list[tuple[str, bytes]]) -> str:
    res = client.post(
        "/api/projects/upload",
        files=[("files", (rel, content)) for rel, content in files],
    )
    assert res.status_code == 200, res.text
    return res.json()["project_id"]


def _register(client, root: Path) -> str:
    res = client.post("/api/projects/from-path", json={"path": str(root)})
    assert res.status_code == 200, res.text
    return res.json()["project_id"]


def _read(pid: str) -> IngestManifest:
    manifest = ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert manifest is not None
    return manifest


def _rewrite_manifest(pid: str, mutate) -> None:
    path = _manifest_path(pid)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_upload_creates_manifest_with_correct_hashes(client):
    calc = b"def add(a, b):\n    return a + b\n"
    test_calc = b"from calc import add\n"
    pid = _upload(
        client,
        [("proj/calc.py", calc), ("proj/tests/test_calc.py", test_calc)],
    )

    manifest = _read(pid)
    assert manifest.schema_version == 1
    assert manifest.project_id == pid
    assert manifest.project_origin == "upload"
    assert manifest.truncated is False
    # Stored paths (wrapper prefix stripped), deterministically ordered.
    assert [e.source_rel_path for e in manifest.files] == [
        "calc.py",
        "tests/test_calc.py",
    ]
    by_rel = {e.source_rel_path: e for e in manifest.files}
    assert by_rel["calc.py"].sha256 == _sha256(calc)
    assert by_rel["tests/test_calc.py"].sha256 == _sha256(test_calc)
    assert all(e.origin == INGEST_ORIGIN_USER_UPLOAD for e in manifest.files)
    assert all(e.created_at is not None for e in manifest.files)

    # Durable form: the artifact parses standalone from disk.
    on_disk = IngestManifest.model_validate_json(
        _manifest_path(pid).read_text(encoding="utf-8")
    )
    assert {e.source_rel_path: e.sha256 for e in on_disk.files} == {
        e.source_rel_path: e.sha256 for e in manifest.files
    }


def test_duplicate_upload_paths_are_deterministic_last_write_wins(client):
    pid = _upload(
        client,
        [("proj/a.py", b"first"), ("proj/b.py", b"x"), ("proj/a.py", b"second")],
    )
    manifest = _read(pid)
    entries = [e for e in manifest.files if e.source_rel_path == "a.py"]
    assert len(entries) == 1
    assert entries[0].sha256 == _sha256(b"second")
    # Manifest agrees with what actually landed on disk.
    assert (config.WORKSPACE_DIR / pid / "source" / "a.py").read_bytes() == b"second"
    assert [e.source_rel_path for e in manifest.files] == ["a.py", "b.py"]


def test_reingestion_creates_independent_manifests(client):
    content = b"value = 41\n"
    pid1 = _upload(client, [("p/main.py", content)])
    pid2 = _upload(client, [("p/main.py", content)])
    assert pid1 != pid2

    m1 = _read(pid1)
    m2 = _read(pid2)
    assert [e.source_rel_path for e in m1.files] == ["main.py"]
    assert [e.source_rel_path for e in m2.files] == ["main.py"]
    assert m1.files[0].sha256 == _sha256(content)
    assert m2.files[0].sha256 == _sha256(content)
    assert m1.files[0].origin == m2.files[0].origin == INGEST_ORIGIN_USER_UPLOAD


def test_registered_path_creates_manifest(client, tmp_path):
    root = tmp_path / "local project"
    (root / "pkg").mkdir(parents=True)
    (root / "a.py").write_bytes(b"A = 1\n")
    (root / "pkg" / "b.py").write_bytes(b"B = 2\n")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "c.py").write_bytes(b"C = 3\n")

    pid = _register(client, root)
    manifest = _read(pid)
    assert manifest.project_origin == "path"
    assert manifest.truncated is False
    # Ignored directories are never recorded; paths are root-relative posix.
    assert [e.source_rel_path for e in manifest.files] == ["a.py", "pkg/b.py"]
    by_rel = {e.source_rel_path: e for e in manifest.files}
    assert by_rel["a.py"].sha256 == _sha256(b"A = 1\n")
    assert by_rel["pkg/b.py"].sha256 == _sha256(b"B = 2\n")
    assert all(e.origin == INGEST_ORIGIN_USER_PATH for e in manifest.files)


def test_path_reingestion_is_deterministic(client, tmp_path):
    root = tmp_path / "repeat-proj"
    root.mkdir()
    (root / "main.py").write_bytes(b"x = 1\n")

    pid1 = _register(client, root)
    pid2 = _register(client, root)
    assert pid1 != pid2
    m1 = _read(pid1)
    m2 = _read(pid2)
    assert [(e.source_rel_path, e.sha256) for e in m1.files] == [
        (e.source_rel_path, e.sha256) for e in m2.files
    ] == [("main.py", _sha256(b"x = 1\n"))]


def test_path_manifest_caps_mark_truncated(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_FILES", 2)
    root = tmp_path / "cap-proj"
    root.mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (root / name).write_bytes(name.encode())

    pid = _register(client, root)
    manifest = _read(pid)
    assert manifest.truncated is True
    assert len(manifest.files) == 2
    assert [e.source_rel_path for e in manifest.files] == ["a.py", "b.py"]


def test_path_manifest_oversize_excluded_and_truncated(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_FILE_SIZE_BYTES", 4)
    root = tmp_path / "big-proj"
    root.mkdir()
    (root / "big.py").write_bytes(b"12345")
    (root / "ok.py").write_bytes(b"1234")

    pid = _register(client, root)
    manifest = _read(pid)
    assert manifest.truncated is True
    assert [e.source_rel_path for e in manifest.files] == ["ok.py"]


def test_path_manifest_skips_symlinked_files(client, tmp_path):
    root = tmp_path / "sym-proj"
    root.mkdir()
    (root / "real.py").write_bytes(b"R = 1\n")
    outside = tmp_path / "outside.py"
    outside.write_bytes(b"SECRET = 1\n")
    try:
        os.symlink(outside, root / "linked.py")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available for this platform/user")

    pid = _register(client, root)
    manifest = _read(pid)
    assert [e.source_rel_path for e in manifest.files] == ["real.py"]
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "linked.py"
    ) is False


def test_filename_spoofing_does_not_alter_origin(client):
    pid = _upload(
        client,
        [
            ("p/test_ai_foo.py", b"# a\n"),
            ("p/user_test_bar.py", b"# b\n"),
            ("p/test_x.py", b"# c\n"),
        ],
    )
    manifest = _read(pid)
    assert sorted(e.source_rel_path for e in manifest.files) == [
        "test_ai_foo.py",
        "test_x.py",
        "user_test_bar.py",
    ]
    assert all(e.origin == INGEST_ORIGIN_USER_UPLOAD for e in manifest.files)


def test_missing_manifest_is_absent_and_never_verifies(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is True

    _manifest_path(pid).unlink()
    assert ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid) is None
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


def test_corrupt_manifest_raises_409_and_never_verifies(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    _manifest_path(pid).write_text("{not json", encoding="utf-8")

    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


def test_tampered_file_fails_verification(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is True

    (config.WORKSPACE_DIR / pid / "source" / "calc.py").write_bytes(
        b"VALUE = 2\n"
    )
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "../calc.py",
        "a/../../calc.py",
        "..\\calc.py",
        "C:/calc.py",
        "/calc.py",
        "nope.py",
        "calc.py/../../escape.py",
    ],
)
def test_verification_rejects_unsafe_or_unknown_paths(client, bad_path):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, bad_path
    ) is False


def test_verification_rejects_unknown_project(client):
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, "does-not-exist", "calc.py"
    ) is False


def test_manifest_write_failure_does_not_break_ingestion(client, monkeypatch, tmp_path):
    real_write = ingestion._atomic_write_json

    def failing_write(path, content):
        if Path(path).name == "ingest_manifest.json":
            raise OSError("simulated disk failure")
        return real_write(path, content)

    monkeypatch.setattr(ingestion, "_atomic_write_json", failing_write)

    pid = _upload(client, [("p/login.py", b"x = 1\n")])
    assert (
        config.WORKSPACE_DIR / pid / "source" / "login.py"
    ).read_bytes() == b"x = 1\n"
    assert ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid) is None

    root = tmp_path / "still-registers"
    root.mkdir()
    (root / "main.py").write_bytes(b"y = 2\n")
    pid2 = _register(client, root)
    assert (config.WORKSPACE_DIR / pid2 / ".meta" / "meta.json").is_file()
    assert ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid2) is None


def test_trusted_policy_flag_remains_off(client):
    """P1 must not add or enable the Strategy C trusted-policy flag."""
    assert getattr(config, "ATP_REPAIR_TRUSTED_POLICY", False) is False


def test_manifest_is_meta_artifact_not_source(client):
    """The manifest lives under .meta/ (never inside the scanned source tree)."""
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    assert _manifest_path(pid).is_file()
    assert not (
        config.WORKSPACE_DIR / pid / "source" / ".meta"
    ).exists()
    body = json.loads(_manifest_path(pid).read_text(encoding="utf-8"))
    assert body["project_id"] == pid
    assert body["schema_version"] == 1


# ── Corrective hardening regressions (P1 audit) ─────────────────────────────


def test_truncated_manifest_fails_verification(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_UPLOAD_FILES", 1)
    root = tmp_path / "truncated-proj"
    root.mkdir()
    (root / "a.py").write_bytes(b"A = 1\n")
    (root / "b.py").write_bytes(b"B = 2\n")

    pid = _register(client, root)
    manifest = _read(pid)
    assert manifest.truncated is True
    assert [e.source_rel_path for e in manifest.files] == ["a.py"]
    # A recorded file in an incomplete manifest must not verify as complete.
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "a.py"
    ) is False


def test_total_size_cap_not_exceeded(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_TOTAL_SIZE_BYTES", 5)
    root = tmp_path / "total-cap-proj"
    root.mkdir()
    (root / "a.py").write_bytes(b"123")
    (root / "b.py").write_bytes(b"456")

    pid = _register(client, root)
    manifest = _read(pid)
    assert [e.source_rel_path for e in manifest.files] == ["a.py"]
    assert manifest.truncated is True
    recorded = sum(
        len((root / e.source_rel_path).read_bytes()) for e in manifest.files
    )
    assert recorded <= 5


def test_total_size_cap_allows_exact_fit(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_TOTAL_SIZE_BYTES", 4)
    root = tmp_path / "exact-fit-proj"
    root.mkdir()
    (root / "a.py").write_bytes(b"1234")

    pid = _register(client, root)
    manifest = _read(pid)
    assert [e.source_rel_path for e in manifest.files] == ["a.py"]
    assert manifest.truncated is False


def test_duplicate_manifest_paths_rejected(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])

    def duplicate_first_entry(data):
        data["files"].append(dict(data["files"][0]))

    _rewrite_manifest(pid, duplicate_first_entry)
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


def test_unsupported_schema_version_rejected(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    _rewrite_manifest(pid, lambda data: data.__setitem__("schema_version", 2))

    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


def test_manifest_project_id_mismatch_rejected(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    _rewrite_manifest(
        pid, lambda data: data.__setitem__("project_id", "some-other-project")
    )

    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


def test_manifest_project_origin_mismatch_rejected(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    _rewrite_manifest(
        pid, lambda data: data.__setitem__("project_origin", "path")
    )

    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("sha256", "abc"),
        ("sha256", "A" * 64),
        ("sha256", "g" * 64),
        ("origin", "evil"),
    ],
)
def test_malformed_manifest_fields_rejected(client, field, value):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])

    def mutate(data):
        data["files"][0][field] = value

    _rewrite_manifest(pid, mutate)
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


@pytest.mark.parametrize("field", ["schema_version", "truncated"])
def test_missing_required_manifest_fields_rejected(client, field):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])

    def mutate(data):
        del data[field]

    _rewrite_manifest(pid, mutate)
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


@pytest.mark.parametrize("bad_path", ["../calc.py", "a/../calc.py", "calc.py\x00"])
def test_manifest_unsafe_paths_rejected(client, bad_path):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])

    def mutate(data):
        data["files"][0]["source_rel_path"] = bad_path

    _rewrite_manifest(pid, mutate)
    with pytest.raises(ingestion.IngestionError) as exc:
        ingestion.read_ingest_manifest(config.WORKSPACE_DIR, pid)
    assert exc.value.status_code == 409
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


def test_deleted_file_fails_verification(client):
    pid = _upload(client, [("p/calc.py", b"VALUE = 1\n")])
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is True

    (config.WORKSPACE_DIR / pid / "source" / "calc.py").unlink()
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "calc.py"
    ) is False


def test_registered_file_modified_after_registration_fails(client, tmp_path):
    root = tmp_path / "drift-proj"
    root.mkdir()
    (root / "main.py").write_bytes(b"x = 1\n")

    pid = _register(client, root)
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "main.py"
    ) is True

    (root / "main.py").write_bytes(b"x = 2\n")
    assert ingestion.verify_manifest_entry(
        config.WORKSPACE_DIR, pid, "main.py"
    ) is False


@pytest.mark.skipif(os.name != "nt", reason="Windows junction fixture")
def test_junction_traversal_prevented(client, tmp_path):
    root = tmp_path / "junction-proj"
    root.mkdir()
    (root / "real.py").write_bytes(b"R = 1\n")
    outside = tmp_path / "junction-outside"
    outside.mkdir()
    (outside / "secret.py").write_bytes(b"SECRET = 1\n")

    link = root / "link"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        pytest.skip(
            "cannot create junction fixture: "
            f"{result.stderr or result.stdout}"
        )
    try:
        pid = _register(client, root)
        manifest = _read(pid)
        assert [e.source_rel_path for e in manifest.files] == ["real.py"]
        assert ingestion.verify_manifest_entry(
            config.WORKSPACE_DIR, pid, "link/secret.py"
        ) is False
    finally:
        try:
            os.rmdir(link)
        except OSError:
            pass


def test_file_growth_cannot_bypass_read_cap(client, tmp_path, monkeypatch):
    root = tmp_path / "growth-proj"
    root.mkdir()
    (root / "grow.py").write_bytes(b"123456")

    real_fstat = os.fstat

    def lying_fstat(fd):
        stat_result = real_fstat(fd)
        if stat_result.st_size == 6:
            # Simulate a size that was true at check time; the file grew.
            return SimpleNamespace(st_size=4)
        return stat_result

    monkeypatch.setattr(ingestion.os, "fstat", lying_fstat)

    pid = _register(client, root)
    manifest = _read(pid)
    assert "grow.py" not in [e.source_rel_path for e in manifest.files]
    assert manifest.truncated is True


def test_unreadable_file_marks_truncated(client, tmp_path, monkeypatch):
    root = tmp_path / "unreadable-proj"
    root.mkdir()
    (root / "a.py").write_bytes(b"A = 1\n")
    (root / "b.py").write_bytes(b"B = 2\n")

    real_read_and_hash = ingestion._read_and_hash_bounded

    def failing_read_and_hash(path, limit):
        if Path(path).name == "b.py":
            raise OSError("simulated unreadable file")
        return real_read_and_hash(path, limit)

    monkeypatch.setattr(
        ingestion, "_read_and_hash_bounded", failing_read_and_hash
    )

    pid = _register(client, root)
    manifest = _read(pid)
    assert [e.source_rel_path for e in manifest.files] == ["a.py"]
    assert manifest.truncated is True


def test_source_write_failure_leaves_no_manifest(client, monkeypatch):
    real_write_bytes = Path.write_bytes

    def failing_write_bytes(self, data):
        if self.name == "boom.py":
            raise OSError("simulated source write failure")
        return real_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", failing_write_bytes)
    res = client.post(
        "/api/projects/upload",
        files=[("files", ("p/boom.py", b"x"))],
    )
    assert res.status_code == 500
    assert list(config.WORKSPACE_DIR.iterdir()) == []


def test_case_insensitive_upload_collisions_are_deterministic(client):
    pid = _upload(client, [("p/A.py", b"one"), ("p/a.py", b"two")])
    manifest = _read(pid)
    aliases = [
        e for e in manifest.files if e.source_rel_path.casefold() == "a.py"
    ]
    if os.path.normcase("A") == os.path.normcase("a"):
        assert len(aliases) == 1
        assert aliases[0].source_rel_path == "a.py"
        assert aliases[0].sha256 == _sha256(b"two")
    else:
        assert {e.source_rel_path for e in aliases} == {"A.py", "a.py"}
