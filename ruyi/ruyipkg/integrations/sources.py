"""Source lookup for package integrations."""

from dataclasses import dataclass
from pathlib import Path

from .model import SourceHandle, SourceOrigin


@dataclass(frozen=True)
class _SourceRoot:
    path: Path
    origin: SourceOrigin


@dataclass(frozen=True)
class _SourceCandidate:
    raw_path: str
    relative_path: Path


class _SourceHandle:
    relative_path: str
    origin: SourceOrigin

    def __init__(
        self,
        relative_path: str,
        origin: SourceOrigin,
        path: Path,
    ) -> None:
        self.relative_path = relative_path
        self.origin = origin
        self._path = path

    def read_text(self) -> str:
        return self._path.read_text(encoding="utf-8")

    def read_bytes(self) -> bytes:
        return self._path.read_bytes()


def _validate_relative_path(raw_path: str) -> Path:
    if not raw_path:
        raise ValueError("integration source path must not be empty")

    path = Path(raw_path)
    if path.is_absolute():
        raise ValueError(f"integration source path must be relative: {raw_path!r}")
    if ".." in path.parts:
        raise ValueError(
            f"integration source path must not contain parent traversal: {raw_path!r}"
        )
    return path


def _lookup_in_root(root: Path, relative_path: Path) -> Path | None:
    root_resolved = root.resolve()
    candidate = root / relative_path
    resolved = candidate.resolve(strict=False)

    if not resolved.is_relative_to(root_resolved):
        raise ValueError(
            f"integration source escapes its root: {candidate} -> {resolved}"
        )
    if resolved.is_file():
        return resolved
    return None


def resolve_source(
    repo_root: Path,
    category: str,
    package_name: str,
    install_root: Path,
    path_or_paths: str | list[str],
) -> SourceHandle:
    """Resolve a package source from the sidecar or installed package root."""
    if isinstance(path_or_paths, str):
        candidates = [path_or_paths]
    else:
        candidates = list(path_or_paths)

    validated = [
        _SourceCandidate(
            raw_path=raw_path,
            relative_path=_validate_relative_path(raw_path),
        )
        for raw_path in candidates
    ]
    sidecar_root = repo_root / "packages" / category / package_name / "_integrations"
    roots = (
        _SourceRoot(path=sidecar_root, origin="sidecar"),
        _SourceRoot(path=install_root, origin="package"),
    )

    for candidate in validated:
        for root in roots:
            resolved = _lookup_in_root(root.path, candidate.relative_path)
            if resolved is not None:
                return _SourceHandle(
                    relative_path=candidate.raw_path,
                    origin=root.origin,
                    path=resolved,
                )

    raise FileNotFoundError(
        f"integration source not found: {', '.join(repr(path) for path in candidates)}"
    )
