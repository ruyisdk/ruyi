"""Sandboxed Jinja2 template rendering for package integrations."""

from collections.abc import Callable, Mapping
from pathlib import Path

from jinja2.sandbox import SandboxedEnvironment

from .model import PackageInfo


def _validate_relative_path(raw_path: str) -> Path:
    if not raw_path:
        raise ValueError("template path must not be empty")

    path = Path(raw_path)
    if path.is_absolute():
        raise ValueError(f"template path must be relative: {raw_path!r}")
    if ".." in path.parts:
        raise ValueError(
            f"template path must not contain parent traversal: {raw_path!r}"
        )
    return path


def make_base_context(
    package: PackageInfo,
    commands: Mapping[str, str],
) -> dict[str, object]:
    """Build the shared template context for a package integration."""
    root = Path(package.root)
    root_resolved = root.resolve()

    def path(relative: str) -> str:
        validated = _validate_relative_path(relative)
        candidate = root / validated
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(root_resolved):
            raise ValueError(
                f"template path escapes package root: {candidate} -> {resolved}"
            )
        return str(resolved)

    return {
        "package": package,
        "root": package.root,
        "commands": dict(commands),
        "path": path,
    }


def render_jinja2(
    template: str,
    *,
    base_context: Mapping[str, object] | None = None,
    context: Mapping[str, object] | None = None,
    filters: Mapping[str, Callable[..., object]] | None = None,
) -> str:
    """Render a template in a sandboxed Jinja2 environment."""
    env = SandboxedEnvironment(
        autoescape=False,
        keep_trailing_newline=True,
    )
    if filters is not None:
        env.filters.update(filters)

    merged: dict[str, object] = {}
    if base_context is not None:
        merged.update(base_context)
    if context is not None:
        merged.update(context)

    return env.from_string(template).render(**merged)
