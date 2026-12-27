"""Source-input fetch-and-verify helper for recipe builds.

Provides :func:`materialize_source`, which ensures a declared source archive
is present at ``src.path`` and matches the declared checksums and size.
Heavy imports (fetcher, checksummer) are kept local to function bodies so
that importing this module at CLI startup does not pull in subprocess chains.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..log import ProvidesLoggerAndGlobalMode
    from ..pluginhost.build_api import SourceInput


def _verify(env: ProvidesLoggerAndGlobalMode, src: SourceInput) -> bool:
    """Open ``src.path``, run checksum verification, return True on success.

    On a checksum mismatch, removes the file and returns False so the
    fetcher can fall through to the next mirror.
    """
    from .checksum import Checksummer

    try:
        with open(src.path, "rb") as fp:
            Checksummer(fp, dict(src.checksums)).check()
        return True
    except ValueError as exc:
        env.logger.W(f"file {src.path} is corrupt: {exc}; deleting")
        os.remove(src.path)
        return False


def materialize_source(
    env: ProvidesLoggerAndGlobalMode,
    src: SourceInput,
) -> None:
    """Ensure ``src.path`` holds the declared archive, verified against
    ``src.checksums`` and ``src.size``.

    Raises if all mirrors are exhausted or a checksum mismatch persists.
    """
    from .fetcher import BaseFetcher

    src.path.parent.mkdir(parents=True, exist_ok=True)

    if src.path.exists():
        actual_size = src.path.stat().st_size
        if actual_size == src.size:
            env.logger.D(f"checking existing {src.path}")
            if _verify(env, src):
                env.logger.D(f"file {src.path} passed checks")
                return
            # File removed by _verify; fall through to fetch.
            env.logger.D(f"re-fetching {src.path}")
        else:
            env.logger.D(
                f"file {src.path} has wrong size ({actual_size} != {src.size}); re-fetching"
            )
            os.remove(src.path)

    fetcher = BaseFetcher.new(env, list(src.urls), str(src.path))
    fetcher.fetch(post_fetch_validator=lambda: _verify(env, src))
