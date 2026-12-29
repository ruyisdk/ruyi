"""Tests for the source-input fetch-and-verify helper."""

import hashlib
import pathlib
from typing import Any
from unittest.mock import MagicMock

import pytest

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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stub BaseFetcher.new; assert file lands, bytes match, and validator ran."""
    src = _make_src(tmp_path)
    cfg = _make_env()

    validator_results: list[bool] = []

    def _fake_new(env: Any, urls: list[str], dest: str) -> Any:
        mock_fetcher = MagicMock()

        def _do_fetch(**kwargs: Any) -> None:
            pathlib.Path(dest).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(dest).write_bytes(FIXTURE_BYTES)
            validator = kwargs.get("post_fetch_validator")
            if validator is not None:
                validator_results.append(validator())

        mock_fetcher.fetch.side_effect = _do_fetch
        return mock_fetcher

    monkeypatch.setattr(BaseFetcher, "new", staticmethod(_fake_new))
    recipe_source.materialize_source(cfg, src)
    assert src.path.exists()
    assert src.path.read_bytes() == FIXTURE_BYTES
    assert validator_results == [True], (
        "validator must have been called and returned True"
    )


def test_materialize_raises_on_checksum_mismatch(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stub fetch writes mismatched bytes; materialize_source propagates the fetcher's raise."""
    src = _make_src(tmp_path)
    cfg = _make_env()

    validator_results: list[bool] = []

    def _fake_new(env: Any, urls: list[str], dest: str) -> Any:
        mock_fetcher = MagicMock()

        def _do_fetch(**kwargs: Any) -> None:
            pathlib.Path(dest).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(dest).write_bytes(b"this is wrong content")
            validator = kwargs.get("post_fetch_validator")
            if validator is not None:
                validator_results.append(validator())
            # Unconditionally raise: all mirrors exhausted (mirrors real BaseFetcher behaviour)
            raise RuntimeError("all mirrors exhausted")

        mock_fetcher.fetch.side_effect = _do_fetch
        return mock_fetcher

    monkeypatch.setattr(BaseFetcher, "new", staticmethod(_fake_new))
    with pytest.raises((RuntimeError, SystemExit)):
        recipe_source.materialize_source(cfg, src)
    assert validator_results == [False], (
        "validator must have run and returned False on mismatch"
    )


def test_materialize_refetches_on_size_mismatch(
    tmp_path: pathlib.Path,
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


def _restricted(src: SourceInput) -> SourceInput:
    return SourceInput(
        name=src.name,
        urls=src.urls,
        checksums=src.checksums,
        size=src.size,
        path=src.path,
        fetch_restricted=True,
    )


def test_materialize_resumes_on_incomplete(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A smaller-than-declared cached file is resumed, not discarded."""
    src = _make_src(tmp_path)
    src.path.parent.mkdir(parents=True, exist_ok=True)
    src.path.write_bytes(FIXTURE_BYTES[:4])  # incomplete prefix

    cfg = _make_env()
    resume_flags: list[bool] = []

    def _fake_new(env: Any, urls: list[str], dest: str) -> Any:
        mock_fetcher = MagicMock()

        def _do_fetch(**kwargs: Any) -> None:
            resume_flags.append(bool(kwargs.get("resume")))
            pathlib.Path(dest).write_bytes(FIXTURE_BYTES)
            validator = kwargs.get("post_fetch_validator")
            if validator is not None:
                validator()

        mock_fetcher.fetch.side_effect = _do_fetch
        return mock_fetcher

    monkeypatch.setattr(BaseFetcher, "new", staticmethod(_fake_new))
    recipe_source.materialize_source(cfg, src)
    assert resume_flags == [True], "fetch must have been asked to resume"
    assert src.path.read_bytes() == FIXTURE_BYTES


def test_materialize_removes_oversized_then_fetches(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A larger-than-declared cached file is removed and fetched afresh."""
    src = _make_src(tmp_path)
    src.path.parent.mkdir(parents=True, exist_ok=True)
    src.path.write_bytes(FIXTURE_BYTES + b"excess bytes")  # oversized

    cfg = _make_env()
    resume_flags: list[bool] = []

    def _fake_new(env: Any, urls: list[str], dest: str) -> Any:
        mock_fetcher = MagicMock()

        def _do_fetch(**kwargs: Any) -> None:
            resume_flags.append(bool(kwargs.get("resume")))
            pathlib.Path(dest).write_bytes(FIXTURE_BYTES)
            validator = kwargs.get("post_fetch_validator")
            if validator is not None:
                validator()

        mock_fetcher.fetch.side_effect = _do_fetch
        return mock_fetcher

    monkeypatch.setattr(BaseFetcher, "new", staticmethod(_fake_new))
    recipe_source.materialize_source(cfg, src)
    assert resume_flags == [False], "oversized file must be refetched, not resumed"
    assert src.path.read_bytes() == FIXTURE_BYTES


def test_materialize_fetch_restricted_absent_raises(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fetch-restricted archive that is absent is never downloaded."""
    src = _restricted(_make_src(tmp_path))
    cfg = _make_env()

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("fetch-restricted archive must not be fetched")

    monkeypatch.setattr(BaseFetcher, "new", _boom)
    with pytest.raises(SystemExit):
        recipe_source.materialize_source(cfg, src)


def test_materialize_fetch_restricted_present_is_used(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fetch-restricted archive already valid in the cache is accepted."""
    src = _restricted(_make_src(tmp_path))
    src.path.parent.mkdir(parents=True, exist_ok=True)
    src.path.write_bytes(FIXTURE_BYTES)

    cfg = _make_env()

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a valid cached archive needs no fetch")

    monkeypatch.setattr(BaseFetcher, "new", _boom)
    recipe_source.materialize_source(cfg, src)
    assert src.path.read_bytes() == FIXTURE_BYTES
