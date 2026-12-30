import os
from typing import Any, Protocol, runtime_checkable

from ..log import ProvidesLogger


@runtime_checkable
class SupportsRepoOps(ProvidesLogger, Protocol):
    @property
    def lang_code(self) -> str: ...

    @property
    def cache_root(self) -> os.PathLike[Any]: ...

    @property
    def have_overridden_repo_dir(self) -> bool: ...

    def ensure_distfiles_dir(self) -> str: ...
