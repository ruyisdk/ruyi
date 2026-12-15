"""Lifecycle tests for publishing package integrations during install."""

import pathlib

import pytest

from ruyi.ruyipkg.distfile import Distfile
from ruyi.ruyipkg.host import get_native_host
from ruyi.ruyipkg.integrations.model import IntegrationSnapshot
from ruyi.ruyipkg.integrations.service import snapshot_id_for_installation
from ruyi.ruyipkg.integrations.state import IntegrationStateStore
from ruyi.ruyipkg.state import (
    PackageInstallationInfo,
    RuyipkgGlobalStateStore,
)
from tests.fixtures import IntegrationTestHarness

PLUGIN_SOURCE = """\
def generate_integration_v1(ctx):
    source = ctx.resolve_source(ctx.params["path"])
    return [
        ctx.file(
            "data_home",
            ctx.params["output"],
            source.read_text(),
        )
    ]
"""


def _add_package(
    runner: IntegrationTestHarness,
    *,
    version: str = "1.0.0",
    hook_path: str = "share/demo.txt",
    output: str = "applications/demo.desktop",
    hooks: bool = True,
    host: str | None = None,
) -> None:
    target_host = host or str(get_native_host())
    hooks_block = ""
    if hooks:
        hooks_block = f"""\

[[metadata.integrations]]
id = "desktop"
kind = "fixture"
params = {{ path = "{hook_path}", output = "{output}" }}
"""
    manifest = f"""\
format = "v1"

[metadata]
desc = "Integration lifecycle package"
vendor = {{ name = "test", eula = "" }}
{hooks_block}
[[distfiles]]
name = "demo.tar.zst"
size = 0

[distfiles.checksums]
sha256 = "{"0" * 64}"

[[binary]]
host = "{target_host}"
distfiles = ["demo.tar.zst"]
"""
    runner.add_package("dev-tools", "demo", version, manifest)


def _add_blob_package(
    runner: IntegrationTestHarness,
    *,
    version: str = "1.0.0",
    hook_path: str = "share/demo.txt",
    output: str = "applications/demo.desktop",
    hooks: bool = True,
) -> None:
    hooks_block = ""
    if hooks:
        hooks_block = f"""\

[[metadata.integrations]]
id = "desktop"
kind = "fixture"
params = {{ path = "{hook_path}", output = "{output}" }}
"""
    manifest = f"""\
format = "v1"

[metadata]
desc = "Integration lifecycle blob package"
vendor = {{ name = "test", eula = "" }}
{hooks_block}
[[distfiles]]
name = "demo.blob"
size = 0

[distfiles.checksums]
sha256 = "{"0" * 64}"

[blob]
distfiles = ["demo.blob"]
"""
    runner.add_package("dev-tools", "demo", version, manifest)


def _write_plugin(runner: IntegrationTestHarness, source: str) -> None:
    plugin_dir = runner.repo_root / "plugins" / "ruyi-integration-fixture"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "mod.star").write_text(source, encoding="utf-8")


def _patch_unpack(
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
) -> None:
    def fake_ensure(self: object, env: object) -> None:
        pass

    def fake_unpack(self: object, root: object, logger: object) -> None:
        assert root is not None
        root_path = pathlib.Path(str(root))
        for relative_path, content in files.items():
            destination = root_path / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content, encoding="utf-8")

    monkeypatch.setattr(Distfile, "ensure", fake_ensure)
    monkeypatch.setattr(Distfile, "unpack", fake_unpack)
    monkeypatch.setattr(Distfile, "unpack_or_symlink", fake_unpack)
    monkeypatch.setattr(
        "ruyi.ruyipkg.install.ensure_unpack_cmd_for_method",
        lambda logger, method: None,
    )


def _state_root(runner: IntegrationTestHarness) -> pathlib.Path:
    return pathlib.Path(runner._env["XDG_STATE_HOME"]) / "ruyi" / "ruyipkg"


def _integration_store(runner: IntegrationTestHarness) -> IntegrationStateStore:
    return IntegrationStateStore(_state_root(runner))


def _data_home(runner: IntegrationTestHarness) -> pathlib.Path:
    return pathlib.Path(runner._env["XDG_DATA_HOME"])


def _installation(
    runner: IntegrationTestHarness,
    version: str | None = None,
) -> PackageInstallationInfo:
    rgs = RuyipkgGlobalStateStore(_state_root(runner))
    matches = [
        info
        for info in rgs.list_installed_packages()
        if info.category == "dev-tools"
        and info.name == "demo"
        and (version is None or info.version == version)
    ]
    assert len(matches) == 1
    return matches[0]


def _snapshot(
    runner: IntegrationTestHarness,
    info: PackageInstallationInfo,
) -> IntegrationSnapshot | None:
    store = _integration_store(runner)
    return store.load_snapshot(snapshot_id_for_installation(info))


def test_install_publishes_integration_and_records_snapshot(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    result = ruyi_cli_runner("install", "dev-tools/demo")

    assert result.exit_code == 0, result.stderr
    info = _installation(ruyi_cli_runner)
    assert pathlib.Path(info.install_path).is_dir()

    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "hello integration"

    store = _integration_store(ruyi_cli_runner)
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    assert [entry.relative_path for entry in snapshot.files] == [
        "applications/demo.desktop"
    ]
    entry = snapshot.files[0]
    assert store.load_blob(entry.hash) == b"hello integration"
    assert str(destination.resolve()) in store.load_published_files()


def test_plugin_failure_leaves_package_installed_and_returns_nonzero(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("boom")
""",
    )
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    result = ruyi_cli_runner("install", "dev-tools/demo")

    assert result.exit_code != 0
    assert "boom" in result.stderr
    assert "resync-integrations" in result.stderr
    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    assert (install_root / "share" / "demo.txt").is_file()
    assert _snapshot(ruyi_cli_runner, info) is None


def test_conflict_failure_leaves_package_installed_and_snapshot_retained(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("user file\n", encoding="utf-8")

    result = ruyi_cli_runner("install", "dev-tools/demo")

    assert result.exit_code != 0
    assert "resync-integrations" in result.stderr
    assert destination.read_text(encoding="utf-8") == "user file\n"
    info = _installation(ruyi_cli_runner)
    assert pathlib.Path(info.install_path).is_dir()
    assert _snapshot(ruyi_cli_runner, info) is not None
    assert str(destination.resolve()) not in (
        _integration_store(ruyi_cli_runner).load_published_files()
    )


def test_missing_hook_path_fails_while_leaving_package_installed(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner, hook_path="share/missing.txt")
    _patch_unpack(monkeypatch, {"share/present.txt": "present"})

    result = ruyi_cli_runner("install", "dev-tools/demo")

    assert result.exit_code != 0
    assert "resync-integrations" in result.stderr
    assert "share/missing.txt" in result.stderr
    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    assert (install_root / "share" / "present.txt").is_file()
    assert _snapshot(ruyi_cli_runner, info) is None


def test_reinstall_replaces_snapshot_and_published_files(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(
        ruyi_cli_runner,
        hook_path="share/demo.txt",
        output="applications/old.desktop",
    )
    files = {"share/demo.txt": "version one"}
    _patch_unpack(monkeypatch, files)

    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr
    old_destination = _data_home(ruyi_cli_runner) / "applications" / "old.desktop"
    assert old_destination.read_text(encoding="utf-8") == "version one"

    files["share/demo.txt"] = "version two"
    _add_package(
        ruyi_cli_runner,
        hook_path="share/demo.txt",
        output="applications/new.desktop",
    )

    second = ruyi_cli_runner("install", "--reinstall", "dev-tools/demo")

    assert second.exit_code == 0, second.stderr
    new_destination = _data_home(ruyi_cli_runner) / "applications" / "new.desktop"
    assert new_destination.read_text(encoding="utf-8") == "version two"
    assert not old_destination.exists()

    info = _installation(ruyi_cli_runner)
    store = _integration_store(ruyi_cli_runner)
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    assert [entry.relative_path for entry in snapshot.files] == [
        "applications/new.desktop"
    ]
    assert store.load_blob(snapshot.files[0].hash) == b"version two"
    published = store.load_published_files()
    assert str(new_destination.resolve()) in published
    assert str(old_destination.resolve()) not in published


def test_failed_reinstall_discards_stale_snapshot(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    files = {"share/demo.txt": "version one"}
    _patch_unpack(monkeypatch, files)

    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr
    info = _installation(ruyi_cli_runner)
    old_snapshot = _snapshot(ruyi_cli_runner, info)
    assert old_snapshot is not None

    files["share/demo.txt"] = "version two"
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("reinstall boom")
""",
    )

    second = ruyi_cli_runner("install", "--reinstall", "dev-tools/demo")

    assert second.exit_code != 0
    assert "reinstall boom" in second.stderr
    assert "resync-integrations" in second.stderr
    info = _installation(ruyi_cli_runner)
    assert pathlib.Path(info.install_path).is_dir()
    assert _snapshot(ruyi_cli_runner, info) is None
    assert not (
        _integration_store(ruyi_cli_runner).snapshots_dir
        / f"{old_snapshot.snapshot_id}.json"
    ).is_file()

    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    third = ruyi_cli_runner("install", "--reinstall", "dev-tools/demo")

    assert third.exit_code == 0, third.stderr
    info = _installation(ruyi_cli_runner)
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    assert (
        _integration_store(ruyi_cli_runner).load_blob(snapshot.files[0].hash)
        == b"version two"
    )


def test_hookless_install_skips_integration_phase(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("must not run")
""",
    )
    _add_package(ruyi_cli_runner, hooks=False)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    result = ruyi_cli_runner("install", "dev-tools/demo")

    assert result.exit_code == 0, result.stderr
    assert "must not run" not in result.stderr
    info = _installation(ruyi_cli_runner)
    assert _snapshot(ruyi_cli_runner, info) is None
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert not destination.exists()


def test_non_native_host_install_skips_integration_phase(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native_host = str(get_native_host())
    other_host = "linux/riscv64" if native_host != "linux/riscv64" else "linux/aarch64"
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("must not run")
""",
    )
    _add_package(ruyi_cli_runner, host=other_host)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    result = ruyi_cli_runner(
        "install",
        "--host",
        other_host,
        "dev-tools/demo",
    )

    assert result.exit_code == 0, result.stderr
    assert "must not run" not in result.stderr
    info = _installation(ruyi_cli_runner)
    assert info.host == other_host
    assert _snapshot(ruyi_cli_runner, info) is None
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert not destination.exists()


def test_fetch_only_skips_integration_phase(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("must not run")
""",
    )
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    result = ruyi_cli_runner("install", "--fetch-only", "dev-tools/demo")

    assert result.exit_code == 0, result.stderr
    assert "must not run" not in result.stderr
    rgs = RuyipkgGlobalStateStore(_state_root(ruyi_cli_runner))
    assert rgs.list_installed_packages() == []
    store = _integration_store(ruyi_cli_runner)
    assert list(store.snapshots_dir.glob("*.json")) == []
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert not destination.exists()


def test_reinstall_hook_removal_removes_stale_published_files(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "hello integration"

    _add_package(ruyi_cli_runner, hooks=False)
    second = ruyi_cli_runner("install", "--reinstall", "dev-tools/demo")

    assert second.exit_code == 0, second.stderr
    assert not destination.exists()
    store = _integration_store(ruyi_cli_runner)
    assert store.load_published_files() == {}
    assert _snapshot(ruyi_cli_runner, _installation(ruyi_cli_runner)) is None


def test_blob_install_publishes_integration(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_blob_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "blob integration"})

    result = ruyi_cli_runner("install", "dev-tools/demo")

    assert result.exit_code == 0, result.stderr
    info = _installation(ruyi_cli_runner)
    assert info.host == ""
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "blob integration"
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    assert snapshot.host == ""
    store = _integration_store(ruyi_cli_runner)
    assert store.load_blob(snapshot.files[0].hash) == b"blob integration"
    assert str(destination.resolve()) in store.load_published_files()


def test_blob_reinstall_replaces_snapshot_and_published_files(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_blob_package(ruyi_cli_runner, output="applications/old.desktop")
    files = {"share/demo.txt": "blob one"}
    _patch_unpack(monkeypatch, files)
    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr
    old_destination = _data_home(ruyi_cli_runner) / "applications" / "old.desktop"
    assert old_destination.read_text(encoding="utf-8") == "blob one"

    files["share/demo.txt"] = "blob two"
    _add_blob_package(ruyi_cli_runner, output="applications/new.desktop")
    second = ruyi_cli_runner("install", "--reinstall", "dev-tools/demo")

    assert second.exit_code == 0, second.stderr
    new_destination = _data_home(ruyi_cli_runner) / "applications" / "new.desktop"
    assert new_destination.read_text(encoding="utf-8") == "blob two"
    assert not old_destination.exists()
    assert str(new_destination.resolve()) in (
        _integration_store(ruyi_cli_runner).load_published_files()
    )
