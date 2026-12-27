"""Tests for the source-input fetch-and-verify helper."""

import hashlib
import pathlib
from typing import Any
from unittest.mock import MagicMock

import pytest

from ruyi.log import RuyiLogger
from ruyi.pluginhost.build_api import SourceInput
from ruyi.ruyipkg import recipe_source
from ruyi.ruyipkg.fetcher import BaseFetcher
from tests.fixtures import MockLoggerAndGlobalMode

FIXTURE_BYTES = b"hello from recipe source test\n"
FIXTURE_SHA256 = hashlib.sha256(FIXTURE_BYTES).hexdigest()
FIXTURE_SIZE = len(FIXTURE_BYTES)


def _make_src(tmp_path: pathlib.Path, name: str = "archive.tar.gz") -> SourceInput:
    return SourceInput(
        name=name,
        urls=("https://example.invalid/archive.tar.gz",),
        checksums={"sha256": FIXTURE_SHA256},
        size=FIXTURE_SIZE,
        path=tmp_path / "df" / name,
    )


def _make_env() -> MockLoggerAndGlobalMode:
    return MockLoggerAndGlobalMode()


def test_materialize_skips_when_present_and_valid(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-place a valid file; BaseFetcher.new must never be called."""
    src = _make_src(tmp_path)
    src.path.parent.mkdir(parents=True, exist_ok=True)
    src.path.write_bytes(FIXTURE_BYTES)

    cfg = _make_env()

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("BaseFetcher.new should not have been called")

    monkeypatch.setattr(BaseFetcher, "new", _boom)
    recipe_source.materialize_source(cfg, src)
    assert src.path.read_bytes() == FIXTURE_BYTES


def test_materialize_fetches_then_verifies(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stub BaseFetcher.new; assert file lands and passes verification."""
    src = _make_src(tmp_path)
    cfg = _make_env()

    def _fake_new(env: Any, urls: list[str], dest: str) -> Any:
        mock_fetcher = MagicMock()

        def _do_fetch(**kwargs: Any) -> None:
            pathlib.Path(dest).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(dest).write_bytes(FIXTURE_BYTES)
            validator = kwargs.get("post_fetch_validator")
            if validator is not None:
                validator()

        mock_fetcher.fetch.side_effect = _do_fetch
        return mock_fetcher

    monkeypatch.setattr(BaseFetcher, "new", staticmethod(_fake_new))
    recipe_source.materialize_source(cfg, src)
    assert src.path.exists()
    assert src.path.read_bytes() == FIXTURE_BYTES


def test_materialize_raises_on_checksum_mismatch(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stub fetch writes bytes that do not match; expect the fetcher to raise."""
    src = _make_src(tmp_path)
    cfg = _make_env()

    def _fake_new(env: Any, urls: list[str], dest: str) -> Any:
        mock_fetcher = MagicMock()

        def _do_fetch(**kwargs: Any) -> None:
            pathlib.Path(dest).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(dest).write_bytes(b"this is wrong content")
            validator = kwargs.get("post_fetch_validator")
            if validator is not None:
                # Validator returns False on mismatch; simulate fetcher raising
                # after all mirrors are exhausted
                result = validator()
                if not result:
                    raise RuntimeError("all mirrors exhausted")

        mock_fetcher.fetch.side_effect = _do_fetch
        return mock_fetcher

    monkeypatch.setattr(BaseFetcher, "new", staticmethod(_fake_new))
    with pytest.raises((RuntimeError, SystemExit)):
        recipe_source.materialize_source(cfg, src)


def test_materialize_refetches_on_size_mismatch(
    tmp_path: pathlib.Path,
    ruyi_logger: RuyiLogger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-place a file of the wrong size; assert fetch IS invoked."""
    src = _make_src(tmp_path)
    src.path.parent.mkdir(parents=True, exist_ok=True)
    src.path.write_bytes(b"short")  # wrong size

    cfg = _make_env()
    fetch_called = []

    def _fake_new(env: Any, urls: list[str], dest: str) -> Any:
        fetch_called.append(True)
        mock_fetcher = MagicMock()

        def _do_fetch(**kwargs: Any) -> None:
            pathlib.Path(dest).write_bytes(FIXTURE_BYTES)
            validator = kwargs.get("post_fetch_validator")
            if validator is not None:
                validator()

        mock_fetcher.fetch.side_effect = _do_fetch
        return mock_fetcher

    monkeypatch.setattr(BaseFetcher, "new", staticmethod(_fake_new))
    recipe_source.materialize_source(cfg, src)
    assert len(fetch_called) == 1, "fetch should have been called once"
    assert src.path.read_bytes() == FIXTURE_BYTES
