import pathlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ruyi.log import RuyiLogger
    from tests.fixtures import MockGlobalModeProvider


def _make_recipe_project(
    repos: "tuple[Any, ...]" = (),
) -> "Any":
    from ruyi.ruyipkg.recipe_project import RecipeProject

    return RecipeProject(
        root=pathlib.Path("/tmp/fake-project"),
        name="test-project",
        output_dir=pathlib.Path("/tmp/fake-project/out"),
        repos=repos,
    )


def _make_repo_entry(
    repo_id: str,
    local_path: str,
) -> "Any":
    from ruyi.ruyipkg.repo import RepoEntry

    return RepoEntry(
        id=repo_id,
        name=f"Test {repo_id}",
        remote=None,
        branch="main",
        local_path=local_path,
        priority=0,
        active=True,
        is_system=False,
    )


def test_build_repo_ops_satisfies_protocol(
    tmp_path: pathlib.Path,
    mock_gm: "MockGlobalModeProvider",
    ruyi_logger: "RuyiLogger",
) -> None:
    from ruyi.config import GlobalConfig
    from ruyi.ruyipkg.recipe_repo import BuildRepoOps
    from ruyi.ruyipkg.repo_ops import SupportsRepoOps

    gc = GlobalConfig(mock_gm, ruyi_logger)
    ops = BuildRepoOps(
        logger=gc.logger,
        cache_root=gc.cache_root,
        lang_code=gc.lang_code,
        _distfiles_dir=str(tmp_path / "distfiles"),
    )
    assert isinstance(ops, SupportsRepoOps)
    assert ops.ensure_distfiles_dir() == str(tmp_path / "distfiles")


def test_no_repos_returns_none(
    mock_gm: "MockGlobalModeProvider",
    ruyi_logger: "RuyiLogger",
) -> None:
    from ruyi.config import GlobalConfig
    from ruyi.ruyipkg.recipe_repo import build_recipe_composite_repo

    gc = GlobalConfig(mock_gm, ruyi_logger)
    project = _make_recipe_project(repos=())
    result = build_recipe_composite_repo(gc, project)
    assert result is None


def test_builds_composite_from_marker_entries(
    tmp_path: pathlib.Path,
    mock_gm: "MockGlobalModeProvider",
    ruyi_logger: "RuyiLogger",
) -> None:
    import pygit2

    from ruyi.config import GlobalConfig
    from ruyi.ruyipkg.composite_repo import CompositeRepo
    from ruyi.ruyipkg.recipe_repo import build_recipe_composite_repo

    repo_root = tmp_path / "my-repo"
    repo_root.mkdir()
    pygit2.init_repository(str(repo_root))

    entry = _make_repo_entry("my-source", str(repo_root))
    project = _make_recipe_project(repos=(entry,))

    gc = GlobalConfig(mock_gm, ruyi_logger)
    result = build_recipe_composite_repo(gc, project)

    assert result is not None
    assert isinstance(result, CompositeRepo)
    repos = list(result.iter_repos())
    assert len(repos) == 1
    assert repos[0].repo_id == "my-source"
