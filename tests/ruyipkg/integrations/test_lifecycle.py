"""Lifecycle tests for publishing package integrations during install."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import pathlib

import pytest

from ruyi.cli.main import main as ruyi_main
from ruyi.cli.self_cli import SelfUninstallCommand
from ruyi.ruyipkg.atom import Atom
from ruyi.ruyipkg.distfile import Distfile
from ruyi.ruyipkg.host import get_native_host
from ruyi.ruyipkg.integrations.model import IntegrationSnapshot
from ruyi.ruyipkg.integrations.service import (
    IntegrationService,
    snapshot_id_for_installation,
)
from ruyi.ruyipkg.integrations.state import (
    IntegrationStateStore,
    snapshot_id_for,
)
from ruyi.ruyipkg.pkg_manifest import BoundPackageManifest
from ruyi.ruyipkg.state import (
    PackageInstallationInfo,
    RuyipkgGlobalStateStore,
)
from ruyi.utils.global_mode import EnvGlobalModeProvider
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
    assert (
        "ruyi install --resync-integrations 'dev-tools/demo(==1.0.0)'" in result.stderr
    )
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


def test_resync_non_native_host_is_a_noop(
    ruyi_cli_runner: IntegrationTestHarness,
) -> None:
    native_host = str(get_native_host())
    other_host = "linux/riscv64" if native_host != "linux/riscv64" else "linux/aarch64"
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner, host=other_host)
    pm, service = _bound_package(ruyi_cli_runner)
    install_root = (
        pathlib.Path(ruyi_cli_runner._env["XDG_DATA_HOME"]) / "ruyi" / "missing"
    )

    service.resync_package(pm, str(install_root), other_host)

    assert not install_root.exists()
    assert _integration_store(ruyi_cli_runner).load_published_files() == {}
    assert list(_integration_store(ruyi_cli_runner).snapshots_dir.glob("*.json")) == []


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


def test_uninstall_removes_published_files_and_integration_state(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code == 0, install.stderr
    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    store = _integration_store(ruyi_cli_runner)
    assert store.load_blob(snapshot.files[0].hash) == b"hello integration"

    uninstall = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")

    assert uninstall.exit_code == 0, uninstall.stderr
    assert not destination.exists()
    assert not install_root.exists()
    assert not (store.snapshots_dir / f"{snapshot.snapshot_id}.json").is_file()
    assert not (store.blobs_dir / snapshot.files[0].hash).is_file()
    assert store.load_published_files() == {}
    rgs = RuyipkgGlobalStateStore(_state_root(ruyi_cli_runner))
    assert rgs.list_installed_packages() == []


def test_uninstall_republishes_fallback_version(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner, version="1.0.0")
    files = {"share/demo.txt": "version one"}
    _patch_unpack(monkeypatch, files)
    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr

    _add_package(ruyi_cli_runner, version="2.0.0")
    files["share/demo.txt"] = "version two"
    second = ruyi_cli_runner("install", "dev-tools/demo")
    assert second.exit_code == 0, second.stderr
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "version two"

    uninstall = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")

    assert uninstall.exit_code == 0, uninstall.stderr
    assert destination.read_text(encoding="utf-8") == "version one"
    info = _installation(ruyi_cli_runner)
    assert info.version == "1.0.0"
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    store = _integration_store(ruyi_cli_runner)
    assert store.load_blob(snapshot.files[0].hash) == b"version one"
    assert str(destination.resolve()) in store.load_published_files()
    data_root = pathlib.Path(ruyi_cli_runner._env["XDG_DATA_HOME"]) / "ruyi"
    assert not list(data_root.glob("**/demo-2.0.0"))
    rgs = RuyipkgGlobalStateStore(_state_root(ruyi_cli_runner))
    assert [info.version for info in rgs.list_installed_packages()] == ["1.0.0"]


def test_uninstall_conflict_leaves_package_and_state_intact(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})
    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code == 0, install.stderr

    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    destination.write_text("user edited\n", encoding="utf-8")
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    store = _integration_store(ruyi_cli_runner)
    published_before = store.load_published_files()

    uninstall = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")

    assert uninstall.exit_code != 0
    assert "conflict" in uninstall.stderr
    assert "changed" in uninstall.stderr
    assert destination.read_text(encoding="utf-8") == "user edited\n"
    assert install_root.is_dir()
    assert _installation(ruyi_cli_runner) == info
    assert (store.snapshots_dir / f"{snapshot.snapshot_id}.json").is_file()
    assert store.load_published_files() == published_before
    assert store.load_blob(snapshot.files[0].hash) == b"hello integration"


def _run_self_uninstall_purge(
    runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[int, str]:
    fake_exe = pathlib.Path(runner._env["HOME"]) / "ruyi"
    fake_exe.write_text("binary", encoding="utf-8")
    ctx = runner.make_command_context("self", "uninstall", "--purge", "-y")
    ctx.gc.is_installation_externally_managed = False
    ctx.gm.record_self_exe("ruyi", __file__, str(fake_exe))

    def _is_packaged(self: EnvGlobalModeProvider) -> bool:
        return True

    monkeypatch.setattr(
        EnvGlobalModeProvider,
        "is_packaged",
        property(_is_packaged),
    )
    code = SelfUninstallCommand.main(
        ctx.gc,
        argparse.Namespace(purge=True, consent=True),
    )
    return code, ctx.stderr.getvalue()


def _bound_package(
    runner: IntegrationTestHarness,
    atom_str: str = "dev-tools/demo",
) -> tuple[BoundPackageManifest, IntegrationService]:
    ctx = runner.make_command_context("install", atom_str)
    atom = Atom.parse(atom_str)
    pm = atom.match_in_repo(ctx.gc.repo, ctx.gc.include_prereleases)
    assert pm is not None
    return pm, IntegrationService(ctx.gc, ctx.gc.repo)


def _resync(
    runner: IntegrationTestHarness,
    pm: BoundPackageManifest,
    install_root: pathlib.Path,
    host: str,
) -> None:
    ctx = runner.make_command_context("install", "dev-tools/demo")
    service = IntegrationService(ctx.gc, ctx.gc.repo)
    service.resync_package(pm, str(install_root), host)


def _resync_phase(
    runner: IntegrationTestHarness,
    pm: BoundPackageManifest,
    install_root: pathlib.Path,
    host: str,
) -> tuple[int, str]:
    from ruyi.ruyipkg.install import _resync_integration_phase

    ctx = runner.make_command_context("install", "dev-tools/demo")
    code = _resync_integration_phase(
        ctx.gc,
        ctx.gc.repo,
        pm,
        str(install_root),
        host,
    )
    return code, ctx.stderr.getvalue()


def _installs_state_text(runner: IntegrationTestHarness) -> str:
    return (_state_root(runner) / "installs.json").read_text(encoding="utf-8")


def test_resync_after_failed_publication_syncs_retained_snapshot(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("user file\n", encoding="utf-8")

    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code != 0
    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    installs_before = _installs_state_text(ruyi_cli_runner)
    root_before = {p.relative_to(install_root) for p in install_root.rglob("*")}
    pm, _ = _bound_package(ruyi_cli_runner)

    code, stderr = _resync_phase(ruyi_cli_runner, pm, install_root, info.host)
    assert code != 0
    assert "conflict" in stderr
    assert destination.read_text(encoding="utf-8") == "user file\n"
    assert _snapshot(ruyi_cli_runner, info) == snapshot

    # Make a rerun of the hook fail: resync must reuse the retained snapshot.
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("must not rerun hooks")
""",
    )
    destination.unlink()

    _resync(ruyi_cli_runner, pm, install_root, info.host)

    assert destination.read_text(encoding="utf-8") == "hello integration"
    assert _snapshot(ruyi_cli_runner, info) == snapshot
    store = _integration_store(ruyi_cli_runner)
    assert str(destination.resolve()) in store.load_published_files()
    assert _installs_state_text(ruyi_cli_runner) == installs_before
    assert {p.relative_to(install_root) for p in install_root.rglob("*")} == root_before


def test_resync_after_failed_rendering_reruns_hooks_and_creates_snapshot(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("render boom")
""",
    )
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code != 0
    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    assert _snapshot(ruyi_cli_runner, info) is None
    installs_before = _installs_state_text(ruyi_cli_runner)
    root_before = {p.relative_to(install_root) for p in install_root.rglob("*")}

    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    pm, _ = _bound_package(ruyi_cli_runner)
    _resync(ruyi_cli_runner, pm, install_root, info.host)

    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "hello integration"
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    store = _integration_store(ruyi_cli_runner)
    assert store.load_blob(snapshot.files[0].hash) == b"hello integration"
    assert str(destination.resolve()) in store.load_published_files()
    assert _installs_state_text(ruyi_cli_runner) == installs_before
    assert {p.relative_to(install_root) for p in install_root.rglob("*")} == root_before


def test_resync_missing_installed_package_reports_error(
    ruyi_cli_runner: IntegrationTestHarness,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    install_root = pathlib.Path(ruyi_cli_runner._env["XDG_DATA_HOME"]) / "ruyi" / "demo"
    rgs = RuyipkgGlobalStateStore(_state_root(ruyi_cli_runner))
    installs_before = rgs.list_installed_packages()

    pm, service = _bound_package(ruyi_cli_runner)
    with pytest.raises(FileNotFoundError) as exc_info:
        service.resync_package(pm, str(install_root), str(get_native_host()))
    assert "not installed" in str(exc_info.value)

    code, stderr = _resync_phase(
        ruyi_cli_runner,
        pm,
        install_root,
        str(get_native_host()),
    )
    assert code != 0
    assert "not installed" in stderr
    assert not install_root.exists()
    assert rgs.list_installed_packages() == installs_before
    assert _integration_store(ruyi_cli_runner).load_published_files() == {}
    assert list(_integration_store(ruyi_cli_runner).snapshots_dir.glob("*.json")) == []


def test_cli_resync_integrations_retries_until_conflict_resolved(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("render boom")
""",
    )
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})

    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code != 0
    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    assert _snapshot(ruyi_cli_runner, info) is None
    installs_before = _installs_state_text(ruyi_cli_runner)
    root_files_before = {
        p.relative_to(install_root): p.read_bytes()
        for p in install_root.rglob("*")
        if p.is_file()
    }

    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("user file\n", encoding="utf-8")

    blocked = ruyi_cli_runner(
        "install",
        "--resync-integrations",
        "dev-tools/demo",
    )

    assert blocked.exit_code != 0
    assert "conflict" in blocked.stderr
    assert (
        "ruyi install --resync-integrations 'dev-tools/demo(==1.0.0)'" in blocked.stderr
    )
    assert destination.read_text(encoding="utf-8") == "user file\n"
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    assert _installs_state_text(ruyi_cli_runner) == installs_before
    assert {
        p.relative_to(install_root): p.read_bytes()
        for p in install_root.rglob("*")
        if p.is_file()
    } == root_files_before

    # Make a rerun of the hook fail: the retry must sync the stored snapshot.
    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("must not rerun hooks")
""",
    )
    destination.unlink()

    retried = ruyi_cli_runner(
        "install",
        "--resync-integrations",
        "dev-tools/demo",
    )

    assert retried.exit_code == 0, retried.stderr
    assert "must not rerun hooks" not in retried.stderr
    assert destination.read_text(encoding="utf-8") == "hello integration"
    assert _snapshot(ruyi_cli_runner, info) == snapshot
    store = _integration_store(ruyi_cli_runner)
    assert str(destination.resolve()) in store.load_published_files()
    assert _installs_state_text(ruyi_cli_runner) == installs_before
    assert {
        p.relative_to(install_root): p.read_bytes()
        for p in install_root.rglob("*")
        if p.is_file()
    } == root_files_before


def test_install_help_documents_resync_integrations(
    ruyi_cli_runner: IntegrationTestHarness,
) -> None:
    ctx = ruyi_cli_runner.make_command_context("install", "--help")

    with (
        pytest.raises(SystemExit) as exc_info,
        redirect_stdout(ctx.stdout),
        redirect_stderr(ctx.stderr),
    ):
        ruyi_main(ctx.gm, ctx.gc, ctx.argv)

    assert exc_info.value.code == 0
    output = ctx.stdout.getvalue()
    assert "--resync-integrations" in output
    assert "retry" in output.lower()


def test_cli_resync_uses_installation_record_repo_id(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})
    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code == 0, install.stderr

    info = _installation(ruyi_cli_runner)
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"

    new_repo_id = info.repo_id + "-moved"
    rgs = RuyipkgGlobalStateStore(_state_root(ruyi_cli_runner))
    rgs.remove_installation(
        info.repo_id,
        info.category,
        info.name,
        info.version,
        info.host,
    )
    rgs.record_installation(
        repo_id=new_repo_id,
        category=info.category,
        name=info.name,
        version=info.version,
        host=info.host,
        install_path=info.install_path,
    )
    store = _integration_store(ruyi_cli_runner)
    new_installation_key = (
        f"{new_repo_id}:{info.category}/{info.name} {info.version} host={info.host}"
    )
    new_snapshot_id = snapshot_id_for(new_installation_key)
    store.save_snapshot(
        replace(
            snapshot,
            snapshot_id=new_snapshot_id,
            repo_id=new_repo_id,
        )
    )
    store.delete_snapshot(snapshot.snapshot_id)
    destination.unlink()

    _write_plugin(
        ruyi_cli_runner,
        """\
def generate_integration_v1(ctx):
    fail("must not rerun hooks")
""",
    )
    result = ruyi_cli_runner(
        "install",
        "--resync-integrations",
        "dev-tools/demo",
    )

    assert result.exit_code == 0, result.stderr
    assert "must not rerun hooks" not in result.stderr
    assert destination.read_text(encoding="utf-8") == "hello integration"
    stored = store.load_snapshot(new_snapshot_id)
    assert stored is not None
    assert stored.repo_id == new_repo_id
    assert _installation(ruyi_cli_runner).repo_id == new_repo_id
    assert pathlib.Path(info.install_path).is_dir()


def test_self_uninstall_purge_conflict_leaves_state_intact(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})
    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code == 0, install.stderr

    info = _installation(ruyi_cli_runner)
    install_root = pathlib.Path(info.install_path)
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    destination.write_text("user edited\n", encoding="utf-8")
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    store = _integration_store(ruyi_cli_runner)
    published_before = store.load_published_files()
    state_root = pathlib.Path(ruyi_cli_runner._env["XDG_STATE_HOME"]) / "ruyi"
    installs_before = (state_root / "ruyipkg" / "installs.json").read_text(
        encoding="utf-8"
    )

    code, stderr = _run_self_uninstall_purge(ruyi_cli_runner, monkeypatch)

    assert code != 0
    assert "conflict" in stderr
    assert "changed" in stderr
    assert destination.read_text(encoding="utf-8") == "user edited\n"
    assert install_root.is_dir()
    assert state_root.is_dir()
    assert (state_root / "ruyipkg" / "installs.json").read_text(
        encoding="utf-8"
    ) == installs_before
    assert _installation(ruyi_cli_runner) == info
    assert (store.snapshots_dir / f"{snapshot.snapshot_id}.json").is_file()
    assert store.load_published_files() == published_before
    assert store.load_blob(snapshot.files[0].hash) == b"hello integration"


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


def test_newer_hookless_version_retires_older_published_files(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner, version="1.0.0")
    _patch_unpack(monkeypatch, {"share/demo.txt": "version one"})
    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "version one"

    _add_package(ruyi_cli_runner, version="2.0.0", hooks=False)
    second = ruyi_cli_runner("install", "dev-tools/demo")

    assert second.exit_code == 0, second.stderr
    assert not destination.exists()
    info = _installation(ruyi_cli_runner, "2.0.0")
    assert info.version == "2.0.0"
    assert _integration_store(ruyi_cli_runner).load_published_files() == {}

    uninstall = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")
    assert uninstall.exit_code == 0, uninstall.stderr
    assert destination.read_text(encoding="utf-8") == "version one"


def test_hookless_resync_without_snapshot_removes_stale_files(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "hello integration"})
    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code == 0, install.stderr

    info = _installation(ruyi_cli_runner)
    snapshot = _snapshot(ruyi_cli_runner, info)
    assert snapshot is not None
    store = _integration_store(ruyi_cli_runner)
    store.delete_snapshot(snapshot.snapshot_id)
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.is_file()
    _add_package(ruyi_cli_runner, hooks=False)

    result = ruyi_cli_runner(
        "install",
        "--resync-integrations",
        "dev-tools/demo",
    )

    assert result.exit_code == 0, result.stderr
    assert not destination.exists()
    assert store.load_published_files() == {}


def test_uninstall_rollback_after_partial_sync_retries_converge(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_package(ruyi_cli_runner, version="1.0.0")
    files = {"share/demo.txt": "version one"}
    _patch_unpack(monkeypatch, files)
    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr
    _add_package(ruyi_cli_runner, version="2.0.0")
    files["share/demo.txt"] = "version two"
    second = ruyi_cli_runner("install", "dev-tools/demo")
    assert second.exit_code == 0, second.stderr
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "version two"

    real_save = IntegrationStateStore.save_published_files
    failed = False

    def fail_once(
        self: IntegrationStateStore,
        mapping: object,
    ) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("simulated sync failure")
        real_save(self, mapping)  # type: ignore[arg-type]

    monkeypatch.setattr(
        IntegrationStateStore,
        "save_published_files",
        fail_once,
    )
    failed_uninstall = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")
    assert failed_uninstall.exit_code != 0
    assert "simulated sync failure" in failed_uninstall.stderr

    info = _installation(ruyi_cli_runner, "2.0.0")
    assert info.version == "2.0.0"
    assert pathlib.Path(info.install_path).is_dir()
    assert destination.read_text(encoding="utf-8") == "version one"
    assert _snapshot(ruyi_cli_runner, info) is not None
    monkeypatch.setattr(
        IntegrationStateStore,
        "save_published_files",
        real_save,
    )

    retried = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")
    assert retried.exit_code == 0, retried.stderr
    assert destination.read_text(encoding="utf-8") == "version one"
    info = _installation(ruyi_cli_runner)
    assert info.version == "1.0.0"
    assert str(destination.resolve()) in (
        _integration_store(ruyi_cli_runner).load_published_files()
    )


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


def test_blob_uninstall_removes_published_files(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_blob_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "blob integration"})
    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code == 0, install.stderr
    info = _installation(ruyi_cli_runner)
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"

    uninstall = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")

    assert uninstall.exit_code == 0, uninstall.stderr
    assert not destination.exists()
    assert not pathlib.Path(info.install_path).exists()
    store = _integration_store(ruyi_cli_runner)
    assert store.load_published_files() == {}
    assert list(store.snapshots_dir.glob("*.json")) == []


def test_blob_resync_retries_after_conflict_resolved(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_blob_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "blob integration"})
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("user file\n", encoding="utf-8")

    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code != 0
    assert "conflict" in install.stderr
    info = _installation(ruyi_cli_runner)
    assert info.host == ""
    assert _snapshot(ruyi_cli_runner, info) is not None

    destination.unlink()
    resync = ruyi_cli_runner(
        "install",
        "--resync-integrations",
        "dev-tools/demo",
    )

    assert resync.exit_code == 0, resync.stderr
    assert destination.read_text(encoding="utf-8") == "blob integration"
    assert str(destination.resolve()) in (
        _integration_store(ruyi_cli_runner).load_published_files()
    )


def test_active_installation_selection_spans_blob_and_binary_versions(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_blob_package(ruyi_cli_runner, version="1.0.0")
    files = {"share/demo.txt": "blob one"}
    _patch_unpack(monkeypatch, files)
    first = ruyi_cli_runner("install", "dev-tools/demo")
    assert first.exit_code == 0, first.stderr
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.read_text(encoding="utf-8") == "blob one"

    _add_package(ruyi_cli_runner, version="2.0.0")
    files["share/demo.txt"] = "binary two"
    second = ruyi_cli_runner("install", "dev-tools/demo")
    assert second.exit_code == 0, second.stderr
    assert destination.read_text(encoding="utf-8") == "binary two"

    uninstall_binary = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")
    assert uninstall_binary.exit_code == 0, uninstall_binary.stderr
    assert destination.read_text(encoding="utf-8") == "blob one"

    uninstall_blob = ruyi_cli_runner("uninstall", "-y", "dev-tools/demo")
    assert uninstall_blob.exit_code == 0, uninstall_blob.stderr
    assert not destination.exists()
    assert _integration_store(ruyi_cli_runner).load_published_files() == {}


def test_blob_purge_removes_published_files(
    ruyi_cli_runner: IntegrationTestHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_plugin(ruyi_cli_runner, PLUGIN_SOURCE)
    _add_blob_package(ruyi_cli_runner)
    _patch_unpack(monkeypatch, {"share/demo.txt": "blob integration"})
    install = ruyi_cli_runner("install", "dev-tools/demo")
    assert install.exit_code == 0, install.stderr
    destination = _data_home(ruyi_cli_runner) / "applications" / "demo.desktop"
    assert destination.is_file()

    code, stderr = _run_self_uninstall_purge(ruyi_cli_runner, monkeypatch)

    assert code == 0, stderr
    assert not destination.exists()
    assert _integration_store(ruyi_cli_runner).load_published_files() == {}
