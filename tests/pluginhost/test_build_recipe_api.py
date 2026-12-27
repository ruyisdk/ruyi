"""Tests for RuyiBuildRecipeAPI (B5)."""

import pathlib
from typing import Any

import pytest

from ruyi.log import RuyiLogger
from ruyi.pluginhost.api import RuyiHostAPI
from ruyi.pluginhost.build_api import RecipeBuildCtx, RuyiBuildRecipeAPI, ScheduledBuild
from ruyi.pluginhost.ctx import PluginHostContext
from ruyi.ruyipkg.recipe_project import RecipeProject


def _make_recipe_phctx(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
) -> PluginHostContext[Any, Any]:
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    recipe_root = tmp_path / "recipes_proj"
    recipe_root.mkdir()
    return PluginHostContext.new(
        ruyi_logger,
        plugin_root,
        recipe_project_root=recipe_root,
    )


def _make_plain_phctx(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
) -> PluginHostContext[Any, Any]:
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    return PluginHostContext.new(ruyi_logger, plugin_root)


def test_schedule_build_registers_callable(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"

    api = RuyiBuildRecipeAPI(phctx, recipe_file)

    def build_one(ctx: object) -> None:
        pass

    api.schedule_build(build_one)

    registry = phctx.scheduled_builds_for(recipe_file)
    assert len(registry) == 1
    sb = registry[0]
    assert isinstance(sb, ScheduledBuild)
    assert sb.name == "build_one"
    assert sb.fn is build_one
    assert sb.recipe_file == recipe_file


def test_schedule_build_explicit_name(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"
    api = RuyiBuildRecipeAPI(phctx, recipe_file)

    api.schedule_build(lambda ctx: None, name="custom")

    registry = phctx.scheduled_builds_for(recipe_file)
    assert [sb.name for sb in registry] == ["custom"]


def test_schedule_build_rejects_non_callable(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"
    api = RuyiBuildRecipeAPI(phctx, recipe_file)

    with pytest.raises(RuntimeError, match="expected a callable"):
        api.schedule_build("not a function")


def test_schedule_build_accepts_lambda(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"
    api = RuyiBuildRecipeAPI(phctx, recipe_file)

    api.schedule_build(lambda ctx: None)
    assert phctx.scheduled_builds_for(recipe_file)[0].name == "<lambda>"


def test_schedule_build_rejects_callable_without_derivable_name(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    class CallableWithoutName:
        def __call__(self, ctx: Any) -> None:
            pass

    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"
    api = RuyiBuildRecipeAPI(phctx, recipe_file)

    with pytest.raises(RuntimeError, match="could not derive a name"):
        api.schedule_build(CallableWithoutName())


def test_schedule_build_rejects_duplicate_name(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"
    api = RuyiBuildRecipeAPI(phctx, recipe_file)

    api.schedule_build(lambda ctx: None, name="dup")
    with pytest.raises(RuntimeError, match="duplicate build name"):
        api.schedule_build(lambda ctx: None, name="dup")


def test_recipe_phctx_has_build_recipe_capability(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    assert "build-recipe-v1" in phctx.capabilities
    # Recipes must go through ctx.subprocess; raw subprocess is denied.
    assert "call-subprocess-v1" not in phctx.capabilities
    assert "call-subprocess-capture-v1" not in phctx.capabilities


def test_plain_phctx_does_not_have_build_recipe_capability(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_plain_phctx(tmp_path, ruyi_logger)
    assert "build-recipe-v1" not in phctx.capabilities
    assert "call-subprocess-v1" in phctx.capabilities
    assert "call-subprocess-capture-v1" in phctx.capabilities


def test_build_namespace_gated_on_capability(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_plain_phctx(tmp_path, ruyi_logger)
    host_api = RuyiHostAPI(
        phctx,
        this_file=tmp_path / "unused.star",
        this_plugin_dir=tmp_path,
        allow_host_fs_access=False,
    )
    with pytest.raises(
        RuntimeError, match="only available when loading a build recipe"
    ):
        _ = host_api.build


def test_build_namespace_available_in_recipe_context(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"
    host_api = RuyiHostAPI(
        phctx,
        this_file=recipe_file,
        this_plugin_dir=tmp_path / "recipes_proj",
        allow_host_fs_access=False,
    )
    build = host_api.build
    assert isinstance(build, RuyiBuildRecipeAPI)


def test_call_subprocess_rejected_in_recipe_context(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    phctx = _make_recipe_phctx(tmp_path, ruyi_logger)
    recipe_file = tmp_path / "recipes_proj" / "pkg.star"
    host_api = RuyiHostAPI(
        phctx,
        this_file=recipe_file,
        this_plugin_dir=tmp_path / "recipes_proj",
        allow_host_fs_access=False,
    )
    with pytest.raises(RuntimeError, match="call_subprocess_argv is not available"):
        host_api.call_subprocess_argv(["/bin/true"])
    with pytest.raises(RuntimeError, match="call_subprocess_argv is not available"):
        host_api.call_subprocess_argv(["/bin/true"], capture_output=True)


def _make_ctx(
    tmp_path: pathlib.Path,
    *,
    distfiles_dir: str | None,
) -> RecipeBuildCtx:
    project = RecipeProject(
        root=tmp_path.resolve(),
        name="test-project",
        output_dir=tmp_path.resolve() / "out",
    )
    return RecipeBuildCtx(
        project=project,
        name="test-build",
        recipe_file=tmp_path / "pkg.star",
        user_vars={},
        distfiles_dir=distfiles_dir,
    )


def test_source_returns_input_with_cache_path(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=str(tmp_path / "df"))
    src = ctx.source(
        name="qemu-10.0.4.tar.xz",
        urls=["https://example.invalid/qemu-10.0.4.tar.xz"],
        checksums={"sha256": "ab" * 32},
        size=123,
    )
    assert src.name == "qemu-10.0.4.tar.xz"
    assert src.urls == ("https://example.invalid/qemu-10.0.4.tar.xz",)
    assert src.size == 123
    assert src.path == (tmp_path / "df" / "qemu-10.0.4.tar.xz")


def test_source_rejects_name_with_separator(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=str(tmp_path / "df"))
    for bad in ("../escape", "a/b", ".", ".."):
        with pytest.raises(RuntimeError, match="name"):
            ctx.source(name=bad, urls=["u"], checksums={"sha256": "ab" * 32}, size=1)


def test_source_rejects_empty_urls(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=str(tmp_path / "df"))
    with pytest.raises(RuntimeError, match="urls"):
        ctx.source(name="x.tar", urls=[], checksums={"sha256": "ab" * 32}, size=1)


def test_source_rejects_unsupported_checksum_kind(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=str(tmp_path / "df"))
    with pytest.raises(RuntimeError, match="checksum"):
        ctx.source(name="x.tar", urls=["u"], checksums={"md5": "ab" * 16}, size=1)


def test_source_rejects_empty_checksums(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=str(tmp_path / "df"))
    with pytest.raises(RuntimeError, match="checksum"):
        ctx.source(name="x.tar", urls=["u"], checksums={}, size=1)


def test_source_without_distfiles_dir_errors(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=None)
    with pytest.raises(RuntimeError, match="source"):
        ctx.source(name="x", urls=["u"], checksums={"sha256": "ab" * 32}, size=1)


def test_subprocess_collects_sources(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=str(tmp_path / "df"))
    src = ctx.source(name="x.tar", urls=["u"], checksums={"sha256": "ab" * 32}, size=1)
    inv = ctx.subprocess(argv=["true"], sources=[src])
    assert inv.sources == (src,)


def test_subprocess_rejects_non_source(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx(tmp_path, distfiles_dir=str(tmp_path / "df"))
    with pytest.raises(RuntimeError, match="sources"):
        ctx.subprocess(argv=["true"], sources=["nope"])  # type: ignore[list-item]
