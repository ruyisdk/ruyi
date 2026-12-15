"""Tests for integration state persistence."""

import hashlib
import json
import pathlib

import pytest

from ruyi.ruyipkg.integrations.model import (
    IntegrationSnapshot,
    PublishedFile,
    SnapshotFile,
)
from ruyi.ruyipkg.integrations.state import (
    IntegrationStateStore,
    snapshot_id_for,
)


def _snapshot(
    snapshot_id: str,
    *,
    files: tuple[SnapshotFile, ...] = (),
    version: str = "1.0",
) -> IntegrationSnapshot:
    return IntegrationSnapshot(
        snapshot_id=snapshot_id,
        repo_id="repo",
        category="toolchain",
        name="gcc",
        version=version,
        host="riscv64-unknown-linux-gnu",
        files=files,
    )


def _file_entry(hash_value: str) -> SnapshotFile:
    return SnapshotFile(
        hook_id="desktop",
        kind="launcher",
        logical_key="desktop",
        base="data_home",
        relative_path="applications/foo.desktop",
        representation="file",
        hash=hash_value,
        executable=True,
    )


def _symlink_entry(target: str) -> SnapshotFile:
    return SnapshotFile(
        hook_id="desktop",
        kind="launcher",
        logical_key="icon",
        base="data_home",
        relative_path="icons/foo.png",
        representation="symlink",
        hash=hashlib.sha256(target.encode("utf-8")).hexdigest(),
        target=target,
    )


def test_snapshot_id_is_sha256_of_installation_key() -> None:
    key = "repo/toolchain/gcc/1.0/riscv64-unknown-linux-gnu"
    assert snapshot_id_for(key) == hashlib.sha256(key.encode("utf-8")).hexdigest()


def test_snapshot_round_trip_for_file_and_symlink(tmp_path: pathlib.Path) -> None:
    store = IntegrationStateStore(tmp_path)
    content = b"[Desktop Entry]\n"
    blob_hash = hashlib.sha256(content).hexdigest()
    store.save_blob(content)
    snapshot_id = snapshot_id_for("install-key")
    snapshot = _snapshot(
        snapshot_id,
        files=(
            _file_entry(blob_hash),
            _symlink_entry("../share/foo.png"),
        ),
    )

    store.save_snapshot(snapshot)

    assert store.load_snapshot(snapshot_id) == snapshot
    snapshot_path = tmp_path / "integrations" / "snapshots" / f"{snapshot_id}.json"
    assert snapshot_path.is_file()
    raw = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["repo_id"] == "repo"
    assert raw["category"] == "toolchain"
    assert raw["name"] == "gcc"
    assert raw["version"] == "1.0"
    assert raw["host"] == "riscv64-unknown-linux-gnu"
    assert raw["files"] == [
        {
            "hook_id": "desktop",
            "kind": "launcher",
            "logical_key": "desktop",
            "base": "data_home",
            "relative_path": "applications/foo.desktop",
            "representation": "file",
            "hash": blob_hash,
            "executable": True,
            "target": None,
        },
        {
            "hook_id": "desktop",
            "kind": "launcher",
            "logical_key": "icon",
            "base": "data_home",
            "relative_path": "icons/foo.png",
            "representation": "symlink",
            "hash": hashlib.sha256(b"../share/foo.png").hexdigest(),
            "executable": False,
            "target": "../share/foo.png",
        },
    ]


def test_load_missing_snapshot_returns_none(tmp_path: pathlib.Path) -> None:
    store = IntegrationStateStore(tmp_path)
    assert store.load_snapshot(snapshot_id_for("missing")) is None


def test_blob_content_addressing_and_reuse(tmp_path: pathlib.Path) -> None:
    store = IntegrationStateStore(tmp_path)
    content = b"hello world"
    expected_hash = hashlib.sha256(content).hexdigest()

    digest = store.save_blob(content)
    assert digest == expected_hash
    blob_path = tmp_path / "integrations" / "blobs" / expected_hash
    assert blob_path.is_file()
    assert store.load_blob(expected_hash) == content

    mtime_before = blob_path.stat().st_mtime_ns
    inode_before = blob_path.stat().st_ino
    assert store.save_blob(content) == expected_hash
    assert blob_path.stat().st_mtime_ns == mtime_before
    assert blob_path.stat().st_ino == inode_before


def test_save_snapshot_atomically_replaces_existing_file(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path)
    snapshot_id = snapshot_id_for("install-key")
    snapshot_path = tmp_path / "integrations" / "snapshots" / f"{snapshot_id}.json"
    snapshot_path.parent.mkdir(parents=True)
    snapshot_path.write_text("old contents", encoding="utf-8")

    first = _snapshot(snapshot_id, version="1.0")
    store.save_snapshot(first)
    assert store.load_snapshot(snapshot_id) == first

    second = _snapshot(snapshot_id, version="2.0")
    store.save_snapshot(second)
    assert store.load_snapshot(snapshot_id) == second

    leftover = [
        path.name
        for path in snapshot_path.parent.iterdir()
        if path.name != f"{snapshot_id}.json"
    ]
    assert leftover == []


def test_save_snapshot_preserves_existing_file_when_replace_fails(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = IntegrationStateStore(tmp_path)
    snapshot_id = snapshot_id_for("install-key")
    original = _snapshot(snapshot_id, version="1.0")
    store.save_snapshot(original)

    def _fail_replace(src: str, dst: str) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(
        "ruyi.ruyipkg.integrations.state.os.replace",
        _fail_replace,
    )
    with pytest.raises(OSError):
        store.save_snapshot(_snapshot(snapshot_id, version="2.0"))

    assert store.load_snapshot(snapshot_id) == original
    snapshot_dir = tmp_path / "integrations" / "snapshots"
    assert [path.name for path in snapshot_dir.iterdir()] == [f"{snapshot_id}.json"]


def test_delete_snapshot_removes_file_and_is_idempotent(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path)
    snapshot_id = snapshot_id_for("install-key")
    store.save_snapshot(_snapshot(snapshot_id))

    store.delete_snapshot(snapshot_id)
    assert store.load_snapshot(snapshot_id) is None

    store.delete_snapshot(snapshot_id)


def test_replacing_snapshot_prunes_unreferenced_blobs(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path)
    old_blob = store.save_blob(b"old")
    shared_blob = store.save_blob(b"shared")
    snapshot_id = snapshot_id_for("install-key")
    blobs_dir = tmp_path / "integrations" / "blobs"

    store.save_snapshot(
        _snapshot(
            snapshot_id,
            files=(_file_entry(old_blob), _file_entry(shared_blob)),
        )
    )
    assert (blobs_dir / old_blob).is_file()

    new_blob = store.save_blob(b"new")
    store.save_snapshot(
        _snapshot(
            snapshot_id,
            files=(_file_entry(new_blob), _file_entry(shared_blob)),
        )
    )

    assert not (blobs_dir / old_blob).exists()
    assert (blobs_dir / new_blob).is_file()
    assert (blobs_dir / shared_blob).is_file()


def test_deleting_snapshot_prunes_blobs_not_referenced_elsewhere(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path)
    unique_blob = store.save_blob(b"unique")
    shared_blob = store.save_blob(b"shared")
    first_id = snapshot_id_for("first")
    second_id = snapshot_id_for("second")
    blobs_dir = tmp_path / "integrations" / "blobs"

    store.save_snapshot(
        _snapshot(
            first_id,
            files=(_file_entry(unique_blob), _file_entry(shared_blob)),
        )
    )
    store.save_snapshot(_snapshot(second_id, files=(_file_entry(shared_blob),)))

    store.delete_snapshot(first_id)

    assert not (blobs_dir / unique_blob).exists()
    assert (blobs_dir / shared_blob).is_file()
    assert store.load_snapshot(second_id) is not None


def test_published_files_round_trip_for_file_and_symlink(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path)
    file_hash = hashlib.sha256(b"content").hexdigest()
    target = "../share/foo.png"
    symlink_hash = hashlib.sha256(target.encode("utf-8")).hexdigest()
    published = {
        "/usr/share/applications/foo.desktop": PublishedFile(
            snapshot_id=snapshot_id_for("install-key"),
            hook_id="desktop",
            kind="launcher",
            logical_key="desktop",
            representation="file",
            hash=file_hash,
        ),
        "/usr/share/icons/foo.png": PublishedFile(
            snapshot_id=snapshot_id_for("install-key"),
            hook_id="desktop",
            kind="launcher",
            logical_key="icon",
            representation="symlink",
            hash=symlink_hash,
        ),
    }

    store.save_published_files(published)

    assert store.load_published_files() == published
    record_path = tmp_path / "integrations" / "published-files.json"
    assert record_path.is_file()
    raw = json.loads(record_path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["files"] == {
        "/usr/share/applications/foo.desktop": {
            "snapshot_id": snapshot_id_for("install-key"),
            "hook_id": "desktop",
            "kind": "launcher",
            "logical_key": "desktop",
            "representation": "file",
            "hash": file_hash,
        },
        "/usr/share/icons/foo.png": {
            "snapshot_id": snapshot_id_for("install-key"),
            "hook_id": "desktop",
            "kind": "launcher",
            "logical_key": "icon",
            "representation": "symlink",
            "hash": symlink_hash,
        },
    }


def test_load_missing_published_files_returns_empty_mapping(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path)
    assert store.load_published_files() == {}


def test_save_published_files_atomically_replaces_existing_file(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = IntegrationStateStore(tmp_path)
    original = {
        "/usr/share/applications/foo.desktop": PublishedFile(
            snapshot_id=snapshot_id_for("install-key"),
            hook_id="desktop",
            kind="launcher",
            logical_key="desktop",
            representation="file",
            hash=hashlib.sha256(b"old").hexdigest(),
        )
    }
    store.save_published_files(original)

    def _fail_replace(src: str, dst: str) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(
        "ruyi.ruyipkg.integrations.state.os.replace",
        _fail_replace,
    )
    with pytest.raises(OSError):
        store.save_published_files({})

    assert store.load_published_files() == original
    state_dir = tmp_path / "integrations"
    assert [path.name for path in state_dir.iterdir()] == ["published-files.json"]
