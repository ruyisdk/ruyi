"""Conflict checking and atomic publication of integration managed files."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import difflib
import hashlib
import os
import pathlib
import secrets
import stat
import tempfile

from .model import PublishedFile, RepresentationKind, SnapshotFile
from .state import IntegrationStateStore


@dataclass(frozen=True)
class ManagedFileConflict:
    path: pathlib.Path
    reason: str
    expected: str | None
    actual: str | None
    diff: str | None


class IntegrationConflictError(Exception):
    def __init__(self, conflicts: Sequence[ManagedFileConflict]) -> None:
        self.conflicts = tuple(conflicts)
        super().__init__(_format_conflicts(self.conflicts))


def _format_conflicts(conflicts: Sequence[ManagedFileConflict]) -> str:
    lines = ["integration managed file conflicts detected:"]
    for conflict in conflicts:
        lines.append(f"  {conflict.path}: {conflict.reason}")
        if conflict.expected is not None:
            lines.append(f"    expected: {conflict.expected}")
        if conflict.actual is not None:
            lines.append(f"    actual: {conflict.actual}")
        if conflict.diff:
            lines.append(conflict.diff.rstrip("\n"))
    return "\n".join(lines)


@dataclass(frozen=True)
class _ExistingPath:
    kind: str
    mode: int = 0
    content: bytes | None = None
    target: str | None = None
    digest: str | None = None


@dataclass(frozen=True)
class _ExpectedFile:
    representation: RepresentationKind
    hash: str
    target: str | None = None
    content: bytes | None = None


def _inspect_path(path: pathlib.Path) -> _ExistingPath | None:
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.readlink(path)
        except FileNotFoundError:
            return None
        digest = hashlib.sha256(target.encode("utf-8")).hexdigest()
        return _ExistingPath(
            kind="symlink",
            mode=st.st_mode,
            target=target,
            digest=digest,
        )
    if stat.S_ISREG(st.st_mode):
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            return None
        digest = hashlib.sha256(content).hexdigest()
        return _ExistingPath(
            kind="file",
            mode=st.st_mode,
            content=content,
            digest=digest,
        )
    if stat.S_ISDIR(st.st_mode):
        return _ExistingPath(kind="directory", mode=st.st_mode)
    return _ExistingPath(kind="other", mode=st.st_mode)


def _load_blob_bytes(
    digest: str,
    blobs: Mapping[str, bytes],
    store: IntegrationStateStore,
) -> bytes | None:
    content = blobs.get(digest)
    if content is not None:
        return content
    try:
        return store.load_blob(digest)
    except (OSError, ValueError):
        return None


def _find_record_snapshot_file(
    store: IntegrationStateStore,
    record: PublishedFile,
) -> SnapshotFile | None:
    try:
        snapshot = store.load_snapshot(record.snapshot_id)
    except (OSError, ValueError):
        return None
    if snapshot is None:
        return None
    for entry in snapshot.files:
        if (
            entry.hook_id == record.hook_id
            and entry.kind == record.kind
            and entry.logical_key == record.logical_key
            and entry.representation == record.representation
            and entry.hash == record.hash
        ):
            return entry
    return None


def _expected_for_record(
    record: PublishedFile,
    blobs: Mapping[str, bytes],
    store: IntegrationStateStore,
) -> _ExpectedFile:
    snapshot_file = _find_record_snapshot_file(store, record)
    target = snapshot_file.target if snapshot_file is not None else None
    content = None
    if record.representation == "file":
        content = _load_blob_bytes(record.hash, blobs, store)
    return _ExpectedFile(
        representation=record.representation,
        hash=record.hash,
        target=target,
        content=content,
    )


def _describe_file(digest: str, content: bytes | None) -> str:
    if content is not None:
        return f"file sha256={digest} size={len(content)}"
    return f"file sha256={digest}"


def _describe_expected_full(expected: _ExpectedFile) -> str:
    if expected.representation == "file":
        return _describe_file(expected.hash, expected.content)
    if expected.target is not None:
        return f"symlink -> {expected.target}"
    return f"symlink sha256={expected.hash}"


def _describe_actual_full(node: _ExistingPath) -> str:
    if node.kind == "file":
        return _describe_file(node.digest or "", node.content)
    if node.kind == "symlink":
        return f"symlink -> {node.target}"
    return node.kind


def _is_text_bytes(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _split_diff_lines(data: bytes) -> list[str]:
    text = data.decode("utf-8")
    if not text:
        return []
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += "\n"
    return lines


def _make_unified_diff(
    expected: bytes,
    actual: bytes,
    path: pathlib.Path,
) -> str | None:
    if not (_is_text_bytes(expected) and _is_text_bytes(actual)):
        return None
    expected_lines = _split_diff_lines(expected)
    actual_lines = _split_diff_lines(actual)
    diff = "".join(
        difflib.unified_diff(
            expected_lines,
            actual_lines,
            fromfile=f"expected/{path.name}",
            tofile=f"actual/{path.name}",
        )
    )
    return diff or None


def _check_recorded_path(
    path: pathlib.Path,
    record: PublishedFile,
    node: _ExistingPath | None,
    blobs: Mapping[str, bytes],
    store: IntegrationStateStore,
) -> ManagedFileConflict | None:
    if node is None:
        return None
    expected = _expected_for_record(record, blobs, store)
    if node.kind != record.representation:
        return ManagedFileConflict(
            path=path,
            reason="managed file type changed",
            expected=_describe_expected_full(expected),
            actual=_describe_actual_full(node),
            diff=None,
        )
    if record.representation == "file":
        if node.digest == record.hash:
            return None
        diff = None
        if expected.content is not None and node.content is not None:
            diff = _make_unified_diff(expected.content, node.content, path)
        return ManagedFileConflict(
            path=path,
            reason="managed file content changed",
            expected=_describe_file(expected.hash, expected.content),
            actual=_describe_file(node.digest or "", node.content),
            diff=diff,
        )

    if node.digest == record.hash:
        return None
    expected_target = expected.target
    if expected_target is None:
        expected_target = f"sha256={expected.hash}"
    return ManagedFileConflict(
        path=path,
        reason="managed symlink target changed",
        expected=expected_target,
        actual=node.target or "",
        diff=None,
    )


def _normalize_desired(
    desired: Mapping[pathlib.Path, SnapshotFile],
    data_home: pathlib.Path,
) -> dict[pathlib.Path, SnapshotFile]:
    normalized: dict[pathlib.Path, SnapshotFile] = {}
    base = pathlib.Path(os.path.abspath(data_home))
    for key, entry in desired.items():
        candidate = pathlib.Path(key)
        if not candidate.is_absolute():
            candidate = base / candidate
        destination = pathlib.Path(os.path.abspath(candidate))
        if destination in normalized:
            raise ValueError(f"duplicate managed destination: {destination}")
        normalized[destination] = entry
    return normalized


def _same_snapshot_entry(left: SnapshotFile, right: SnapshotFile) -> bool:
    return (
        left.hook_id == right.hook_id
        and left.kind == right.kind
        and left.logical_key == right.logical_key
        and left.base == right.base
        and left.relative_path == right.relative_path
        and left.representation == right.representation
        and left.hash == right.hash
        and left.target == right.target
    )


def _resolve_snapshot_id(
    store: IntegrationStateStore,
    entry: SnapshotFile,
    existing: PublishedFile | None,
) -> str:
    exact_matches: list[str] = []
    loose_matches: list[str] = []
    if store.snapshots_dir.is_dir():
        for snapshot_path in sorted(store.snapshots_dir.glob("*.json")):
            try:
                snapshot = store.load_snapshot(snapshot_path.stem)
            except (OSError, ValueError):
                continue
            if snapshot is None:
                continue
            if entry in snapshot.files:
                exact_matches.append(snapshot.snapshot_id)
            elif any(
                _same_snapshot_entry(candidate, entry) for candidate in snapshot.files
            ):
                loose_matches.append(snapshot.snapshot_id)
    preferred = existing.snapshot_id if existing is not None else None
    for candidates in (exact_matches, loose_matches):
        if preferred is not None and preferred in candidates:
            return preferred
        if candidates:
            return candidates[0]
    if preferred is not None:
        return preferred
    return ""


def _cleanup_temporary_files(path: pathlib.Path) -> None:
    parent = path.parent
    try:
        if not parent.is_dir():
            return
        entries = list(parent.iterdir())
    except OSError:
        return
    prefix = f".{path.name}."
    for candidate in entries:
        name = candidate.name
        if not (name.startswith(prefix) and name.endswith(".tmp")):
            continue
        try:
            st = os.lstat(candidate)
            if stat.S_ISDIR(st.st_mode):
                continue
            candidate.unlink()
        except OSError:
            pass


def _atomic_write_file(
    path: pathlib.Path,
    content: bytes,
    executable: bool,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o755 if executable else 0o644)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _atomic_write_symlink(path: pathlib.Path, target: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        tmp_path = path.parent / (f".{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            os.symlink(target, tmp_path)
            break
        except FileExistsError:
            continue
    try:
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _already_matches(node: _ExistingPath | None, entry: SnapshotFile) -> bool:
    if node is None:
        return False
    if entry.representation == "file":
        if node.kind != "file":
            return False
        if node.digest != entry.hash:
            return False
        return bool(node.mode & 0o111) == entry.executable
    if node.kind != "symlink":
        return False
    return node.target == entry.target


@dataclass(frozen=True)
class _SyncPlan:
    desired_paths: dict[pathlib.Path, SnapshotFile]
    record: dict[str, PublishedFile]
    record_paths: dict[pathlib.Path, PublishedFile]
    stale_paths: list[pathlib.Path]


def _plan_sync(
    desired: Mapping[pathlib.Path, SnapshotFile],
    store: IntegrationStateStore,
    blobs: Mapping[str, bytes],
    data_home: pathlib.Path,
) -> _SyncPlan:
    desired_paths = _normalize_desired(desired, data_home)
    record = store.load_published_files()
    record_paths = {
        pathlib.Path(os.path.abspath(path)): entry for path, entry in record.items()
    }

    conflicts: list[ManagedFileConflict] = []
    for destination in sorted(desired_paths, key=str):
        entry = desired_paths[destination]
        node = _inspect_path(destination)
        # A crash after publication but before updating published-files.json
        # leaves an on-disk representation that already matches the desired
        # snapshot entry. Accept that as an interrupted sync and finish
        # recording it instead of reporting a collision.
        if node is not None and _already_matches(node, entry):
            continue
        existing = record_paths.get(destination)
        if existing is None:
            if node is not None:
                conflicts.append(
                    ManagedFileConflict(
                        path=destination,
                        reason="unmanaged path exists",
                        expected=None,
                        actual=_describe_actual_full(node),
                        diff=None,
                    )
                )
        else:
            conflict = _check_recorded_path(
                destination,
                existing,
                node,
                blobs,
                store,
            )
            if conflict is not None:
                conflicts.append(conflict)

    stale_paths = sorted(
        (path for path in record_paths if path not in desired_paths),
        key=str,
    )
    for stale_path in stale_paths:
        existing = record_paths[stale_path]
        node = _inspect_path(stale_path)
        conflict = _check_recorded_path(
            stale_path,
            existing,
            node,
            blobs,
            store,
        )
        if conflict is not None:
            conflicts.append(conflict)

    if conflicts:
        conflicts.sort(key=lambda conflict: str(conflict.path))
        raise IntegrationConflictError(conflicts)

    return _SyncPlan(
        desired_paths=desired_paths,
        record=record,
        record_paths=record_paths,
        stale_paths=stale_paths,
    )


def preflight_managed_files(
    desired: Mapping[pathlib.Path, SnapshotFile],
    store: IntegrationStateStore,
    blobs: Mapping[str, bytes],
    data_home: pathlib.Path,
) -> None:
    """Check managed-file conflicts without changing any files or records."""
    _plan_sync(desired, store, blobs, data_home)


def sync_managed_files(
    desired: Mapping[pathlib.Path, SnapshotFile],
    store: IntegrationStateStore,
    blobs: Mapping[str, bytes],
    data_home: pathlib.Path,
) -> None:
    """Publish desired managed files after checking all destinations."""
    plan = _plan_sync(desired, store, blobs, data_home)
    desired_paths = plan.desired_paths
    record = plan.record
    record_paths = plan.record_paths
    stale_paths = plan.stale_paths

    new_record: dict[str, PublishedFile] = {}
    for destination in sorted(desired_paths, key=str):
        entry = desired_paths[destination]
        existing = record_paths.get(destination)
        snapshot_id = _resolve_snapshot_id(store, entry, existing)
        new_record[str(destination)] = PublishedFile(
            snapshot_id=snapshot_id,
            hook_id=entry.hook_id,
            kind=entry.kind,
            logical_key=entry.logical_key,
            representation=entry.representation,
            hash=entry.hash,
        )

    touched_paths = set(desired_paths)
    touched_paths.update(stale_paths)
    for path in sorted(touched_paths, key=str):
        _cleanup_temporary_files(path)

    for destination in sorted(desired_paths, key=str):
        entry = desired_paths[destination]
        node = _inspect_path(destination)
        if _already_matches(node, entry):
            continue
        if entry.representation == "file":
            content = _load_blob_bytes(entry.hash, blobs, store)
            if content is None:
                raise ValueError(
                    f"missing blob for managed file {destination}: {entry.hash}"
                )
            _atomic_write_file(destination, content, entry.executable)
        else:
            target = entry.target
            if target is None:
                raise ValueError(
                    f"missing symlink target for managed file {destination}"
                )
            _atomic_write_symlink(destination, target)

    for stale_path in stale_paths:
        node = _inspect_path(stale_path)
        if node is not None:
            stale_path.unlink()

    if new_record != record:
        store.save_published_files(new_record)
