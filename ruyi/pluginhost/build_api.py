"""Build-recipe-only additions to the RuyiHostAPI.

Only reachable from inside a phctx where ``recipe_project_root`` is set
(which in turn causes the ``build-recipe-v1`` capability to be granted
and ``call-subprocess-v1`` to be revoked).

At load time the recipe module gets a ``RUYI.build`` namespace exposing
:meth:`RuyiBuildRecipeAPI.schedule_build`. At build time, each scheduled
callable is invoked with a :class:`RecipeBuildCtx` that returns plans
(:class:`Invocation`, :class:`Artifact`) rather than executing anything.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import os
import pathlib
from typing import TYPE_CHECKING, NamedTuple, overload

from ..ruyipkg.checksum import SUPPORTED_CHECKSUM_KINDS
from ..ruyipkg.recipe_project import RecipeProject, safe_join

if TYPE_CHECKING:
    from ..ruyipkg.composite_repo import CompositeRepo
    from .ctx import PluginHostContext
    from .traits import SupportsEvalFunction, SupportsGetOption


class ScheduledBuild(NamedTuple):
    """A single build registered by a recipe at load time."""

    name: str
    fn: object
    recipe_file: pathlib.Path


@dataclass(frozen=True)
class Invocation:
    """A declarative plan for a single subprocess invocation.

    Produced by ``ctx.subprocess(...)``. The executor (B7) is responsible
    for actually running it and, after a zero-exit, resolving the
    :class:`Artifact` globs in :attr:`produces`.
    """

    argv: tuple[str, ...]
    cwd: pathlib.Path
    env: Mapping[str, str] = field(default_factory=dict)
    produces: tuple["Artifact", ...] = ()
    sources: tuple["SourceInput", ...] = ()


@dataclass(frozen=True)
class SourceInput:
    """A declared source archive to be fetched and cached before building."""

    name: str
    urls: tuple[str, ...]
    checksums: Mapping[str, str]
    size: int
    path: pathlib.Path
    fetch_restricted: bool = False


@dataclass(frozen=True)
class Artifact:
    """A declared build output matched against a glob under ``root``."""

    glob: str
    root: pathlib.Path
    exclude: tuple[str, ...] = ()
    strip_components: int = 0


class RuyiBuildRecipeAPI:
    """The ``RUYI.build`` namespace for build-recipe modules (load time)."""

    def __init__(
        self,
        phctx: "PluginHostContext[SupportsGetOption, SupportsEvalFunction]",
        recipe_file: pathlib.Path,
    ) -> None:
        self._phctx = phctx
        self._recipe_file = recipe_file

    def schedule_build(
        self,
        fn: object,
        name: str | None = None,
    ) -> None:
        """Register a scheduled build callable.

        Must be called at module top level. ``name`` defaults to the
        callable's ``__name__``; duplicate names within the same recipe
        file raise :class:`RuntimeError`.
        """

        if not callable(fn):
            raise RuntimeError(
                f"schedule_build: expected a callable, got {type(fn).__name__}"
            )

        resolved_name = name if name is not None else getattr(fn, "__name__", None)
        if not isinstance(resolved_name, str) or not resolved_name:
            raise RuntimeError(
                "schedule_build: could not derive a name from the callable; "
                "pass name=... explicitly"
            )

        registry = self._phctx.scheduled_builds_for(self._recipe_file)
        if any(sb.name == resolved_name for sb in registry):
            raise RuntimeError(
                f"schedule_build: duplicate build name {resolved_name!r} "
                f"in recipe {self._recipe_file}"
            )
        registry.append(
            ScheduledBuild(
                name=resolved_name,
                fn=fn,
                recipe_file=self._recipe_file,
            )
        )


def _validate_size(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError("ctx.source: size must be a non-negative integer")
    return value


def _validate_checksums(checksums: "Mapping[str, str]") -> None:
    if not checksums:
        raise RuntimeError("ctx.source: checksums must be a non-empty mapping")
    for kind in checksums:
        if kind not in SUPPORTED_CHECKSUM_KINDS:
            raise RuntimeError(
                f"ctx.source: unsupported checksum kind {kind!r}; "
                f"supported: {sorted(SUPPORTED_CHECKSUM_KINDS)}"
            )


def _validate_strip_components(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RuntimeError(
            "ctx.artifact: strip_components must be a non-negative integer"
        )
    return value


_MISSING = object()


class RecipeBuildCtx:
    """The per-build ``ctx`` object passed to each scheduled callable.

    All methods return *plans* — they do not execute subprocesses or
    touch the filesystem beyond path resolution and traversal checks.
    """

    def __init__(
        self,
        project: RecipeProject,
        name: str,
        recipe_file: pathlib.Path,
        user_vars: Mapping[str, str],
        distfiles_dir: str | None = None,
        source_repo: "CompositeRepo | None" = None,
    ) -> None:
        self._project = project
        self._name = name
        self._recipe_file = recipe_file
        self._user_vars = dict(user_vars)
        self._distfiles_dir = distfiles_dir
        self._source_repo = source_repo

    @property
    def name(self) -> str:
        return self._name

    @property
    def recipe_file(self) -> str:
        return str(self._recipe_file)

    @property
    def repo_root(self) -> str:
        return str(self._project.root)

    def repo_path(self, rel: str) -> str:
        return str(safe_join(self._project.root, rel))

    def var(self, name: str, default: object = _MISSING) -> str:
        if name in self._user_vars:
            return self._user_vars[name]
        if default is _MISSING:
            raise RuntimeError(
                f"ctx.var: no value provided for {name!r} and no default given"
            )
        if not isinstance(default, str):
            raise RuntimeError(
                f"ctx.var: default for {name!r} must be a string "
                f"(got {type(default).__name__})"
            )
        return default

    @overload
    def source(self, atom: str, /) -> "SourceInput": ...

    @overload
    def source(
        self,
        name: str,
        urls: "list[str] | tuple[str, ...]",
        checksums: "Mapping[str, str]",
        size: int,
    ) -> "SourceInput": ...

    def source(
        self,
        name: str,
        urls: "list[str] | tuple[str, ...] | object" = _MISSING,
        checksums: "Mapping[str, str] | object" = _MISSING,
        size: "int | object" = _MISSING,
    ) -> "SourceInput":
        if urls is _MISSING:
            return self._source_from_atom(name)
        return self._source_explicit(
            name,
            urls,  # type: ignore[arg-type]
            checksums,  # type: ignore[arg-type]
            size,  # type: ignore[arg-type]
        )

    def _source_from_atom(self, atom_str: str) -> "SourceInput":
        if self._source_repo is None:
            raise RuntimeError(
                "ctx.source: atom resolution needs a configured source set "
                "(the marker declared no [[repos]])"
            )
        if self._distfiles_dir is None:
            raise RuntimeError(
                "ctx.source requires the build-package distfiles directory, "
                "which is not available here"
            )
        from ..ruyipkg.atom import Atom

        atom = Atom.parse(atom_str)
        pm = atom.match_in_repo(self._source_repo, include_prerelease_vers=True)
        if pm is None:
            raise RuntimeError(
                f"ctx.source: no package matches atom {atom_str!r} in the recipe source set"
            )
        src_meta = pm.source_metadata
        if src_meta is None:
            raise RuntimeError(f"ctx.source: atom {atom_str!r} is not a source package")
        names = src_meta.get_distfile_names_for_host("")
        if not names or len(names) != 1:
            n = len(names) if names else 0
            raise RuntimeError(
                f"ctx.source: resolves a single archive, but atom {atom_str!r} "
                f"declares {n} distfiles"
            )
        name = names[0]
        if not name or os.path.basename(name) != name or name in {".", ".."}:
            raise RuntimeError(
                f"ctx.source: name must be a bare filename with no path separators, "
                f"got {name!r}"
            )
        decl = pm.distfiles[name]
        urls = pm.repo.get_distfile_urls(decl)
        checksums = decl.checksums
        size = decl.size
        _validate_checksums(checksums)
        return SourceInput(
            name=name,
            urls=tuple(urls),
            checksums=dict(checksums),
            size=_validate_size(size),
            path=pathlib.Path(self._distfiles_dir) / name,
            fetch_restricted=decl.is_restricted("fetch"),
        )

    def _source_explicit(
        self,
        name: str,
        urls: "list[str] | tuple[str, ...]",
        checksums: "Mapping[str, str]",
        size: int,
    ) -> "SourceInput":
        if self._distfiles_dir is None:
            raise RuntimeError(
                "ctx.source requires the build-package distfiles directory, "
                "which is not available here"
            )
        if not name or os.path.basename(name) != name or name in {".", ".."}:
            raise RuntimeError(
                f"ctx.source: name must be a bare filename with no path separators, "
                f"got {name!r}"
            )
        urls_tuple = tuple(urls)
        if not urls_tuple:
            raise RuntimeError("ctx.source: urls must be a non-empty sequence")
        _validate_checksums(checksums)
        return SourceInput(
            name=name,
            urls=urls_tuple,
            checksums=dict(checksums),
            size=_validate_size(size),
            path=pathlib.Path(self._distfiles_dir) / name,
        )

    def subprocess(
        self,
        argv: list[str] | tuple[str, ...],
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        produces: list["Artifact"] | tuple["Artifact", ...] = (),
        sources: "list[SourceInput] | tuple[SourceInput, ...]" = (),
    ) -> Invocation:
        if not argv:
            raise RuntimeError("ctx.subprocess: argv must be non-empty")
        if not all(isinstance(x, str) for x in argv):
            raise RuntimeError("ctx.subprocess: argv entries must be strings")

        resolved_cwd = self._project.root if cwd is None else pathlib.Path(cwd)
        env_map = dict(env) if env is not None else {}
        produces_tuple = tuple(produces)
        for a in produces_tuple:
            if not isinstance(a, Artifact):
                raise RuntimeError(
                    "ctx.subprocess: produces entries must be Artifact values "
                    "(returned by ctx.artifact(...))"
                )
        sources_tuple = tuple(sources)
        for s in sources_tuple:
            if not isinstance(s, SourceInput):
                raise RuntimeError(
                    "ctx.subprocess: sources entries must be SourceInput values "
                    "(returned by ctx.source(...))"
                )
        return Invocation(
            argv=tuple(argv),
            cwd=resolved_cwd,
            env=env_map,
            produces=produces_tuple,
            sources=sources_tuple,
        )

    def artifact(
        self,
        glob: str,
        root: str | None = None,
        exclude: list[str] | tuple[str, ...] = (),
        strip_components: int = 0,
    ) -> Artifact:
        if not glob:
            raise RuntimeError("ctx.artifact: glob must be a non-empty string")

        if not isinstance(exclude, (list, tuple)):
            raise RuntimeError(
                "ctx.artifact: exclude must be a list or tuple of strings"
            )
        exclude_tuple = tuple(exclude)
        if not all(isinstance(x, str) for x in exclude_tuple):
            raise RuntimeError("ctx.artifact: exclude entries must be strings")

        strip_components = _validate_strip_components(strip_components)

        if root is None:
            resolved_root = self._project.output_dir
        else:
            root_path = pathlib.Path(root)
            if root_path.is_absolute():
                resolved_root = root_path.resolve()
                allowed_by_extras = any(
                    resolved_root == extra or resolved_root.is_relative_to(extra)
                    for extra in self._project.extra_artifact_roots
                )
                if not allowed_by_extras and (
                    not resolved_root.is_relative_to(self._project.root.resolve())
                ):
                    raise RuntimeError(
                        f"ctx.artifact: absolute root {resolved_root} is not in "
                        f"extra_artifact_roots and not inside the project"
                    )
            else:
                resolved_root = safe_join(self._project.root, root)

        return Artifact(
            glob=glob,
            root=resolved_root,
            exclude=exclude_tuple,
            strip_components=strip_components,
        )
