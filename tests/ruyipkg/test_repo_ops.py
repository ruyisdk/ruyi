from dataclasses import dataclass
from logging import Logger, getLogger
import os
import pathlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ruyi.log import RuyiLogger
    from tests.fixtures import MockGlobalModeProvider


def test_global_config_satisfies_supports_repo_ops(
    tmp_path: pathlib.Path,
    mock_gm: "MockGlobalModeProvider",
    ruyi_logger: "RuyiLogger",
) -> None:
    from ruyi.config import GlobalConfig
    from ruyi.ruyipkg.repo_ops import SupportsRepoOps

    gc = GlobalConfig(mock_gm, ruyi_logger)
    assert isinstance(gc, SupportsRepoOps)


def test_minimal_dataclass_satisfies_supports_repo_ops() -> None:
    from ruyi.ruyipkg.repo_ops import SupportsRepoOps

    @dataclass
    class MinimalHost:
        logger: Logger
        lang_code: str
        cache_root: os.PathLike[Any]
        have_overridden_repo_dir: bool

        def ensure_distfiles_dir(self) -> str:
            return "/tmp/dist"

    obj = MinimalHost(
        logger=getLogger("test"),
        lang_code="en",
        cache_root=pathlib.Path("/tmp"),
        have_overridden_repo_dir=False,
    )
    assert isinstance(obj, SupportsRepoOps)
