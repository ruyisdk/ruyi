"""Tests for the integration domain model."""

from collections.abc import Mapping
from dataclasses import FrozenInstanceError, asdict, fields
from typing import Any, Literal

import pytest

from ruyi.ruyipkg.integrations.model import (
    FileRepresentation,
    IntegrationCtx,
    IntegrationHook,
    IntegrationSnapshot,
    ManagedFile,
    ManagedFileSpec,
    PackageInfo,
    PublishedFile,
    SnapshotFile,
    SourceHandle,
    SymlinkRepresentation,
)


def test_hook_stores_fields_immutably() -> None:
    hook = IntegrationHook(hook_id="desktop", kind="launcher", params={"path": "a"})
    assert hook.hook_id == "desktop"
    assert hook.kind == "launcher"
    assert hook.params == {"path": "a"}
    with pytest.raises(FrozenInstanceError):
        hook.kind = "other"  # type: ignore[misc]


def test_package_info_fields() -> None:
    package = PackageInfo(
        category="toolchain",
        name="gcc",
        version="1.0",
        host="riscv64-unknown-linux-gnu",
        root="/data/installs/gcc",
    )
    assert asdict(package) == {
        "category": "toolchain",
        "name": "gcc",
        "version": "1.0",
        "host": "riscv64-unknown-linux-gnu",
        "root": "/data/installs/gcc",
    }
    with pytest.raises(FrozenInstanceError):
        package.version = "2.0"  # type: ignore[misc]


def test_file_representation_defaults_and_immutability() -> None:
    plain = FileRepresentation(content=b"hello")
    executable = FileRepresentation(content=b"#!/bin/sh\n", executable=True)
    assert plain.content == b"hello"
    assert plain.executable is False
    assert executable.executable is True
    with pytest.raises(FrozenInstanceError):
        plain.content = b"changed"  # type: ignore[misc]


def test_symlink_representation_is_immutable() -> None:
    link = SymlinkRepresentation(target="../share/icon.png")
    assert link.target == "../share/icon.png"
    with pytest.raises(FrozenInstanceError):
        link.target = "elsewhere"  # type: ignore[misc]


def test_managed_file_spec_alias_and_fields() -> None:
    assert ManagedFile is ManagedFileSpec
    spec = ManagedFileSpec(
        hook_id="desktop",
        kind="launcher",
        logical_key="desktop",
        base="data_home",
        relative_path="applications/foo.desktop",
        representation=FileRepresentation(content=b"[Desktop Entry]\n"),
    )
    assert spec.hook_id == "desktop"
    assert spec.kind == "launcher"
    assert spec.logical_key == "desktop"
    assert spec.base == "data_home"
    assert spec.relative_path == "applications/foo.desktop"
    assert spec.representation == FileRepresentation(content=b"[Desktop Entry]\n")
    with pytest.raises(FrozenInstanceError):
        spec.logical_key = "other"  # type: ignore[misc]


def test_snapshot_file_serialization_for_file_and_symlink() -> None:
    file_entry = SnapshotFile(
        hook_id="desktop",
        kind="launcher",
        logical_key="desktop",
        base="data_home",
        relative_path="applications/foo.desktop",
        representation="file",
        hash="a" * 64,
        executable=True,
    )
    link_entry = SnapshotFile(
        hook_id="desktop",
        kind="launcher",
        logical_key="icon",
        base="data_home",
        relative_path="icons/foo.png",
        representation="symlink",
        hash="b" * 64,
        target="../share/foo.png",
    )
    assert [field.name for field in fields(SnapshotFile)] == [
        "hook_id",
        "kind",
        "logical_key",
        "base",
        "relative_path",
        "representation",
        "hash",
        "executable",
        "target",
    ]
    assert asdict(file_entry) == {
        "hook_id": "desktop",
        "kind": "launcher",
        "logical_key": "desktop",
        "base": "data_home",
        "relative_path": "applications/foo.desktop",
        "representation": "file",
        "hash": "a" * 64,
        "executable": True,
        "target": None,
    }
    assert asdict(link_entry) == {
        "hook_id": "desktop",
        "kind": "launcher",
        "logical_key": "icon",
        "base": "data_home",
        "relative_path": "icons/foo.png",
        "representation": "symlink",
        "hash": "b" * 64,
        "executable": False,
        "target": "../share/foo.png",
    }


def test_integration_snapshot_fields() -> None:
    entry = SnapshotFile(
        hook_id="desktop",
        kind="launcher",
        logical_key="desktop",
        base="data_home",
        relative_path="applications/foo.desktop",
        representation="file",
        hash="a" * 64,
    )
    snapshot = IntegrationSnapshot(
        snapshot_id="c" * 64,
        repo_id="repo",
        category="toolchain",
        name="gcc",
        version="1.0",
        host="riscv64-unknown-linux-gnu",
        files=(entry,),
    )
    assert snapshot.snapshot_id == "c" * 64
    assert snapshot.repo_id == "repo"
    assert snapshot.category == "toolchain"
    assert snapshot.name == "gcc"
    assert snapshot.version == "1.0"
    assert snapshot.host == "riscv64-unknown-linux-gnu"
    assert snapshot.files == (entry,)
    with pytest.raises(FrozenInstanceError):
        snapshot.version = "2.0"  # type: ignore[misc]


def test_published_file_fields() -> None:
    published = PublishedFile(
        snapshot_id="c" * 64,
        hook_id="desktop",
        kind="launcher",
        logical_key="desktop",
        representation="file",
        hash="a" * 64,
    )
    assert asdict(published) == {
        "snapshot_id": "c" * 64,
        "hook_id": "desktop",
        "kind": "launcher",
        "logical_key": "desktop",
        "representation": "file",
        "hash": "a" * 64,
    }
    with pytest.raises(FrozenInstanceError):
        published.hash = "d" * 64  # type: ignore[misc]


class _FakeSource:
    relative_path = "share/foo"
    origin: Literal["sidecar", "package"] = "package"

    def read_text(self) -> str:
        return "foo"

    def read_bytes(self) -> bytes:
        return b"foo"


class _FakeCtx:
    hook_id = "desktop"
    plugin_id = "ruyi-integration-launcher"
    kind = "launcher"
    package = PackageInfo(
        category="toolchain",
        name="gcc",
        version="1.0",
        host="riscv64-unknown-linux-gnu",
        root="/data/installs/gcc",
    )

    def __init__(self) -> None:
        self.params: dict[str, object] = {}
        self.commands: Mapping[str, str] = {"gcc": "/usr/bin/gcc"}

    def resolve_source(self, path_or_paths: str | list[str]) -> SourceHandle:
        return _FakeSource()

    def resource_id(self, name: str) -> str:
        return name

    def file(
        self,
        base: str,
        relative_path: str,
        content: str | bytes,
        executable: bool = False,
    ) -> ManagedFile:
        data = content.encode() if isinstance(content, str) else content
        return ManagedFileSpec(
            hook_id=self.hook_id,
            kind=self.kind,
            logical_key=relative_path,
            base=base,
            relative_path=relative_path,
            representation=FileRepresentation(data, executable),
        )

    def symlink(self, base: str, relative_path: str, target: str) -> ManagedFile:
        return ManagedFileSpec(
            hook_id=self.hook_id,
            kind=self.kind,
            logical_key=relative_path,
            base=base,
            relative_path=relative_path,
            representation=SymlinkRepresentation(target),
        )


def test_protocols_accept_structural_implementations() -> None:
    source: SourceHandle = _FakeSource()
    ctx: IntegrationCtx = _FakeCtx()
    assert source.read_text() == "foo"
    assert source.read_bytes() == b"foo"
    assert source.origin == "package"
    assert isinstance(ctx, IntegrationCtx)
    assert isinstance(source, SourceHandle)
    result: Any = ctx.file("data_home", "foo", "bar", executable=True)
    assert result.representation == FileRepresentation(b"bar", executable=True)
    link: Any = ctx.symlink("data_home", "link", "target")
    assert link.representation == SymlinkRepresentation("target")
