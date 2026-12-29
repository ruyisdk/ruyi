"""Tests for the recipe build runner (B7)."""

import pathlib
from typing import TYPE_CHECKING

import pytest

from ruyi.log import RuyiLogger
from ruyi.ruyipkg.build_runner import (
    BuildFailure,
    format_build_report,
    run_recipe,
)

if TYPE_CHECKING:
    from ruyi.config import GlobalConfig


def _make_project(tmp_path: pathlib.Path, recipe_body: str) -> pathlib.Path:
    (tmp_path / "ruyi-build-recipes.toml").write_text(
        'format = "v1"\n[project]\nname = "testproj"\n'
    )
    (tmp_path / "out").mkdir(exist_ok=True)
    recipe_dir = tmp_path / "recipes"
    recipe_dir.mkdir(exist_ok=True)
    recipe = recipe_dir / "pkg.star"
    recipe.write_text(recipe_body)
    return recipe


def test_run_recipe_dry_run(tmp_path: pathlib.Path, ruyi_logger: RuyiLogger) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(argv = ['true', 'hi'])\n"
        "\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    reports = run_recipe(ruyi_logger, recipe, dry_run=True)
    assert len(reports) == 1
    r = reports[0]
    assert r.build_name == "build_it"
    assert r.invocations[0].argv == ("true", "hi")
    assert r.exit_code == 0
    assert r.artifacts == ()


def test_run_recipe_no_scheduled_builds_errors(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(tmp_path, "RUYI = ruyi_plugin_rev(1)\n")
    with pytest.raises(RuntimeError, match="scheduled no builds"):
        run_recipe(ruyi_logger, recipe, dry_run=True)


def test_run_recipe_name_filter_selects(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_a(ctx):\n"
        "    return ctx.subprocess(argv = ['true', 'a'])\n"
        "def build_b(ctx):\n"
        "    return ctx.subprocess(argv = ['true', 'b'])\n"
        "\n"
        "RUYI.build.schedule_build(build_a)\n"
        "RUYI.build.schedule_build(build_b)\n",
    )
    reports = run_recipe(ruyi_logger, recipe, dry_run=True, selected_names=["build_b"])
    assert [r.build_name for r in reports] == ["build_b"]


def test_run_recipe_name_filter_missing_errors(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_a(ctx):\n"
        "    return ctx.subprocess(argv = ['true'])\n"
        "RUYI.build.schedule_build(build_a)\n",
    )
    with pytest.raises(RuntimeError, match="does not define the requested"):
        run_recipe(ruyi_logger, recipe, dry_run=True, selected_names=["nope"])


def test_run_recipe_user_vars(tmp_path: pathlib.Path, ruyi_logger: RuyiLogger) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    arch = ctx.var('arch')\n"
        "    return ctx.subprocess(argv = ['echo', arch])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    reports = run_recipe(
        ruyi_logger,
        recipe,
        dry_run=True,
        user_vars={"arch": "riscv64"},
    )
    assert reports[0].invocations[0].argv == ("echo", "riscv64")


def test_run_recipe_executes_and_collects_artifacts(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    artifact = out / "pkg-1.0.tar.zst"
    artifact.write_bytes(b"dummy")

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        "        argv = ['true'],\n"
        "        produces = [ctx.artifact(glob = 'pkg-*.tar.zst')],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    reports = run_recipe(ruyi_logger, recipe)
    assert len(reports) == 1
    r = reports[0]
    assert r.exit_code == 0
    assert len(r.artifacts) == 1
    ar = r.artifacts[0]
    assert ar.path == artifact
    assert ar.size == 5
    assert len(ar.checksums["sha256"]) == 64
    assert len(ar.checksums["sha512"]) == 128
    # The placeholder content is not a real zstd stream: the scan failure is
    # swallowed and no sidecar is written.
    assert ar.abi_sidecar is None
    assert not (out / "pkg-1.0.tar.zst.abi.toml").exists()


def test_run_recipe_removes_stale_sidecar_when_scan_fails(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    artifact = out / "pkg-1.0.tar.zst"
    artifact.write_bytes(b"dummy")
    stale = out / "pkg-1.0.tar.zst.abi.toml"
    stale.write_text("# stale sidecar\n", encoding="utf-8")

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        "        argv = ['true'],\n"
        "        produces = [ctx.artifact(glob = 'pkg-*.tar.zst')],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    reports = run_recipe(ruyi_logger, recipe)
    assert reports[0].artifacts[0].abi_sidecar is None
    assert not stale.exists()


def test_run_recipe_removes_stale_sidecar_before_build(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    artifact = out / "pkg-1.0.tar.zst"
    artifact.write_bytes(b"dummy")
    stale = out / "pkg-1.0.tar.zst.abi.toml"
    stale.write_text("# stale sidecar\n", encoding="utf-8")

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        f"        argv = ['test', '!', '-e', '{stale}'],\n"
        "        produces = [ctx.artifact(glob = 'pkg-*.tar.zst')],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    # The test command fails the build if the sidecar is still present, so a
    # successful run proves it was invalidated before the build started.
    reports = run_recipe(ruyi_logger, recipe)
    assert reports[0].exit_code == 0
    assert not stale.exists()


def test_run_recipe_forwards_artifact_exclude_to_abi_scan(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    import tarfile

    from tests.ruyipkg.abi._elfbuilder import build_elf

    out = tmp_path / "out"
    out.mkdir(exist_ok=True)

    staging = tmp_path / "staging"
    (staging / "bin").mkdir(parents=True)
    (staging / "drop").mkdir(parents=True)
    (staging / "bin" / "keep").write_bytes(build_elf(e_machine=62))
    (staging / "drop" / "skip").write_bytes(build_elf(e_machine=243))

    archive = out / "pkg.tar"
    with tarfile.open(archive, mode="w") as tf:
        tf.add(staging / "bin" / "keep", arcname="bin/keep")
        tf.add(staging / "drop" / "skip", arcname="drop/skip")

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        "        argv = ['true'],\n"
        "        produces = [\n"
        "            ctx.artifact(glob = 'pkg.tar', exclude = ['drop/**']),\n"
        "        ],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    reports = run_recipe(ruyi_logger, recipe)
    assert len(reports) == 1

    sidecar = out / "pkg.tar.abi.toml"
    assert sidecar.is_file()
    text = sidecar.read_text(encoding="utf-8")
    assert "e_machines = [62]" in text
    assert "excluded_count = 1" in text
    assert "243" not in text


def test_run_recipe_forwards_artifact_strip_components_to_abi_scan(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    import tarfile

    from tests.ruyipkg.abi._elfbuilder import build_elf

    out = tmp_path / "out"
    out.mkdir(exist_ok=True)

    staging = tmp_path / "staging"
    (staging / "pkg" / "bin").mkdir(parents=True)
    (staging / "pkg" / "drop").mkdir(parents=True)
    (staging / "pkg" / "bin" / "keep").write_bytes(build_elf(e_machine=62))
    (staging / "pkg" / "drop" / "skip").write_bytes(build_elf(e_machine=243))

    archive = out / "pkg.tar"
    with tarfile.open(archive, mode="w") as tf:
        tf.add(staging / "pkg" / "bin" / "keep", arcname="pkg/bin/keep")
        tf.add(staging / "pkg" / "drop" / "skip", arcname="pkg/drop/skip")

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        "        argv = ['true'],\n"
        "        produces = [\n"
        "            ctx.artifact(\n"
        "                glob = 'pkg.tar',\n"
        "                exclude = ['drop/**'],\n"
        "                strip_components = 1,\n"
        "            ),\n"
        "        ],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    reports = run_recipe(ruyi_logger, recipe)
    assert len(reports) == 1

    sidecar = out / "pkg.tar.abi.toml"
    assert sidecar.is_file()
    text = sidecar.read_text(encoding="utf-8")
    assert 'paths = ["bin/keep"]' in text
    assert "e_machines = [62]" in text
    assert "excluded_count = 1" in text
    assert "243" not in text


def test_run_recipe_missing_artifact_fails(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        "        argv = ['true'],\n"
        "        produces = [ctx.artifact(glob = 'nope-*.tar')],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    with pytest.raises(RuntimeError, match="matched no files"):
        run_recipe(ruyi_logger, recipe)


def test_run_recipe_non_zero_exit_raises_build_failure(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(argv = ['false'])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    with pytest.raises(BuildFailure) as excinfo:
        run_recipe(ruyi_logger, recipe)
    assert excinfo.value.exit_code != 0
    assert excinfo.value.build_name == "build_it"


def test_run_recipe_supports_ruyi_build_load(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    (tmp_path / "ruyi-build-recipes.toml").write_text('format = "v1"\n')
    (tmp_path / "out").mkdir(exist_ok=True)
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "common.star").write_text("GREETING = 'hi from lib'\n")

    recipe = tmp_path / "recipes" / "pkg.star"
    recipe.parent.mkdir()
    recipe.write_text(
        "RUYI = ruyi_plugin_rev(1)\n"
        "load('ruyi-build://lib/common.star', 'GREETING')\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(argv = ['echo', GREETING])\n"
        "RUYI.build.schedule_build(build_it)\n"
    )

    reports = run_recipe(ruyi_logger, recipe, dry_run=True)
    assert reports[0].invocations[0].argv == ("echo", "hi from lib")


def test_format_build_report_is_reasonable(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(argv = ['true'])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    reports = run_recipe(ruyi_logger, recipe, dry_run=True)
    text = format_build_report(reports[0])
    assert 'build_name = "build_it"' in text
    assert "[[invocations]]" in text


def test_format_build_report_includes_artifacts(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    (out / "pkg-1.0.tar.zst").write_bytes(b"dummy")

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        "        argv = ['true'],\n"
        "        produces = [ctx.artifact(glob = 'pkg-*.tar.zst')],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    reports = run_recipe(ruyi_logger, recipe)
    text = format_build_report(reports[0])
    ar = reports[0].artifacts[0]
    assert "[[artifacts]]" in text
    assert f'path = "{ar.path}"' in text
    assert f"size = {ar.size}" in text
    assert f'sha256 = "{ar.checksums["sha256"]}"' in text
    assert f'sha512 = "{ar.checksums["sha512"]}"' in text


def test_run_recipe_rejects_non_invocation_return(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return 'not-an-invocation'\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    with pytest.raises(RuntimeError, match="expected Invocation"):
        run_recipe(ruyi_logger, recipe, dry_run=True)


def test_run_recipe_rejects_list_with_non_invocation(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return [ctx.subprocess(argv = ['true']), 42]\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    with pytest.raises(RuntimeError, match="expected Invocation"):
        run_recipe(ruyi_logger, recipe, dry_run=True)


def test_run_recipe_rejects_empty_list(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return []\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    with pytest.raises(RuntimeError, match="empty list"):
        run_recipe(ruyi_logger, recipe, dry_run=True)


def _fake_cfg(tmp_path: pathlib.Path) -> "GlobalConfig":
    import types
    from typing import cast

    distfiles = tmp_path / "distfiles"
    distfiles.mkdir(exist_ok=True)

    cfg = types.SimpleNamespace()
    cfg.ensure_distfiles_dir = lambda: str(distfiles)
    cfg.logger = None  # materialize_source is monkeypatched; logger unused
    return cast("GlobalConfig", cfg)


def _boom(cfg: object, src: object) -> None:
    raise AssertionError("materialize_source must not be called in dry-run")


def test_run_recipe_materializes_sources_before_run(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ruyi.ruyipkg import build_runner

    calls: list[str] = []
    monkeypatch.setattr(
        build_runner, "materialize_source", lambda cfg, src: calls.append(src.name)
    )

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    src = ctx.source('src.tar', urls=['http://example.com/src.tar'],\n"
        "        checksums={'sha256': 'a' * 64}, size=1)\n"
        "    return ctx.subprocess(argv=['true'], sources=[src])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    run_recipe(ruyi_logger, recipe, cfg=_fake_cfg(tmp_path))
    assert calls == ["src.tar"]


def test_run_recipe_dry_run_skips_materialization(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ruyi.ruyipkg import build_runner

    monkeypatch.setattr(build_runner, "materialize_source", _boom)

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    src = ctx.source('src.tar', urls=['http://example.com/src.tar'],\n"
        "        checksums={'sha256': 'a' * 64}, size=1)\n"
        "    return ctx.subprocess(argv=['true'], sources=[src])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    # Must not call materialize_source; must not raise
    run_recipe(ruyi_logger, recipe, dry_run=True, cfg=_fake_cfg(tmp_path))


def test_run_recipe_source_without_cfg_errors(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    src = ctx.source('src.tar', urls=['http://example.com/src.tar'],\n"
        "        checksums={'sha256': 'a' * 64}, size=1)\n"
        "    return ctx.subprocess(argv=['true'], sources=[src])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    with pytest.raises(RuntimeError, match="source"):
        run_recipe(ruyi_logger, recipe, dry_run=True)


def test_run_recipe_materializes_shared_source_once(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ruyi.ruyipkg import build_runner

    calls: list[str] = []
    monkeypatch.setattr(
        build_runner, "materialize_source", lambda cfg, src: calls.append(src.name)
    )

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    src = ctx.source('src.tar', urls=['http://example.com/src.tar'],\n"
        "        checksums={'sha256': 'a' * 64}, size=1)\n"
        "    inv1 = ctx.subprocess(argv=['true'], sources=[src])\n"
        "    inv2 = ctx.subprocess(argv=['true'], sources=[src])\n"
        "    return [inv1, inv2]\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    run_recipe(ruyi_logger, recipe, cfg=_fake_cfg(tmp_path))
    assert len(calls) == 1


def test_run_recipe_rejects_conflicting_sources_sharing_a_path(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ruyi.ruyipkg import build_runner

    def _boom(cfg: object, src: object) -> None:
        raise AssertionError("must raise before materializing any source")

    monkeypatch.setattr(build_runner, "materialize_source", _boom)

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    a = ctx.source('src.tar', urls=['http://example.com/a'],\n"
        "        checksums={'sha256': 'a' * 64}, size=1)\n"
        "    b = ctx.source('src.tar', urls=['http://example.com/b'],\n"
        "        checksums={'sha256': 'b' * 64}, size=2)\n"
        "    inv1 = ctx.subprocess(argv=['true'], sources=[a])\n"
        "    inv2 = ctx.subprocess(argv=['true'], sources=[b])\n"
        "    return [inv1, inv2]\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    with pytest.raises(RuntimeError, match="conflicting source"):
        run_recipe(ruyi_logger, recipe, cfg=_fake_cfg(tmp_path))


def test_build_report_includes_sources(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ruyi.ruyipkg import build_runner

    monkeypatch.setattr(build_runner, "materialize_source", lambda cfg, src: None)

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    src = ctx.source('src.tar', urls=['http://example.com/src.tar'],\n"
        "        checksums={'sha256': 'a' * 64}, size=1234)\n"
        "    return ctx.subprocess(argv=['true'], sources=[src])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    report = run_recipe(ruyi_logger, recipe, cfg=_fake_cfg(tmp_path))[0]
    assert len(report.sources) == 1
    assert report.sources[0].name == "src.tar"
    text = format_build_report(report)
    assert "[[sources]]" in text
    assert 'name = "src.tar"' in text
    assert "sha256 =" in text


def test_run_recipe_output_dir_override(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    override_out = tmp_path / "override_out"
    override_out.mkdir()
    (override_out / "overridden.tar.zst").write_bytes(b"ok")

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    return ctx.subprocess(\n"
        "        argv = ['true'],\n"
        "        produces = [ctx.artifact(glob = '*.tar.zst')],\n"
        "    )\n"
        "RUYI.build.schedule_build(build_it)\n",
    )
    reports = run_recipe(ruyi_logger, recipe, output_dir_override=override_out)
    assert len(reports) == 1
    assert len(reports[0].artifacts) == 1
    assert (
        reports[0].artifacts[0].path == (override_out / "overridden.tar.zst").resolve()
    )


def test_with_output_dir_preserves_repos(tmp_path: pathlib.Path) -> None:
    from ruyi.ruyipkg.build_runner import _with_output_dir
    from ruyi.ruyipkg.recipe_project import RecipeProject
    from ruyi.ruyipkg.repo import RepoEntry

    repo_entry = RepoEntry(
        id="my-repo",
        name="My Repo",
        remote=None,
        branch="main",
        local_path=str(tmp_path),
        priority=0,
        active=True,
        is_system=False,
    )
    project = RecipeProject(
        root=tmp_path,
        name="testproj",
        output_dir=tmp_path / "out",
        repos=(repo_entry,),
    )
    new_out = tmp_path / "new_out"
    updated = _with_output_dir(project, new_out)
    assert updated.repos == (repo_entry,)
    assert updated.output_dir == new_out.resolve()


def test_run_recipe_atom_source_resolves_and_materializes(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    """build_recipe_composite_repo is called, and atom-resolved SourceInput is materialized."""
    from unittest.mock import MagicMock

    from ruyi.pluginhost.build_api import SourceInput
    from ruyi.ruyipkg import build_runner

    resolved_src = SourceInput(
        name="qemu-11.0.0.tar.xz",
        urls=("http://example.com/qemu-11.0.0.tar.xz",),
        checksums={"sha256": "b" * 64},
        size=42,
        path=tmp_path / "distfiles" / "qemu-11.0.0.tar.xz",
    )

    fake_repo = MagicMock()
    monkeypatch.setattr(
        build_runner,
        "build_recipe_composite_repo",
        lambda cfg, project: fake_repo,
    )

    materialized: list[str] = []
    monkeypatch.setattr(
        build_runner,
        "materialize_source",
        lambda cfg, src: materialized.append(src.name),
    )

    # Patch RecipeBuildCtx._source_from_atom so we don't need a real index.
    from ruyi.pluginhost import build_api

    monkeypatch.setattr(
        build_api.RecipeBuildCtx,
        "_source_from_atom",
        lambda self, atom_str: resolved_src,
    )

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    src = ctx.source('source/qemu(==11.0.0)')\n"
        "    return ctx.subprocess(argv=['true'], sources=[src])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    reports = run_recipe(ruyi_logger, recipe, cfg=_fake_cfg(tmp_path))
    assert len(reports) == 1
    assert len(reports[0].sources) == 1
    assert reports[0].sources[0].name == "qemu-11.0.0.tar.xz"
    assert materialized == ["qemu-11.0.0.tar.xz"]


def test_run_recipe_atom_source_dry_run_reports_but_does_not_materialize(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In dry-run mode, atom-resolved sources appear in the report but are not fetched."""
    from unittest.mock import MagicMock

    from ruyi.pluginhost.build_api import SourceInput
    from ruyi.ruyipkg import build_runner

    resolved_src = SourceInput(
        name="qemu-11.0.0.tar.xz",
        urls=("http://example.com/qemu-11.0.0.tar.xz",),
        checksums={"sha256": "b" * 64},
        size=42,
        path=tmp_path / "distfiles" / "qemu-11.0.0.tar.xz",
    )

    fake_repo = MagicMock()
    monkeypatch.setattr(
        build_runner,
        "build_recipe_composite_repo",
        lambda cfg, project: fake_repo,
    )

    monkeypatch.setattr(build_runner, "materialize_source", _boom)

    from ruyi.pluginhost import build_api

    monkeypatch.setattr(
        build_api.RecipeBuildCtx,
        "_source_from_atom",
        lambda self, atom_str: resolved_src,
    )

    recipe = _make_project(
        tmp_path,
        "RUYI = ruyi_plugin_rev(1)\n"
        "def build_it(ctx):\n"
        "    src = ctx.source('source/qemu(==11.0.0)')\n"
        "    return ctx.subprocess(argv=['true'], sources=[src])\n"
        "RUYI.build.schedule_build(build_it)\n",
    )

    reports = run_recipe(ruyi_logger, recipe, dry_run=True, cfg=_fake_cfg(tmp_path))
    assert len(reports) == 1
    assert len(reports[0].sources) == 1
    assert reports[0].sources[0].name == "qemu-11.0.0.tar.xz"
