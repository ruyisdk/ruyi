"""Tests for integration hook execution and snapshot construction."""

from collections.abc import Mapping
import hashlib
import pathlib
from typing import Any, cast

import pytest

from ruyi.config import GlobalConfig
from ruyi.log import RuyiLogger
from ruyi.ruyipkg.composite_repo import CompositeRepo
from ruyi.ruyipkg.integrations.model import (
    IntegrationCtx,
    IntegrationHook,
    PackageInfo,
)
from ruyi.ruyipkg.integrations.resource_id import resource_id
from ruyi.ruyipkg.integrations.service import (
    IntegrationContext,
    IntegrationService,
)
from ruyi.ruyipkg.integrations.state import (
    IntegrationStateStore,
    snapshot_id_for,
)
from ruyi.ruyipkg.pkg_manifest import (
    BoundPackageManifest,
    InputPackageManifestType,
)
from ruyi.ruyipkg.repo import RepoEntry

from ...fixtures import MockGlobalModeProvider

HOST = "linux/riscv64"
CATEGORY = "dev-tools"
NAME = "demo"
VERSION = "1.0.0"
REPO_ID = "test-repo"


def _make_service(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
    *,
    hooks: list[dict[str, object]],
    plugins: Mapping[str, str],
    commands: dict[str, str] | None = None,
    category: str = CATEGORY,
    name: str = NAME,
    version: str = VERSION,
) -> tuple[IntegrationService, BoundPackageManifest, GlobalConfig, pathlib.Path]:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    repo_root = tmp_path / "repo"
    for kind, source in plugins.items():
        plugin_dir = repo_root / "plugins" / f"ruyi-integration-{kind}"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        (plugin_dir / "mod.star").write_text(source, encoding="utf-8")

    entry = RepoEntry(
        id=REPO_ID,
        name="Test Repo",
        remote=None,
        branch="main",
        local_path=str(repo_root),
        priority=0,
        active=True,
    )
    gc = GlobalConfig(mock_gm, ruyi_logger)
    composite = CompositeRepo([entry], gc)
    metadata_repo = next(iter(composite.iter_repos()))

    manifest: dict[str, object] = {
        "format": "v1",
        "kind": ["binary"],
        "metadata": {
            "desc": "test package",
            "vendor": {"name": "test-vendor", "eula": None},
            "integrations": hooks,
        },
        "distfiles": [],
        "binary": [
            {
                "host": HOST,
                "distfiles": [],
                "commands": commands or {},
            }
        ],
    }
    pm = BoundPackageManifest(
        category,
        name,
        version,
        cast(InputPackageManifestType, manifest),
        metadata_repo,
    )
    return IntegrationService(gc, composite), pm, gc, repo_root


def _file_content(
    service: IntegrationService,
    gc: GlobalConfig,
    snapshot: Any,
    logical_key: str,
) -> bytes:
    service.publish_snapshot(snapshot)
    store = IntegrationStateStore(pathlib.Path(gc.ruyipkg_state_root))
    for entry in snapshot.files:
        if entry.logical_key == logical_key:
            assert entry.representation == "file"
            return store.load_blob(entry.hash)
    raise AssertionError(f"no snapshot file for logical key {logical_key!r}")


def test_hooks_execute_in_ascending_id_order(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
_seen = []


def generate_integration_v1(ctx):
    _seen.append(ctx.hook_id)
    return [ctx.file("data_home", ctx.hook_id + ".txt", ",".join(_seen))]
"""
    service, pm, gc, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[
            {"id": "z-hook", "kind": "order"},
            {"id": "a-hook", "kind": "order"},
        ],
        plugins={"order": plugin},
    )

    snapshot = service.build_snapshot(pm, tmp_path / "install", HOST)
    service.publish_snapshot(snapshot)
    store = IntegrationStateStore(pathlib.Path(gc.ruyipkg_state_root))
    contents = {entry.hook_id: store.load_blob(entry.hash) for entry in snapshot.files}

    assert contents == {
        "a-hook": b"a-hook",
        "z-hook": b"a-hook,z-hook",
    }


def test_missing_source_path_fails_snapshot_build(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
def generate_integration_v1(ctx):
    source = ctx.resolve_source(ctx.params["path"])
    return [ctx.file("data_home", "out.txt", source.read_text())]
"""
    service, pm, _, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[
            {
                "id": "desktop",
                "kind": "reader",
                "params": {"path": "share/applications/missing.desktop"},
            }
        ],
        plugins={"reader": plugin},
    )
    install_root = tmp_path / "install"
    install_root.mkdir()

    with pytest.raises(FileNotFoundError) as exc_info:
        service.build_snapshot(pm, install_root, HOST)

    message = str(exc_info.value)
    assert "desktop" in message
    assert f"{CATEGORY}/{NAME}" in message
    assert "share/applications/missing.desktop" in message


def test_resource_id_avoids_collisions() -> None:
    package = PackageInfo(
        category=CATEGORY,
        name=NAME,
        version=VERSION,
        host=HOST,
        root="/tmp/demo",
    )
    ctx = IntegrationContext(
        hook=IntegrationHook(hook_id="desktop", kind="launcher", params={}),
        package=package,
        commands={},
        repo_root=pathlib.Path("/tmp/repo"),
        install_root=pathlib.Path("/tmp/demo"),
        data_home=pathlib.Path("/tmp/data"),
    )
    assert isinstance(ctx, IntegrationCtx)
    expected = resource_id(CATEGORY, NAME, "desktop", "my app")
    assert ctx.resource_id("my app") == expected
    assert ctx.resource_id("my app") == expected

    first = IntegrationContext(
        hook=IntegrationHook(hook_id="desktop", kind="launcher", params={}),
        package=PackageInfo("a-b", "c", "1", HOST, "/tmp/pkg"),
        commands={},
        repo_root=pathlib.Path("/tmp/repo"),
        install_root=pathlib.Path("/tmp/pkg"),
        data_home=pathlib.Path("/tmp/data"),
    )
    second = IntegrationContext(
        hook=IntegrationHook(hook_id="desktop", kind="launcher", params={}),
        package=PackageInfo("a", "b-c", "1", HOST, "/tmp/pkg"),
        commands={},
        repo_root=pathlib.Path("/tmp/repo"),
        install_root=pathlib.Path("/tmp/pkg"),
        data_home=pathlib.Path("/tmp/data"),
    )
    assert first.resource_id("my app") != second.resource_id("my app")


def test_output_normalization_for_file_and_symlink(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
def generate_integration_v1(ctx):
    return [
        ctx.symlink("data_home", "icons//demo.png", "../applications/demo.desktop"),
        ctx.file(
            "data_home",
            "./applications//demo.desktop",
            "h\\u00e9llo\\n",
            executable=True,
        ),
    ]
"""
    service, pm, gc, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[{"id": "desktop", "kind": "fixture"}],
        plugins={"fixture": plugin},
    )

    snapshot = service.build_snapshot(pm, tmp_path / "install", HOST)
    service.publish_snapshot(snapshot)

    assert len(snapshot.files) == 2
    file_entry, link_entry = snapshot.files
    assert file_entry.hook_id == "desktop"
    assert file_entry.kind == "fixture"
    assert file_entry.logical_key == "applications/demo.desktop"
    assert file_entry.base == "data_home"
    assert file_entry.relative_path == "applications/demo.desktop"
    assert file_entry.representation == "file"
    assert file_entry.executable is True
    assert file_entry.target is None
    file_bytes = "h\u00e9llo\n".encode()
    assert file_entry.hash == hashlib.sha256(file_bytes).hexdigest()

    assert link_entry.hook_id == "desktop"
    assert link_entry.kind == "fixture"
    assert link_entry.logical_key == "icons/demo.png"
    assert link_entry.base == "data_home"
    assert link_entry.relative_path == "icons/demo.png"
    assert link_entry.representation == "symlink"
    assert link_entry.executable is False
    assert link_entry.target == "../applications/demo.desktop"
    assert (
        link_entry.hash == hashlib.sha256(link_entry.target.encode("utf-8")).hexdigest()
    )

    store = IntegrationStateStore(pathlib.Path(gc.ruyipkg_state_root))
    assert store.load_blob(file_entry.hash) == file_bytes


def test_context_normalizes_file_and_symlink_outputs() -> None:
    package = PackageInfo(CATEGORY, NAME, VERSION, HOST, "/tmp/demo")
    ctx = IntegrationContext(
        hook=IntegrationHook(hook_id="desktop", kind="launcher", params={}),
        package=package,
        commands={},
        repo_root=pathlib.Path("/tmp/repo"),
        install_root=pathlib.Path("/tmp/demo"),
        data_home=pathlib.Path("/tmp/data"),
    )

    file_spec = ctx.file("data_home", "./dir//file.txt", b"\x00binary")
    assert file_spec.hook_id == "desktop"
    assert file_spec.kind == "launcher"
    assert file_spec.logical_key == "dir/file.txt"
    assert file_spec.relative_path == "dir/file.txt"
    assert file_spec.base == "data_home"
    file_rep = cast(Any, file_spec.representation)
    assert file_rep.content == b"\x00binary"
    assert file_rep.executable is False

    link_spec = ctx.symlink("data_home", "dir//link", "../other.txt")
    assert link_spec.logical_key == "dir/link"
    assert link_spec.relative_path == "dir/link"
    assert link_spec.base == "data_home"
    link_rep = cast(Any, link_spec.representation)
    assert link_rep.target == "../other.txt"


def test_unknown_base_is_rejected(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
def generate_integration_v1(ctx):
    return [ctx.file("config_home", "foo.txt", "bar")]
"""
    service, pm, _, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[{"id": "desktop", "kind": "fixture"}],
        plugins={"fixture": plugin},
    )

    with pytest.raises(ValueError, match="config_home"):
        service.build_snapshot(pm, tmp_path / "install", HOST)


@pytest.mark.parametrize(
    "target",
    ["../../outside", "/etc/passwd", "../.."],
)
def test_symlink_escape_is_rejected(target: str) -> None:
    package = PackageInfo(CATEGORY, NAME, VERSION, HOST, "/tmp/demo")
    ctx = IntegrationContext(
        hook=IntegrationHook(hook_id="desktop", kind="launcher", params={}),
        package=package,
        commands={},
        repo_root=pathlib.Path("/tmp/repo"),
        install_root=pathlib.Path("/tmp/demo"),
        data_home=pathlib.Path("/tmp/data"),
    )

    with pytest.raises(ValueError, match="symlink"):
        ctx.symlink("data_home", "applications/demo.desktop", target)


@pytest.mark.parametrize(
    "relative_path",
    ["../escape.txt", "/absolute/path.txt", ""],
)
def test_path_traversal_is_rejected(relative_path: str) -> None:
    package = PackageInfo(CATEGORY, NAME, VERSION, HOST, "/tmp/demo")
    ctx = IntegrationContext(
        hook=IntegrationHook(hook_id="desktop", kind="launcher", params={}),
        package=package,
        commands={},
        repo_root=pathlib.Path("/tmp/repo"),
        install_root=pathlib.Path("/tmp/demo"),
        data_home=pathlib.Path("/tmp/data"),
    )

    with pytest.raises(ValueError):
        ctx.file("data_home", relative_path, "content")


def test_snapshot_fields_and_ordering(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
def generate_integration_v1(ctx):
    return [ctx.file("data_home", "z.txt", ctx.hook_id)]
"""
    service, pm, gc, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[
            {"id": "z-hook", "kind": "fixture"},
            {"id": "a-hook", "kind": "fixture"},
        ],
        plugins={"fixture": plugin},
    )

    snapshot = service.build_snapshot(pm, tmp_path / "install", HOST)
    expected_id = snapshot_id_for(f"{REPO_ID}:{CATEGORY}/{NAME} {VERSION} host={HOST}")
    assert snapshot.snapshot_id == expected_id
    assert snapshot.repo_id == REPO_ID
    assert snapshot.category == CATEGORY
    assert snapshot.name == NAME
    assert snapshot.version == VERSION
    assert snapshot.host == HOST
    assert [entry.hook_id for entry in snapshot.files] == ["a-hook", "z-hook"]
    assert [entry.logical_key for entry in snapshot.files] == ["z.txt", "z.txt"]

    service.publish_snapshot(snapshot)
    store = IntegrationStateStore(pathlib.Path(gc.ruyipkg_state_root))
    assert store.load_snapshot(snapshot.snapshot_id) == snapshot


def test_base_context_and_commands_are_available_to_plugins(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
RUYI = ruyi_plugin_rev(1)


def generate_integration_v1(ctx):
    text = RUYI.jinja2.render(
        "{{ package.name }}|{{ commands.demo }}|{{ path('bin/demo') }}"
    )
    return [ctx.file("data_home", "out.txt", text)]
"""
    service, pm, gc, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[{"id": "desktop", "kind": "fixture"}],
        plugins={"fixture": plugin},
        commands={"demo": "bin/demo"},
    )
    install_root = tmp_path / "install"
    install_root.mkdir()

    snapshot = service.build_snapshot(pm, install_root, HOST)
    assert (
        _file_content(service, gc, snapshot, "out.txt")
        == (
            f"{NAME}|{install_root.resolve() / 'bin' / 'demo'}|"
            f"{install_root.resolve() / 'bin' / 'demo'}"
        ).encode()
    )


def test_command_path_escape_is_rejected(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
def generate_integration_v1(ctx):
    return []
"""
    service, pm, _, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[{"id": "desktop", "kind": "fixture"}],
        plugins={"fixture": plugin},
        commands={"demo": "../escape"},
    )

    with pytest.raises(ValueError):
        service.build_snapshot(pm, tmp_path / "install", HOST)


def test_context_resolve_source_uses_sidecar_then_package_root(
    tmp_path: pathlib.Path,
) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    sidecar = repo_root / "packages" / CATEGORY / NAME / "_integrations"
    (sidecar / "share").mkdir(parents=True)
    (sidecar / "share" / "demo.txt").write_text("sidecar", encoding="utf-8")
    (install_root / "share").mkdir(parents=True)
    (install_root / "share" / "demo.txt").write_text("package", encoding="utf-8")
    (install_root / "share" / "fallback.txt").write_text("fallback", encoding="utf-8")
    package = PackageInfo(CATEGORY, NAME, VERSION, HOST, str(install_root))
    ctx = IntegrationContext(
        hook=IntegrationHook(hook_id="desktop", kind="launcher", params={}),
        package=package,
        commands={},
        repo_root=repo_root,
        install_root=install_root,
        data_home=tmp_path / "data",
    )

    sidecar_source = ctx.resolve_source(["missing", "share/demo.txt"])
    assert sidecar_source.origin == "sidecar"
    assert sidecar_source.read_text() == "sidecar"

    package_source = ctx.resolve_source(["missing", "share/fallback.txt"])
    assert package_source.origin == "package"
    assert package_source.read_text() == "fallback"


def test_failing_plugin_is_wrapped_with_hook_context(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
def generate_integration_v1(ctx):
    fail("boom")
"""
    service, pm, _, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[{"id": "desktop", "kind": "failing"}],
        plugins={"failing": plugin},
    )

    with pytest.raises(RuntimeError) as exc_info:
        service.build_snapshot(pm, tmp_path / "install", HOST)

    message = str(exc_info.value)
    assert "desktop" in message
    assert f"{CATEGORY}/{NAME}" in message
    assert "boom" in message


def test_hook_error_includes_selected_source_path_for_template_failure(
    tmp_path: pathlib.Path,
    mock_gm: MockGlobalModeProvider,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = """\
RUYI = ruyi_plugin_rev(1)


def generate_integration_v1(ctx):
    source = ctx.resolve_source(ctx.params["path"])
    text = RUYI.jinja2.render(source.read_text())
    return [ctx.file("data_home", "out.txt", text)]
"""
    service, pm, _, _ = _make_service(
        tmp_path,
        mock_gm,
        ruyi_logger,
        monkeypatch,
        hooks=[
            {
                "id": "desktop",
                "kind": "fixture",
                "params": {"path": "share/applications/demo.desktop.jinja"},
            }
        ],
        plugins={"fixture": plugin},
    )
    install_root = tmp_path / "install"
    source_path = install_root / "share" / "applications" / "demo.desktop.jinja"
    source_path.parent.mkdir(parents=True)
    source_path.write_text("{{ broken", encoding="utf-8")

    with pytest.raises(RuntimeError) as exc_info:
        service.build_snapshot(pm, install_root, HOST)

    message = str(exc_info.value)
    assert "share/applications/demo.desktop.jinja" in message
    assert "desktop" in message
