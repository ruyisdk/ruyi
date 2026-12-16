"""Tests for on-demand integration entrypoint loading."""

from collections.abc import Mapping

import pytest

from ruyi.log import RuyiLogger
from ruyi.pluginhost.api import RuyiHostAPI
from ruyi.pluginhost.ctx import PluginHostContext
from ruyi.pluginhost.integrations import load_integration_entrypoint
from ruyi.ruyipkg.integrations.model import (
    FileRepresentation,
    ManagedFile,
    ManagedFileSpec,
    PackageInfo,
    SourceHandle,
)

from ..fixtures import RuyiFileFixtureFactory


class _FakeCtx:
    hook_id = "desktop"
    plugin_id = "ruyi-integration-fixture"
    kind = "fixture"
    package = PackageInfo(
        category="dev-tools",
        name="demo",
        version="1.0.0",
        host="riscv64-unknown-linux-gnu",
        root="/tmp/demo",
    )
    commands: Mapping[str, str] = {}

    def __init__(self) -> None:
        self.params: dict[str, object] = {}

    def resolve_source(
        self,
        path_or_paths: str | list[str],
    ) -> SourceHandle:
        raise NotImplementedError

    def resource_id(self, name: str) -> str:
        return f"demo-{name}"

    def file(
        self,
        base: str,
        relative_path: str,
        content: str | bytes,
        executable: bool = False,
    ) -> ManagedFile:
        data = content.encode("utf-8") if isinstance(content, str) else content
        return ManagedFileSpec(
            hook_id=self.hook_id,
            kind=self.kind,
            logical_key=f"{self.hook_id}:{relative_path}",
            base=base,
            relative_path=relative_path,
            representation=FileRepresentation(
                content=data,
                executable=executable,
            ),
        )

    def symlink(
        self,
        base: str,
        relative_path: str,
        target: str,
    ) -> ManagedFile:
        raise NotImplementedError


def _spec_content(files: object) -> bytes:
    assert isinstance(files, list)
    assert len(files) == 1
    spec = files[0]
    assert isinstance(spec, ManagedFileSpec)
    assert isinstance(spec.representation, FileRepresentation)
    return spec.representation.content


def test_loads_entrypoint_on_demand_and_invokes(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("integration_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert not phctx.is_plugin_loaded("ruyi-integration-fixture")

        entrypoint = load_integration_entrypoint(phctx, "fixture")
        assert phctx.is_plugin_loaded("ruyi-integration-fixture")

        files = entrypoint(_FakeCtx(), {"greeting": "hello"})
        assert _spec_content(files) == b"hello:desktop"


def test_binds_base_context_during_call_and_restores_afterwards(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("integration_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        entrypoint = load_integration_entrypoint(phctx, "fixture")
        plugin_dir = plugin_root / "ruyi-integration-fixture"
        host_api = RuyiHostAPI(
            phctx,
            this_file=plugin_dir / "mod.star",
            this_plugin_dir=plugin_dir,
            allow_host_fs_access=False,
        )
        probe = "{{ greeting | default('unbound') }}"

        assert host_api.jinja2.render(probe) == "unbound"

        with host_api.jinja2.bind_base_context({"greeting": "outer"}):
            files = entrypoint(_FakeCtx(), {"greeting": "inner"})
            assert _spec_content(files) == b"inner:desktop"
            assert host_api.jinja2.render(probe) == "outer"

        assert host_api.jinja2.render(probe) == "unbound"


def test_restores_base_context_when_entrypoint_raises(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("integration_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        entrypoint = load_integration_entrypoint(phctx, "failing")
        host_api = RuyiHostAPI(
            phctx,
            this_file=plugin_root / "unused.star",
            this_plugin_dir=plugin_root,
            allow_host_fs_access=False,
        )
        probe = "{{ greeting | default('unbound') }}"

        with pytest.raises(RuntimeError, match="boom"):
            entrypoint(_FakeCtx(), {"greeting": "bound"})

        assert host_api.jinja2.render(probe) == "unbound"


def test_loads_entrypoint_through_alias(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("integration_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)

        entrypoint = load_integration_entrypoint(phctx, "alias")
        assert phctx.is_plugin_loaded("ruyi-integration-alias")

        files = entrypoint(_FakeCtx(), {"greeting": "aliased"})
        assert _spec_content(files) == b"aliased:desktop"


def test_missing_plugin_raises_runtime_error(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("integration_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)

        with pytest.raises(RuntimeError, match="ruyi-integration-missing"):
            load_integration_entrypoint(phctx, "missing")


def test_missing_entrypoint_raises_runtime_error(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("integration_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)

        with pytest.raises(RuntimeError, match="generate_integration_v1"):
            load_integration_entrypoint(phctx, "noentry")


def test_non_callable_entrypoint_raises_runtime_error(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("integration_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)

        with pytest.raises(RuntimeError, match="not callable"):
            load_integration_entrypoint(phctx, "notcallable")
