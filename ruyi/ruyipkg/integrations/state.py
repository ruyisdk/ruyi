"""Persistence for integration snapshots and content-addressed blobs."""

from collections.abc import Mapping
import hashlib
import json
import os
import pathlib
import re
import tempfile
from typing import Any, cast

from .model import (
    IntegrationSnapshot,
    PublishedFile,
    RepresentationKind,
    SnapshotFile,
)

SCHEMA_VERSION = 1

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_SNAPSHOT_FIELDS = (
    "schema_version",
    "repo_id",
    "category",
    "name",
    "version",
    "host",
    "files",
)
_SNAPSHOT_FILE_FIELDS = (
    "hook_id",
    "kind",
    "logical_key",
    "base",
    "relative_path",
    "representation",
    "hash",
    "executable",
    "target",
)
_PUBLISHED_FILES_FIELDS = (
    "schema_version",
    "files",
)
_PUBLISHED_FILE_FIELDS = (
    "snapshot_id",
    "hook_id",
    "kind",
    "logical_key",
    "representation",
    "hash",
)


def snapshot_id_for(installation_key: str) -> str:
    """Return the snapshot ID derived from an installation key."""
    return hashlib.sha256(installation_key.encode("utf-8")).hexdigest()


def _validate_snapshot_id(snapshot_id: str) -> None:
    if not _HEX64_RE.fullmatch(snapshot_id):
        raise ValueError(f"invalid snapshot ID: {snapshot_id!r}")


def _validate_blob_hash(sha256: str) -> None:
    if not _HEX64_RE.fullmatch(sha256):
        raise ValueError(f"invalid blob hash: {sha256!r}")


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _serialize_snapshot(snapshot: IntegrationSnapshot) -> bytes:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "repo_id": snapshot.repo_id,
        "category": snapshot.category,
        "name": snapshot.name,
        "version": snapshot.version,
        "host": snapshot.host,
        "files": [
            {
                "hook_id": entry.hook_id,
                "kind": entry.kind,
                "logical_key": entry.logical_key,
                "base": entry.base,
                "relative_path": entry.relative_path,
                "representation": entry.representation,
                "hash": entry.hash,
                "executable": entry.executable,
                "target": entry.target,
            }
            for entry in snapshot.files
        ],
    }
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _require_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ValueError(f"field {key!r} must be a string")
    return value


def _parse_representation(data: dict[str, Any]) -> RepresentationKind:
    raw_representation = _require_str(data, "representation")
    if raw_representation not in ("file", "symlink"):
        raise ValueError(f"invalid representation: {raw_representation!r}")
    return cast(RepresentationKind, raw_representation)


def _parse_snapshot_file(data: object) -> SnapshotFile:
    if not isinstance(data, dict):
        raise ValueError("snapshot file entry must be an object")
    missing = [key for key in _SNAPSHOT_FILE_FIELDS if key not in data]
    if missing:
        raise ValueError("snapshot file entry is missing fields: " + ", ".join(missing))
    representation = _parse_representation(data)
    executable = data["executable"]
    if not isinstance(executable, bool):
        raise ValueError("field 'executable' must be a boolean")
    target = data["target"]
    if target is not None and not isinstance(target, str):
        raise ValueError("field 'target' must be a string or null")
    if representation == "symlink" and target is None:
        raise ValueError("symlink snapshot entry requires a target")
    if representation == "file" and target is not None:
        raise ValueError("file snapshot entry must not have a target")
    hash_value = _require_str(data, "hash")
    _validate_blob_hash(hash_value)
    return SnapshotFile(
        hook_id=_require_str(data, "hook_id"),
        kind=_require_str(data, "kind"),
        logical_key=_require_str(data, "logical_key"),
        base=_require_str(data, "base"),
        relative_path=_require_str(data, "relative_path"),
        representation=representation,
        hash=hash_value,
        executable=executable,
        target=target,
    )


def _parse_snapshot(snapshot_id: str, raw: object) -> IntegrationSnapshot:
    if not isinstance(raw, dict):
        raise ValueError("snapshot must be a JSON object")
    missing = [key for key in _SNAPSHOT_FIELDS if key not in raw]
    if missing:
        raise ValueError("snapshot is missing fields: " + ", ".join(missing))
    if raw["schema_version"] != SCHEMA_VERSION:
        raise ValueError(
            f"unsupported snapshot schema version: {raw['schema_version']!r}"
        )
    files_data = raw["files"]
    if not isinstance(files_data, list):
        raise ValueError("field 'files' must be a list")
    return IntegrationSnapshot(
        snapshot_id=snapshot_id,
        repo_id=_require_str(raw, "repo_id"),
        category=_require_str(raw, "category"),
        name=_require_str(raw, "name"),
        version=_require_str(raw, "version"),
        host=_require_str(raw, "host"),
        files=tuple(_parse_snapshot_file(entry) for entry in files_data),
    )


def _serialize_published_files(
    mapping: Mapping[str, PublishedFile],
) -> bytes:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "files": {
            path: {
                "snapshot_id": entry.snapshot_id,
                "hook_id": entry.hook_id,
                "kind": entry.kind,
                "logical_key": entry.logical_key,
                "representation": entry.representation,
                "hash": entry.hash,
            }
            for path, entry in mapping.items()
        },
    }
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _parse_published_file(data: object) -> PublishedFile:
    if not isinstance(data, dict):
        raise ValueError("published file entry must be an object")
    missing = [key for key in _PUBLISHED_FILE_FIELDS if key not in data]
    if missing:
        raise ValueError(
            "published file entry is missing fields: " + ", ".join(missing)
        )
    hash_value = _require_str(data, "hash")
    _validate_blob_hash(hash_value)
    return PublishedFile(
        snapshot_id=_require_str(data, "snapshot_id"),
        hook_id=_require_str(data, "hook_id"),
        kind=_require_str(data, "kind"),
        logical_key=_require_str(data, "logical_key"),
        representation=_parse_representation(data),
        hash=hash_value,
    )


def _parse_published_files(raw: object) -> dict[str, PublishedFile]:
    if not isinstance(raw, dict):
        raise ValueError("published files record must be a JSON object")
    missing = [key for key in _PUBLISHED_FILES_FIELDS if key not in raw]
    if missing:
        raise ValueError(
            "published files record is missing fields: " + ", ".join(missing)
        )
    if raw["schema_version"] != SCHEMA_VERSION:
        raise ValueError(
            "unsupported published files schema version: "
            f"{raw['schema_version']!r}"
        )
    files_data = raw["files"]
    if not isinstance(files_data, dict):
        raise ValueError("field 'files' must be an object")
    return {
        path: _parse_published_file(entry)
        for path, entry in files_data.items()
    }


class IntegrationStateStore:
    """Store integration snapshots and blobs under a state directory."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = pathlib.Path(root) / "integrations"
        self.snapshots_dir = self.root / "snapshots"
        self.blobs_dir = self.root / "blobs"
        self.published_files_path = self.root / "published-files.json"

    def _snapshot_path(self, snapshot_id: str) -> pathlib.Path:
        _validate_snapshot_id(snapshot_id)
        return self.snapshots_dir / f"{snapshot_id}.json"

    def _blob_path(self, sha256: str) -> pathlib.Path:
        _validate_blob_hash(sha256)
        return self.blobs_dir / sha256

    def load_snapshot(self, snapshot_id: str) -> IntegrationSnapshot | None:
        path = self._snapshot_path(snapshot_id)
        if not path.is_file():
            return None
        raw: object = json.loads(path.read_text(encoding="utf-8"))
        return _parse_snapshot(snapshot_id, raw)

    def save_snapshot(self, snapshot: IntegrationSnapshot) -> None:
        path = self._snapshot_path(snapshot.snapshot_id)
        _atomic_write(path, _serialize_snapshot(snapshot))
        self._prune_unreferenced_blobs()

    def delete_snapshot(self, snapshot_id: str) -> None:
        path = self._snapshot_path(snapshot_id)
        path.unlink(missing_ok=True)
        self._prune_unreferenced_blobs()

    def load_blob(self, sha256: str) -> bytes:
        path = self._blob_path(sha256)
        return path.read_bytes()

    def save_blob(self, content: bytes) -> str:
        digest = hashlib.sha256(content).hexdigest()
        path = self._blob_path(digest)
        if not path.is_file():
            _atomic_write(path, content)
        return digest

    def load_published_files(self) -> dict[str, PublishedFile]:
        path = self.published_files_path
        if not path.is_file():
            return {}
        raw: object = json.loads(path.read_text(encoding="utf-8"))
        return _parse_published_files(raw)

    def save_published_files(
        self,
        mapping: Mapping[str, PublishedFile],
    ) -> None:
        _atomic_write(
            self.published_files_path,
            _serialize_published_files(mapping),
        )

    def _collect_referenced_hashes(self) -> set[str] | None:
        referenced: set[str] = set()
        if not self.snapshots_dir.is_dir():
            return referenced
        for path in self.snapshots_dir.glob("*.json"):
            try:
                raw: object = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if not isinstance(raw, dict):
                return None
            files_data = raw.get("files")
            if not isinstance(files_data, list):
                return None
            for entry in files_data:
                if not isinstance(entry, dict):
                    return None
                if entry.get("representation") != "file":
                    continue
                hash_value = entry.get("hash")
                if not isinstance(hash_value, str):
                    return None
                referenced.add(hash_value)
        return referenced

    def _prune_unreferenced_blobs(self) -> None:
        referenced = self._collect_referenced_hashes()
        if referenced is None or not self.blobs_dir.is_dir():
            return
        for path in self.blobs_dir.iterdir():
            if not path.is_file():
                continue
            if path.name not in referenced:
                path.unlink(missing_ok=True)
