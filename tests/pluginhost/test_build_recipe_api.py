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


class _FakeRepo:
    """Minimal stub satisfying pm.repo.get_distfile_urls(decl)."""

    def get_distfile_urls(self, decl: object) -> list[str]:
        return [
            "https://mirror.example/qemu-11.0.0.tar.xz",
            "https://up.example/qemu-11.0.0.tar.xz",
        ]


class _FakeDistfileDecl:
    def __init__(self, name: str, *, fetch_restricted: bool = False) -> None:
        self.name = name
        self.checksums: dict[str, str] = {"sha256": "ab" * 32, "sha512": "cd" * 64}
        self.size: int = 999
        self._fetch_restricted = fetch_restricted

    def is_restricted(self, kind: str) -> bool:
        return kind == "fetch" and self._fetch_restricted


class _FakeSourceDecl:
    def __init__(self, names: list[str] | None) -> None:
        self._names = names

    def get_distfile_names_for_host(self, host: object) -> list[str] | None:
        return self._names


class _FakePM:
    def __init__(
        self,
        source_decl: _FakeSourceDecl | None,
        distfile_name: str = "qemu-11.0.0.tar.xz",
        *,
        fetch_restricted: bool = False,
    ) -> None:
        self.source_metadata = source_decl
        distfile = _FakeDistfileDecl(distfile_name, fetch_restricted=fetch_restricted)
        self.distfiles: dict[str, _FakeDistfileDecl] = {distfile_name: distfile}
        self.repo = _FakeRepo()


class _FakeSourceRepo:
    """Minimal stub for a CompositeRepo; Atom.match_in_repo is monkeypatched."""


def _make_ctx_with_repo(
    tmp_path: pathlib.Path,
    *,
    source_repo: object = None,
) -> "RecipeBuildCtx":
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
        distfiles_dir=str(tmp_path / "df"),
        source_repo=source_repo,  # type: ignore[arg-type]
    )


def test_source_atom_form_returns_source_input(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_repo = _FakeSourceRepo()
    fake_pm = _FakePM(_FakeSourceDecl(["qemu-11.0.0.tar.xz"]))

    def fake_parse(atom_str: str) -> object:
        class _A:
            def match_in_repo(
                self, repo: object, include_prerelease_vers: bool
            ) -> object:
                return fake_pm

        return _A()

    import ruyi.ruyipkg.atom as atom_mod

    monkeypatch.setattr(atom_mod.Atom, "parse", staticmethod(fake_parse))

    ctx = _make_ctx_with_repo(tmp_path, source_repo=fake_repo)
    src = ctx.source("source/qemu(==11.0.0)")

    assert src.name == "qemu-11.0.0.tar.xz"
    assert "https://mirror.example/qemu-11.0.0.tar.xz" in src.urls
    assert src.checksums == {"sha256": "ab" * 32, "sha512": "cd" * 64}
    assert src.size == 999
    assert src.path == tmp_path / "df" / "qemu-11.0.0.tar.xz"
    assert src.fetch_restricted is False


def test_source_atom_form_carries_fetch_restriction(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_repo = _FakeSourceRepo()
    fake_pm = _FakePM(_FakeSourceDecl(["qemu-11.0.0.tar.xz"]), fetch_restricted=True)

    def fake_parse(atom_str: str) -> object:
        class _A:
            def match_in_repo(
                self, repo: object, include_prerelease_vers: bool
            ) -> object:
                return fake_pm

        return _A()

    import ruyi.ruyipkg.atom as atom_mod

    monkeypatch.setattr(atom_mod.Atom, "parse", staticmethod(fake_parse))

    ctx = _make_ctx_with_repo(tmp_path, source_repo=fake_repo)
    src = ctx.source("source/qemu(==11.0.0)")

    assert src.fetch_restricted is True


def test_source_atom_form_no_match_raises(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_repo = _FakeSourceRepo()

    def fake_parse(atom_str: str) -> object:
        class _A:
            def match_in_repo(
                self, repo: object, include_prerelease_vers: bool
            ) -> None:
                return None

        return _A()

    import ruyi.ruyipkg.atom as atom_mod

    monkeypatch.setattr(atom_mod.Atom, "parse", staticmethod(fake_parse))

    ctx = _make_ctx_with_repo(tmp_path, source_repo=fake_repo)
    with pytest.raises(RuntimeError, match="source/missing"):
        ctx.source("source/missing(==1.0.0)")


def test_source_atom_form_non_source_package_raises(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_repo = _FakeSourceRepo()
    fake_pm = _FakePM(None)  # source_metadata is None → not a source package

    def fake_parse(atom_str: str) -> object:
        class _A:
            def match_in_repo(
                self, repo: object, include_prerelease_vers: bool
            ) -> object:
                return fake_pm

        return _A()

    import ruyi.ruyipkg.atom as atom_mod

    monkeypatch.setattr(atom_mod.Atom, "parse", staticmethod(fake_parse))

    ctx = _make_ctx_with_repo(tmp_path, source_repo=fake_repo)
    with pytest.raises(RuntimeError, match="not a source package"):
        ctx.source("source/qemu(==11.0.0)")


def test_source_atom_form_two_distfiles_raises(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_repo = _FakeSourceRepo()
    fake_pm = _FakePM(_FakeSourceDecl(["a.tar.xz", "b.tar.xz"]))

    def fake_parse(atom_str: str) -> object:
        class _A:
            def match_in_repo(
                self, repo: object, include_prerelease_vers: bool
            ) -> object:
                return fake_pm

        return _A()

    import ruyi.ruyipkg.atom as atom_mod

    monkeypatch.setattr(atom_mod.Atom, "parse", staticmethod(fake_parse))

    ctx = _make_ctx_with_repo(tmp_path, source_repo=fake_repo)
    with pytest.raises(RuntimeError, match="2 distfiles"):
        ctx.source("source/multi(==1.0.0)")


def test_source_atom_form_no_source_repo_raises(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx_with_repo(tmp_path, source_repo=None)
    with pytest.raises(RuntimeError, match="configured source set"):
        ctx.source("source/qemu(==11.0.0)")


def test_source_explicit_form_regression(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger
) -> None:
    ctx = _make_ctx_with_repo(tmp_path, source_repo=None)
    src = ctx.source(
        name="qemu-10.0.4.tar.xz",
        urls=["https://example.invalid/qemu-10.0.4.tar.xz"],
        checksums={"sha256": "ab" * 32},
        size=456,
    )
    assert src.name == "qemu-10.0.4.tar.xz"
    assert src.path == tmp_path / "df" / "qemu-10.0.4.tar.xz"
    assert src.size == 456


def test_source_atom_form_unsupported_checksum_kind_raises(
    tmp_path: pathlib.Path, ruyi_logger: RuyiLogger, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_repo = _FakeSourceRepo()
    bad_decl = _FakeDistfileDecl("qemu-11.0.0.tar.xz")
    bad_decl.checksums = {"md5": "ab" * 16}
    fake_pm = _FakePM(_FakeSourceDecl(["qemu-11.0.0.tar.xz"]))
    fake_pm.distfiles["qemu-11.0.0.tar.xz"] = bad_decl

    def fake_parse(atom_str: str) -> object:
        class _A:
            def match_in_repo(
                self, repo: object, include_prerelease_vers: bool
            ) -> object:
                return fake_pm

        return _A()

    import ruyi.ruyipkg.atom as atom_mod

    monkeypatch.setattr(atom_mod.Atom, "parse", staticmethod(fake_parse))

    ctx = _make_ctx_with_repo(tmp_path, source_repo=fake_repo)
    with pytest.raises(RuntimeError, match="unsupported checksum kind"):
        ctx.source("source/qemu(==11.0.0)")
