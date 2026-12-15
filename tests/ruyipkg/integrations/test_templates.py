"""Tests for the integration template renderer."""

from pathlib import Path

from jinja2 import TemplateError
from jinja2.exceptions import SecurityError
import pytest

from ruyi.ruyipkg.integrations.model import PackageInfo
from ruyi.ruyipkg.integrations.templates import make_base_context, render_jinja2


def _package(root: Path) -> PackageInfo:
    return PackageInfo(
        category="toolchain",
        name="gcc",
        version="1.0",
        host="riscv64-unknown-linux-gnu",
        root=str(root),
    )


def test_base_context_exposes_package_root_commands_and_path(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    package = _package(root)
    commands = {"gcc": "/usr/bin/gcc"}
    base = make_base_context(package, commands)

    assert base["package"] is package
    assert base["root"] == str(root)
    assert base["commands"] == commands

    path_fn = base["path"]
    assert callable(path_fn)
    result = path_fn("bin/gcc")
    assert isinstance(result, str)  # for pyright and type safety
    assert Path(result) == root.resolve() / "bin/gcc"
    assert Path(result).is_absolute()


@pytest.mark.parametrize(
    "bad_path",
    ["", "/etc/passwd", "../escape", "bin/../../escape", "..", "bin/.."],
)
def test_base_context_path_rejects_traversal(tmp_path: Path, bad_path: str) -> None:
    base = make_base_context(_package(tmp_path / "pkg"), {})
    path_fn = base["path"]
    assert callable(path_fn)
    with pytest.raises(ValueError):
        path_fn(bad_path)


def test_base_context_path_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (root / "link.txt").symlink_to(outside)

    path_fn = make_base_context(_package(root), {})["path"]
    assert callable(path_fn)
    with pytest.raises(ValueError):
        path_fn("link.txt")


def test_render_substitutes_base_context(tmp_path: Path) -> None:
    package = _package(tmp_path / "pkg")
    base = make_base_context(package, {"gcc": "/usr/bin/gcc"})

    rendered = render_jinja2(
        "{{ package.name }}|{{ root }}|{{ commands.gcc }}|{{ path('bin/gcc') }}",
        base_context=base,
    )

    assert rendered == (
        f"gcc|{package.root}|/usr/bin/gcc|{(tmp_path / 'pkg').resolve() / 'bin/gcc'}"
    )


def test_render_merges_context_and_filters() -> None:
    rendered = render_jinja2(
        "{{ greeting }} {{ name | decorate }} {{ name | upper }}",
        base_context={"greeting": "hello", "name": "base"},
        context={"name": "world"},
        filters={"decorate": lambda value: f"<{value}>"},
    )
    assert rendered == "hello <world> WORLD"


def test_render_context_overrides_base_context() -> None:
    rendered = render_jinja2(
        "{{ value }}",
        base_context={"value": "base", "other": "kept"},
        context={"value": "extra"},
    )
    assert rendered == "extra"


def test_render_uses_sandbox() -> None:
    with pytest.raises((SecurityError, TemplateError)):
        render_jinja2("{{ ''.__class__.__mro__ }}")


def test_render_propagates_template_errors() -> None:
    with pytest.raises(TemplateError):
        render_jinja2("{{ unclosed")
