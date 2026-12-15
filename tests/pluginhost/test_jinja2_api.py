import pathlib
from typing import Any

import pytest

from ruyi.log import RuyiLogger
from ruyi.pluginhost.api import RuyiHostAPI, make_ruyi_plugin_api_for_module
from ruyi.pluginhost.ctx import PluginHostContext, PluginLoadMode


def _make_api(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
    mode: PluginLoadMode = PluginLoadMode.PACKAGE_PLUGIN,
) -> RuyiHostAPI:
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir(exist_ok=True)
    recipe_project_root: pathlib.Path | None = None
    if mode is PluginLoadMode.BUILD_RECIPE:
        recipe_project_root = tmp_path / "recipe_project"
        recipe_project_root.mkdir(exist_ok=True)
    phctx: PluginHostContext[Any, Any] = PluginHostContext.new(
        ruyi_logger,
        plugin_root,
        recipe_project_root=recipe_project_root,
    )
    this_file = plugin_root / "mod.star"
    factory = make_ruyi_plugin_api_for_module(
        phctx,
        this_file,
        plugin_root,
        mode,
    )
    return factory(1)


@pytest.mark.parametrize(
    "mode",
    [
        PluginLoadMode.PACKAGE_PLUGIN,
        PluginLoadMode.COMMAND_PLUGIN,
        PluginLoadMode.BUILD_RECIPE,
    ],
)
def test_jinja2_v1_feature_is_available_in_all_load_modes(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
    mode: PluginLoadMode,
) -> None:
    api = _make_api(tmp_path, ruyi_logger, mode)
    assert api.has_feature("jinja2-v1")
    assert api.jinja2.render("{{ what }}", {"what": "ok"}) == "ok"


def test_jinja2_render_basic(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
) -> None:
    api = _make_api(tmp_path, ruyi_logger)
    assert (
        api.jinja2.render("Hello {{ name }}!", context={"name": "Ruyi"})
        == "Hello Ruyi!"
    )


def test_jinja2_render_merges_bound_base_context(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
) -> None:
    api = _make_api(tmp_path, ruyi_logger)
    with api.jinja2.bind_base_context({"package": "demo", "root": "/opt/demo"}):
        rendered = api.jinja2.render(
            "{{ package }}:{{ root }}:{{ extra }}:{{ package }}",
            context={"extra": "value", "package": "override"},
        )
    assert rendered == "override:/opt/demo:value:override"


def test_jinja2_render_custom_filters(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
) -> None:
    api = _make_api(tmp_path, ruyi_logger)
    rendered = api.jinja2.render(
        "{{ name | shout }}",
        context={"name": "ruyi"},
        filters={"shout": lambda value: f"{value}!"},
    )
    assert rendered == "ruyi!"


def test_jinja2_bind_base_context_restores_previous_binding(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
) -> None:
    api = _make_api(tmp_path, ruyi_logger)
    template = "{{ value | default('unbound') }}"

    assert api.jinja2.render(template) == "unbound"

    with api.jinja2.bind_base_context({"value": "outer"}):
        assert api.jinja2.render(template) == "outer"

        with api.jinja2.bind_base_context({"value": "inner"}):
            assert api.jinja2.render(template) == "inner"

        assert api.jinja2.render(template) == "outer"

        with pytest.raises(RuntimeError, match="boom"):
            with api.jinja2.bind_base_context({"value": "exception"}):
                assert api.jinja2.render(template) == "exception"
                raise RuntimeError("boom")

        assert api.jinja2.render(template) == "outer"

    assert api.jinja2.render(template) == "unbound"
