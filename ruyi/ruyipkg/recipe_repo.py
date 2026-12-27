"""Isolated CompositeRepo construction for recipe builds.

A recipe build must resolve source atoms against only the package sources
declared in its marker file, not the user's ambient repo configuration.
This module provides the host object and factory function to satisfy that
requirement.
"""

from dataclasses import dataclass
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ruyi.config import GlobalConfig
    from ruyi.log import RuyiLogger
    from ruyi.ruyipkg.composite_repo import CompositeRepo
    from ruyi.ruyipkg.recipe_project import RecipeProject


@dataclass(frozen=True)
class BuildRepoOps:
    """A lightweight host that structurally satisfies :class:`SupportsRepoOps`.

    Built from the ambient :class:`GlobalConfig`; carries no news or
    telemetry state so that recipe builds remain isolated.
    """

    logger: "RuyiLogger"
    cache_root: os.PathLike[Any]
    lang_code: str
    _distfiles_dir: str
    have_overridden_repo_dir: bool = True

    def ensure_distfiles_dir(self) -> str:
        return self._distfiles_dir


def build_recipe_composite_repo(
    cfg: "GlobalConfig",
    project: "RecipeProject",
) -> "CompositeRepo | None":
    """Build a :class:`CompositeRepo` from a recipe project's declared repos.

    Returns ``None`` when ``project.repos`` is empty. Otherwise, constructs
    a :class:`BuildRepoOps` from ``cfg`` and returns a :class:`CompositeRepo`
    over the marker-declared entries only, so that source-atom resolution is
    isolated from the user's ambient repo configuration.
    """
    if not project.repos:
        return None

    from ruyi.ruyipkg.composite_repo import CompositeRepo

    ops = BuildRepoOps(
        logger=cfg.logger,
        cache_root=cfg.cache_root,
        lang_code=cfg.lang_code,
        _distfiles_dir=cfg.ensure_distfiles_dir(),
    )
    return CompositeRepo(list(project.repos), ops)
