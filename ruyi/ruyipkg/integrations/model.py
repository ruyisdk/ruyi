"""Data model for package integrations."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

RepresentationKind = Literal["file", "symlink"]
SourceOrigin = Literal["sidecar", "package"]
IntegrationParams = dict[str, object]


@dataclass(frozen=True)
class PackageKey:
    category: str
    name: str


@dataclass(frozen=True)
class InstallationIdentity:
    category: str
    name: str
    version: str
    host: str


@dataclass(frozen=True)
class IntegrationHook:
    hook_id: str
    kind: str
    params: IntegrationParams


@dataclass(frozen=True)
class PackageInfo:
    category: str
    name: str
    version: str
    host: str
    root: str


@runtime_checkable
class SourceHandle(Protocol):
    relative_path: str
    origin: SourceOrigin

    def read_text(self) -> str: ...

    def read_bytes(self) -> bytes: ...


@dataclass(frozen=True)
class FileRepresentation:
    content: bytes
    executable: bool = False


@dataclass(frozen=True)
class SymlinkRepresentation:
    target: str


FileRepresentationType = FileRepresentation | SymlinkRepresentation


@dataclass(frozen=True)
class ManagedFileSpec:
    hook_id: str
    kind: str
    logical_key: str
    base: str
    relative_path: str
    representation: FileRepresentationType


ManagedFile = ManagedFileSpec


@runtime_checkable
class IntegrationCtx(Protocol):
    hook_id: str
    plugin_id: str
    kind: str
    params: IntegrationParams
    package: PackageInfo
    commands: Mapping[str, str]

    def resolve_source(
        self,
        path_or_paths: str | list[str],
    ) -> SourceHandle: ...

    def resource_id(self, name: str) -> str: ...

    def file(
        self,
        base: str,
        relative_path: str,
        content: str | bytes,
        executable: bool = False,
    ) -> ManagedFile: ...

    def symlink(
        self,
        base: str,
        relative_path: str,
        target: str,
    ) -> ManagedFile: ...


@dataclass(frozen=True)
class SnapshotFile:
    hook_id: str
    kind: str
    logical_key: str
    base: str
    relative_path: str
    representation: RepresentationKind
    hash: str
    executable: bool = False
    target: str | None = None


@dataclass(frozen=True)
class IntegrationSnapshot:
    snapshot_id: str
    repo_id: str
    category: str
    name: str
    version: str
    host: str
    files: tuple[SnapshotFile, ...] = ()


@dataclass(frozen=True)
class PublishedFile:
    snapshot_id: str
    hook_id: str
    kind: str
    logical_key: str
    representation: RepresentationKind
    hash: str
