"""Tests for integration source lookup."""

from pathlib import Path, PurePosixPath

import pytest

from ruyi.ruyipkg.integrations.model import SourceHandle
from ruyi.ruyipkg.integrations.sources import resolve_source


def _sidecar_root(
    repo_root: Path, category: str = "toolchain", name: str = "gcc"
) -> Path:
    return repo_root / "packages" / category / name / "_integrations"


def _write(path: Path, content: bytes = b"content") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_sidecar_takes_precedence_over_package_root(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    _write(_sidecar_root(repo_root) / "share/foo.txt", b"from sidecar")
    _write(install_root / "share/foo.txt", b"from package")

    source = resolve_source(
        repo_root,
        "toolchain",
        "gcc",
        install_root,
        "share/foo.txt",
    )

    assert isinstance(source, SourceHandle)
    assert source.relative_path == "share/foo.txt"
    assert source.origin == "sidecar"
    assert source.read_text() == "from sidecar"
    assert source.read_bytes() == b"from sidecar"


def test_package_root_is_used_when_sidecar_is_absent(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    _write(install_root / "share/foo.txt", b"from package")

    source = resolve_source(
        repo_root,
        "toolchain",
        "gcc",
        install_root,
        "share/foo.txt",
    )

    assert source.relative_path == "share/foo.txt"
    assert source.origin == "package"
    assert source.read_text() == "from package"
    assert source.read_bytes() == b"from package"


def test_missing_source_raises_file_not_found(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    install_root.mkdir()

    with pytest.raises(FileNotFoundError):
        resolve_source(
            repo_root,
            "toolchain",
            "gcc",
            install_root,
            "share/missing.txt",
        )


def test_path_list_searches_in_order(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    _write(install_root / "a", b"package a")
    _write(_sidecar_root(repo_root) / "b", b"sidecar b")

    package_source = resolve_source(
        repo_root,
        "toolchain",
        "gcc",
        install_root,
        ["a", "b"],
    )
    assert package_source.origin == "package"
    assert package_source.relative_path == "a"
    assert package_source.read_text() == "package a"

    sidecar_source = resolve_source(
        repo_root,
        "toolchain",
        "gcc",
        install_root,
        ["c", "b"],
    )
    assert sidecar_source.origin == "sidecar"
    assert sidecar_source.relative_path == "b"
    assert sidecar_source.read_text() == "sidecar b"


def test_path_list_missing_every_candidate_raises_file_not_found(
    tmp_path: Path,
) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    _write(_sidecar_root(repo_root) / "b", b"sidecar b")

    with pytest.raises(FileNotFoundError):
        resolve_source(
            repo_root,
            "toolchain",
            "gcc",
            install_root,
            ["missing", "absent"],
        )


def test_path_list_prefers_package_a_over_sidecar_b(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    _write(_sidecar_root(repo_root) / "b", b"sidecar b")
    _write(install_root / "a", b"package a")

    source = resolve_source(
        repo_root,
        "toolchain",
        "gcc",
        install_root,
        ["a", "b"],
    )

    assert source.relative_path == "a"
    assert source.origin == "package"


@pytest.mark.parametrize("bad_path", ["/etc/passwd", "//etc/passwd"])
def test_absolute_path_is_rejected(tmp_path: Path, bad_path: str) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    install_root.mkdir()

    with pytest.raises(ValueError):
        resolve_source(
            repo_root,
            "toolchain",
            "gcc",
            install_root,
            bad_path,
        )


@pytest.mark.parametrize(
    "bad_path",
    ["../escape.txt", "share/../../escape.txt", "..", "a/.."],
)
def test_parent_traversal_is_rejected(tmp_path: Path, bad_path: str) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    _write(_sidecar_root(repo_root) / "share/escape.txt", b"secret")

    with pytest.raises(ValueError):
        resolve_source(
            repo_root,
            "toolchain",
            "gcc",
            install_root,
            bad_path,
        )


def test_symlink_escaping_sidecar_root_is_rejected(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    outside = _write(tmp_path / "outside.txt", b"secret")
    sidecar_root = _sidecar_root(repo_root)
    sidecar_root.mkdir(parents=True)
    (sidecar_root / "link.txt").symlink_to(outside)

    with pytest.raises(ValueError):
        resolve_source(
            repo_root,
            "toolchain",
            "gcc",
            install_root,
            "link.txt",
        )


def test_symlink_escaping_package_root_is_rejected(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    install_root.mkdir()
    outside = _write(tmp_path / "outside.txt", b"secret")
    (install_root / "link.txt").symlink_to(outside)

    with pytest.raises(ValueError):
        resolve_source(
            repo_root,
            "toolchain",
            "gcc",
            install_root,
            "link.txt",
        )


def test_symlink_inside_selected_root_is_accepted(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    sidecar_root = _sidecar_root(repo_root)
    target = _write(sidecar_root / "real.txt", b"inside")
    (sidecar_root / "link.txt").symlink_to(target.name)

    source = resolve_source(
        repo_root,
        "toolchain",
        "gcc",
        install_root,
        "link.txt",
    )

    assert source.origin == "sidecar"
    assert source.relative_path == "link.txt"
    assert source.read_text() == "inside"


def test_relative_path_is_not_normalized(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    install_root = tmp_path / "install"
    _write(install_root / "share/foo.txt", b"x")

    relative = str(PurePosixPath("share") / "foo.txt")
    source = resolve_source(
        repo_root,
        "toolchain",
        "gcc",
        install_root,
        relative,
    )

    assert source.relative_path == relative
