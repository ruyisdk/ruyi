"""Tests for managed integration file synchronization."""

import hashlib
import os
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
from ruyi.ruyipkg.integrations.sync import (
    IntegrationConflictError,
    sync_managed_files,
)


def _file_entry(
    relative_path: str,
    content: bytes,
    *,
    executable: bool = False,
    key: str | None = None,
) -> SnapshotFile:
    return SnapshotFile(
        hook_id="desktop",
        kind="launcher",
        logical_key=key or relative_path,
        base="data_home",
        relative_path=relative_path,
        representation="file",
        hash=hashlib.sha256(content).hexdigest(),
        executable=executable,
    )


def _symlink_entry(relative_path: str, target: str) -> SnapshotFile:
    return SnapshotFile(
        hook_id="desktop",
        kind="launcher",
        logical_key=relative_path,
        base="data_home",
        relative_path=relative_path,
        representation="symlink",
        hash=hashlib.sha256(target.encode("utf-8")).hexdigest(),
        target=target,
    )


def _save_snapshot(
    store: IntegrationStateStore,
    snapshot_key: str,
    entries: tuple[SnapshotFile, ...],
) -> str:
    snapshot_id = snapshot_id_for(snapshot_key)
    store.save_snapshot(
        IntegrationSnapshot(
            snapshot_id=snapshot_id,
            repo_id="repo",
            category="toolchain",
            name="gcc",
            version="1.0",
            host="riscv64-unknown-linux-gnu",
            files=entries,
        )
    )
    return snapshot_id


def _publish_files(
    store: IntegrationStateStore,
    blobs: dict[str, bytes],
    entries: tuple[SnapshotFile, ...],
    *,
    snapshot_key: str = "install-key",
) -> dict[pathlib.Path, SnapshotFile]:
    _save_snapshot(store, snapshot_key, entries)
    desired = {}
    for entry in entries:
        if entry.representation == "file":
            content = blobs[entry.hash]
            store.save_blob(content)
        else:
            content = (entry.target or "").encode("utf-8")
        desired[pathlib.Path(entry.relative_path)] = entry
    return desired


def _record_for(
    snapshot_id: str,
    entry: SnapshotFile,
) -> PublishedFile:
    return PublishedFile(
        snapshot_id=snapshot_id,
        hook_id=entry.hook_id,
        kind=entry.kind,
        logical_key=entry.logical_key,
        representation=entry.representation,
        hash=entry.hash,
    )


def test_unmanaged_destination_is_a_conflict_without_mutation(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    destination = data_home / "applications" / "foo.desktop"
    destination.parent.mkdir(parents=True)
    destination.write_text("not ours\n", encoding="utf-8")

    content = b"[Desktop Entry]\nName=Foo\n"
    entry = _file_entry("applications/foo.desktop", content)
    desired = _publish_files(store, {entry.hash: content}, (entry,))

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files(desired, store, {entry.hash: content}, data_home)

    conflicts = exc_info.value.conflicts
    assert len(conflicts) == 1
    assert conflicts[0].path == destination
    assert "unmanaged" in conflicts[0].reason
    assert conflicts[0].expected is None
    assert conflicts[0].diff is None
    assert destination.read_text(encoding="utf-8") == "not ours\n"
    assert store.load_published_files() == {}


def test_changed_text_file_without_trailing_newline_has_well_formed_diff(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    original = b"line one\nline two"
    entry = _file_entry("applications/foo.desktop", original)
    blobs = {entry.hash: original}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "applications" / "foo.desktop"
    destination.write_bytes(b"line one\nline changed")

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files(desired, store, blobs, data_home)

    diff = exc_info.value.conflicts[0].diff
    assert diff is not None
    assert "-line two\n" in diff
    assert "+line changed\n" in diff
    assert "-line two+line changed" not in diff
    assert diff.endswith("\n")
    assert all(
        line.startswith(("---", "+++", "@@", "-", "+", " "))
        for line in diff.splitlines()
    )


def test_changed_text_file_conflict_reports_unified_diff_without_mutation(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    original = b"line one\nline two\n"
    entry = _file_entry("applications/foo.desktop", original)
    blobs = {entry.hash: original}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "applications" / "foo.desktop"
    record_before = store.load_published_files()

    destination.write_text("line one\nline changed\n", encoding="utf-8")
    changed_before = destination.read_bytes()

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files(desired, store, blobs, data_home)

    conflict = exc_info.value.conflicts[0]
    assert conflict.path == destination
    assert "changed" in conflict.reason
    assert conflict.diff is not None
    assert "-line two" in conflict.diff
    assert "+line changed" in conflict.diff
    assert entry.hash in (conflict.expected or "")
    assert f"size={len(original)}" in (conflict.expected or "")
    actual_hash = hashlib.sha256(changed_before).hexdigest()
    assert actual_hash in (conflict.actual or "")
    assert f"size={len(changed_before)}" in (conflict.actual or "")
    assert destination.read_bytes() == changed_before
    assert store.load_published_files() == record_before


def test_changed_symlink_target_conflict_reports_targets(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    entry = _symlink_entry("icons/foo.png", "../share/foo.png")
    blobs: dict[str, bytes] = {}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "icons" / "foo.png"
    assert destination.is_symlink()
    record_before = store.load_published_files()

    destination.unlink()
    destination.symlink_to("../share/elsewhere.png")

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files(desired, store, blobs, data_home)

    conflict = exc_info.value.conflicts[0]
    assert conflict.path == destination
    assert "changed" in conflict.reason
    assert conflict.expected == "../share/foo.png"
    assert conflict.actual == "../share/elsewhere.png"
    assert conflict.diff is None
    assert os.readlink(destination) == "../share/elsewhere.png"
    assert store.load_published_files() == record_before


def test_file_symlink_type_change_conflict_reports_types(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    content = b"payload\n"
    entry = _file_entry("applications/foo.desktop", content)
    blobs = {entry.hash: content}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "applications" / "foo.desktop"
    record_before = store.load_published_files()

    destination.unlink()
    destination.symlink_to("somewhere")

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files(desired, store, blobs, data_home)

    conflict = exc_info.value.conflicts[0]
    assert conflict.path == destination
    assert "type" in conflict.reason
    assert "file" in (conflict.expected or "")
    assert "symlink" in (conflict.actual or "")
    assert conflict.diff is None
    assert destination.is_symlink()
    assert store.load_published_files() == record_before


def test_binary_file_conflict_reports_hashes_and_sizes_without_diff(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    original = b"\x00\x01\xffbinary payload"
    entry = _file_entry("icons/foo.bin", original)
    blobs = {entry.hash: original}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "icons" / "foo.bin"
    changed = b"\xfe\x00different bytes"
    destination.write_bytes(changed)

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files(desired, store, blobs, data_home)

    conflict = exc_info.value.conflicts[0]
    actual_hash = hashlib.sha256(changed).hexdigest()
    assert conflict.diff is None
    assert entry.hash in (conflict.expected or "")
    assert f"size={len(original)}" in (conflict.expected or "")
    assert actual_hash in (conflict.actual or "")
    assert f"size={len(changed)}" in (conflict.actual or "")
    assert destination.read_bytes() == changed


def test_conflict_preflight_checks_every_path_before_mutating_anything(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    unmanaged = data_home / "applications" / "unmanaged.desktop"
    unmanaged.parent.mkdir(parents=True)
    unmanaged.write_text("keep me\n", encoding="utf-8")

    old_content = b"old\n"
    old_entry = _file_entry("applications/changed.desktop", old_content)
    old_blobs = {old_entry.hash: old_content}
    old_desired = _publish_files(store, old_blobs, (old_entry,))
    sync_managed_files(old_desired, store, old_blobs, data_home)
    changed_path = data_home / "applications" / "changed.desktop"
    changed_path.write_text("edited\n", encoding="utf-8")

    new_content = b"new\n"
    new_entry = _file_entry("applications/new.desktop", new_content)
    unmanaged_entry = _file_entry("applications/unmanaged.desktop", b"desired\n")
    blobs = {
        old_entry.hash: old_content,
        new_entry.hash: new_content,
        unmanaged_entry.hash: b"desired\n",
    }
    _save_snapshot(
        store,
        "install-key",
        (old_entry, new_entry, unmanaged_entry),
    )
    desired = {
        pathlib.Path("applications/changed.desktop"): old_entry,
        pathlib.Path("applications/new.desktop"): new_entry,
        pathlib.Path("applications/unmanaged.desktop"): unmanaged_entry,
    }
    record_before = store.load_published_files()

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files(desired, store, blobs, data_home)

    conflict_paths = {conflict.path for conflict in exc_info.value.conflicts}
    assert conflict_paths == {unmanaged, changed_path}
    assert not (data_home / "applications" / "new.desktop").exists()
    assert unmanaged.read_text(encoding="utf-8") == "keep me\n"
    assert changed_path.read_text(encoding="utf-8") == "edited\n"
    assert store.load_published_files() == record_before


def test_changed_stale_path_is_a_conflict_without_mutation(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    original = b"original\n"
    entry = _file_entry("applications/foo.desktop", original)
    blobs = {entry.hash: original}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "applications" / "foo.desktop"
    destination.write_text("modified\n", encoding="utf-8")
    record_before = store.load_published_files()

    with pytest.raises(IntegrationConflictError) as exc_info:
        sync_managed_files({}, store, blobs, data_home)

    conflict = exc_info.value.conflicts[0]
    assert conflict.path == destination
    assert "changed" in conflict.reason
    assert conflict.diff is not None
    assert "-original" in conflict.diff
    assert "+modified" in conflict.diff
    assert destination.read_text(encoding="utf-8") == "modified\n"
    assert store.load_published_files() == record_before


def test_changing_data_home_removes_old_published_path_only(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    old_data_home = tmp_path / "old-data"
    new_data_home = tmp_path / "new-data"
    content = b"[Desktop Entry]\n"
    entry = _file_entry("applications/foo.desktop", content)
    blobs = {entry.hash: content}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, old_data_home)

    old_destination = old_data_home / "applications" / "foo.desktop"
    unrelated = old_data_home / "applications" / "unrelated.desktop"
    unrelated.write_text("unrelated\n", encoding="utf-8")
    assert old_destination.is_file()

    sync_managed_files(desired, store, blobs, new_data_home)

    new_destination = new_data_home / "applications" / "foo.desktop"
    assert new_destination.read_bytes() == content
    assert not old_destination.exists()
    assert unrelated.read_text(encoding="utf-8") == "unrelated\n"
    record = store.load_published_files()
    assert set(record) == {str(new_destination)}
    assert record[str(new_destination)] == _record_for(
        snapshot_id_for("install-key"),
        entry,
    )


def test_atomic_create_replace_remove_and_temp_cleanup(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    original = b"#!/bin/sh\necho old\n"
    first_entry = _file_entry(
        "applications/foo.desktop",
        original,
        executable=True,
    )
    first_blobs = {first_entry.hash: original}
    first_desired = _publish_files(store, first_blobs, (first_entry,))
    sync_managed_files(first_desired, store, first_blobs, data_home)
    destination = data_home / "applications" / "foo.desktop"
    assert destination.read_bytes() == original
    assert destination.stat().st_mode & 0o111

    second_content = b"#!/bin/sh\necho new\n"
    second_entry = _file_entry(
        "applications/foo.desktop",
        second_content,
        executable=True,
    )
    blobs = {second_entry.hash: second_content, first_entry.hash: original}
    desired = _publish_files(
        store,
        blobs,
        (second_entry,),
        snapshot_key="install-key-v2",
    )
    leftover = destination.parent / f".{destination.name}.leftover.tmp"
    leftover.write_text("stale temp", encoding="utf-8")

    real_replace = os.replace

    def _fail_replace(src: str, dst: str) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(
        "ruyi.ruyipkg.integrations.sync.os.replace",
        _fail_replace,
    )
    with pytest.raises(OSError):
        sync_managed_files(desired, store, blobs, data_home)
    assert destination.read_bytes() == original
    assert not any(
        path.name.startswith(f".{destination.name}.") and path.name.endswith(".tmp")
        for path in destination.parent.iterdir()
    )

    monkeypatch.setattr("ruyi.ruyipkg.integrations.sync.os.replace", real_replace)
    sync_managed_files(desired, store, blobs, data_home)
    assert destination.read_bytes() == second_content
    assert destination.stat().st_mode & 0o111
    assert not leftover.exists()
    assert [path.name for path in destination.parent.iterdir()] == [destination.name]

    sync_managed_files({}, store, blobs, data_home)
    assert not destination.exists()
    assert store.load_published_files() == {}


def test_symlink_create_and_replace_use_atomic_rename(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    first = _symlink_entry("icons/foo.png", "../share/old.png")
    blobs: dict[str, bytes] = {}
    desired = _publish_files(store, blobs, (first,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "icons" / "foo.png"
    assert destination.is_symlink()
    assert os.readlink(destination) == "../share/old.png"

    second = _symlink_entry("icons/foo.png", "../share/new.png")
    _save_snapshot(store, "install-key-v2", (second,))
    sync_managed_files(
        {pathlib.Path("icons/foo.png"): second},
        store,
        blobs,
        data_home,
    )
    assert destination.is_symlink()
    assert os.readlink(destination) == "../share/new.png"
    assert [path.name for path in destination.parent.iterdir()] == [destination.name]


def test_idempotent_rerun_cleans_stale_record_entry(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    content = b"stable\n"
    entry = _file_entry("applications/foo.desktop", content)
    blobs = {entry.hash: content}
    desired = _publish_files(store, blobs, (entry,))
    sync_managed_files(desired, store, blobs, data_home)
    destination = data_home / "applications" / "foo.desktop"
    inode_before = destination.stat().st_ino
    mtime_before = destination.stat().st_mtime_ns

    record = store.load_published_files()
    stale_path = str(data_home / "applications" / "gone.desktop")
    record[stale_path] = PublishedFile(
        snapshot_id=snapshot_id_for("install-key"),
        hook_id="desktop",
        kind="launcher",
        logical_key="gone",
        representation="file",
        hash=hashlib.sha256(b"gone").hexdigest(),
    )
    store.save_published_files(record)

    sync_managed_files(desired, store, blobs, data_home)

    assert destination.stat().st_ino == inode_before
    assert destination.stat().st_mtime_ns == mtime_before
    record_after = store.load_published_files()
    assert set(record_after) == {str(destination)}

    sync_managed_files(desired, store, blobs, data_home)
    assert store.load_published_files() == record_after


def test_crash_after_writing_new_file_before_record_update_converges(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    content = b"new managed file\n"
    entry = _file_entry("applications/foo.desktop", content)
    blobs = {entry.hash: content}
    desired = _publish_files(store, blobs, (entry,))
    destination = data_home / "applications" / "foo.desktop"

    real_save = store.save_published_files

    def _fail_save(mapping: object) -> None:
        raise OSError("crash before record update")

    monkeypatch.setattr(store, "save_published_files", _fail_save)
    with pytest.raises(OSError, match="crash"):
        sync_managed_files(desired, store, blobs, data_home)
    assert destination.read_bytes() == content
    assert store.load_published_files() == {}

    monkeypatch.setattr(store, "save_published_files", real_save)
    sync_managed_files(desired, store, blobs, data_home)
    assert destination.read_bytes() == content
    record = store.load_published_files()
    assert record[str(destination)] == _record_for(
        snapshot_id_for("install-key"),
        entry,
    )


def test_crash_after_replacing_managed_file_before_record_update_converges(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    old_content = b"old\n"
    old_entry = _file_entry("applications/foo.desktop", old_content)
    old_blobs = {old_entry.hash: old_content}
    sync_managed_files(
        _publish_files(store, old_blobs, (old_entry,)),
        store,
        old_blobs,
        data_home,
    )
    destination = data_home / "applications" / "foo.desktop"
    assert destination.read_bytes() == old_content

    new_content = b"new\n"
    new_entry = _file_entry("applications/foo.desktop", new_content)
    blobs = {old_entry.hash: old_content, new_entry.hash: new_content}
    new_snapshot_id = _save_snapshot(store, "install-key-v2", (new_entry,))
    desired = {pathlib.Path("applications/foo.desktop"): new_entry}
    record_before = store.load_published_files()

    real_save = store.save_published_files

    def _fail_save(mapping: object) -> None:
        raise OSError("crash before record update")

    monkeypatch.setattr(store, "save_published_files", _fail_save)
    with pytest.raises(OSError, match="crash"):
        sync_managed_files(desired, store, blobs, data_home)
    assert destination.read_bytes() == new_content
    assert store.load_published_files() == record_before

    monkeypatch.setattr(store, "save_published_files", real_save)
    sync_managed_files(desired, store, blobs, data_home)
    assert destination.read_bytes() == new_content
    assert store.load_published_files()[str(destination)] == _record_for(
        new_snapshot_id,
        new_entry,
    )


def test_stale_record_entry_with_existing_matching_file_is_removed(
    tmp_path: pathlib.Path,
) -> None:
    store = IntegrationStateStore(tmp_path / "state")
    data_home = tmp_path / "data"
    kept_content = b"kept\n"
    removed_content = b"removed\n"
    kept_entry = _file_entry("applications/kept.desktop", kept_content)
    removed_entry = _file_entry("applications/removed.desktop", removed_content)
    blobs = {
        kept_entry.hash: kept_content,
        removed_entry.hash: removed_content,
    }
    entries = (kept_entry, removed_entry)
    desired = _publish_files(store, blobs, entries)
    sync_managed_files(desired, store, blobs, data_home)
    removed_path = data_home / "applications" / "removed.desktop"
    assert removed_path.is_file()

    sync_managed_files(
        {pathlib.Path("applications/kept.desktop"): kept_entry},
        store,
        blobs,
        data_home,
    )

    assert not removed_path.exists()
    assert (data_home / "applications" / "kept.desktop").read_bytes() == kept_content
    assert set(store.load_published_files()) == {
        str(data_home / "applications" / "kept.desktop")
    }
