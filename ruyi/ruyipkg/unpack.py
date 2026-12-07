from collections.abc import Generator
from contextlib import contextmanager
import mmap
import os
import shutil
import subprocess
from typing import Any, BinaryIO, NoReturn, Protocol


from ..i18n import _
from ..log import RuyiLogger
from ..utils import ar, prereqs
from .unpack_method import (
    UnpackMethod,
    UnrecognizedPackFormatError,
    determine_unpack_method,
)


class StreamReader(Protocol):
    def read(self, n: int = -1, /) -> bytes: ...
    def seekable(self) -> bool: ...
    def seek(self, n: int, whence: int = 0, /) -> Any: ...


def do_unpack(
    logger: RuyiLogger,
    filename: str,
    dest: str | os.PathLike[Any] | None,
    strip_components: int,
    unpack_method: UnpackMethod,
    stream: BinaryIO | StreamReader | None = None,
    prefixes_to_unpack: list[str] | None = None,
) -> None:
    match unpack_method:
        case UnpackMethod.AUTO:
            raise ValueError("the auto unpack method must be resolved prior to use")
        case UnpackMethod.RAW:
            return _do_copy_raw(filename, dest)
        case (
            UnpackMethod.TAR_AUTO
            | UnpackMethod.TAR
            | UnpackMethod.TAR_BZ2
            | UnpackMethod.TAR_GZ
            | UnpackMethod.TAR_LZ4
            | UnpackMethod.TAR_XZ
            | UnpackMethod.TAR_ZST
        ):
            return _do_unpack_tar(
                logger,
                filename,
                dest,
                strip_components,
                unpack_method,
                stream,
                prefixes_to_unpack,
            )
        case UnpackMethod.ZIP:
            # TODO: handle strip_components somehow; the unzip(1) command currently
            # does not have such support.
            return _do_unpack_zip(logger, filename, dest)
        case UnpackMethod.DEB:
            return _do_unpack_deb(logger, filename, dest)
        case (
            UnpackMethod.GZ
            | UnpackMethod.BZ2
            | UnpackMethod.LZ4
            | UnpackMethod.XZ
            | UnpackMethod.ZST
        ):
            # bare compressed file
            return _do_unpack_bare_file(logger, dest, unpack_method, filename)
        case _:
            raise UnrecognizedPackFormatError(filename=filename)


def do_unpack_or_symlink(
    logger: RuyiLogger,
    filename: str,
    dest: str | os.PathLike[Any] | None,
    strip_components: int,
    unpack_method: UnpackMethod,
    stream: BinaryIO | StreamReader | None = None,
    prefixes_to_unpack: list[str] | None = None,
) -> None:
    try:
        return do_unpack(
            logger,
            filename,
            dest,
            strip_components,
            unpack_method,
            stream,
            prefixes_to_unpack,
        )
    except UnrecognizedPackFormatError:
        # just symlink into destination
        return do_symlink(filename, dest)


def _do_copy_raw(
    src_path: str,
    destdir: str | os.PathLike[Any] | None,
) -> None:
    src_filename = os.path.basename(src_path)
    if destdir is None:
        # symlink into CWD
        dest = src_filename
    else:
        dest = os.path.join(destdir, src_filename)

    shutil.copy(src_path, dest)


def do_symlink(
    src_path: str,
    destdir: str | os.PathLike[Any] | None,
) -> None:
    src_filename = os.path.basename(src_path)
    if destdir is None:
        # symlink into CWD
        dest = src_filename
    else:
        dest = os.path.join(destdir, src_filename)

    # avoid the hassle and pitfalls around relative paths and symlinks, and
    # just point to the target using absolute path
    symlink_target = os.path.abspath(src_path)
    os.symlink(symlink_target, dest)


def _do_unpack_tar(
    logger: RuyiLogger,
    filename: str,
    dest: str | os.PathLike[Any] | None,
    strip_components: int,
    unpack_method: UnpackMethod,
    stream: StreamReader | None = None,
    prefixes_to_unpack: list[str] | None = None,
) -> None:
    if not unpack_method.is_tar:
        raise ValueError(
            f"unpack_method must be a tar variant for _do_unpack_tar, got {unpack_method}"
        )

    argv = ["tar", "-x"]

    # only leave file handling to tar for TAR and TAR_AUTO unpack methods, and
    # handle decompression ourselves for other tar variants.
    should_handle_stream = stream is not None or unpack_method not in (
        UnpackMethod.TAR,
        UnpackMethod.TAR_AUTO,
    )
    wrapped_stream = None
    filename_for_tar = filename
    stdin_for_tar: int | None = None
    if should_handle_stream:
        logger.D(f"going to handle {unpack_method} stream for tar: {filename}")
        wrapped_stream = open_decompressed(
            unpack_method,
            filename=filename,
            stream=stream,
        )
        filename_for_tar = "-"
        stdin_for_tar = subprocess.PIPE

    argv.extend(("-f", filename_for_tar, f"--strip-components={strip_components}"))
    if prefixes_to_unpack:
        if any(p.startswith("-") for p in prefixes_to_unpack):
            raise ValueError(
                "prefixes_to_unpack must not contain any item starting with '-'"
            )
        argv.extend(prefixes_to_unpack)
    logger.D(f"about to call tar: argv={argv}")
    p = subprocess.Popen(argv, cwd=dest, stdin=stdin_for_tar)

    retcode: int
    if wrapped_stream is None:
        retcode = p.wait()
    else:
        assert p.stdin is not None

        bufsize = 4 * mmap.PAGESIZE
        with wrapped_stream as s:
            while True:
                buf = s.read(bufsize)
                if not buf:
                    break
                p.stdin.write(buf)
        p.stdin.close()
        retcode = p.wait()

    if retcode != 0:
        raise RuntimeError(
            _("untar failed: command {cmd} returned {retcode}").format(
                cmd=" ".join(argv),
                retcode=retcode,
            )
        )


@contextmanager
def open_decompressed(
    unpack_method: UnpackMethod,
    *,
    filename: str | None = None,
    stream: StreamReader | None = None,
) -> Generator[StreamReader, None, None]:
    """Open a decompressed stream for the given unpack method.

    At least one of ``filename`` or ``stream`` must be provided.
    If both are provided, ``stream`` takes precedence.

    Args:
        unpack_method: The method used to decompress the stream.
        filename: The name of the file to open, if any.
        stream: The stream to wrap, if any. Takes precedence over ``filename`` if both are provided.

    Yields:
        A decompressed stream reader.
    """

    if stream is None:
        if filename is None:
            raise ValueError("either filename or stream must be provided")
        with open(filename, "rb") as f:
            with _wrap_decompressed(f, unpack_method) as s:
                yield s
        return

    with _wrap_decompressed(stream, unpack_method) as s:
        yield s


@contextmanager
def _wrap_decompressed(
    stream: StreamReader,
    unpack_method: UnpackMethod,
) -> Generator[StreamReader, None, None]:
    match unpack_method.underlying_stream_format:
        case UnpackMethod.RAW:
            yield stream
        case UnpackMethod.GZ:
            import gzip

            gzipFile = gzip.GzipFile(fileobj=stream, mode="rb")
            try:
                yield gzipFile
            finally:
                gzipFile.close()
        case UnpackMethod.BZ2:
            import bz2

            bz2File = bz2.BZ2File(stream, "rb")
            try:
                yield bz2File
            finally:
                bz2File.close()
        case UnpackMethod.XZ:
            import lzma

            with lzma.LZMAFile(stream, "rb") as lzmaFile:  # type: ignore[arg-type]  # in fact only read() is used
                yield lzmaFile
        case UnpackMethod.ZST:
            import zstandard

            with zstandard.ZstdDecompressor().stream_reader(stream) as zstFile:  # type: ignore[arg-type]  # in fact only read() is used
                yield zstFile
        case UnpackMethod.LZ4:
            import lz4.frame

            lz4File = lz4.frame.LZ4FrameFile(stream)
            try:
                yield lz4File
            finally:
                lz4File.close()
        case _:
            raise UnrecognizedPackFormatError(fmt=unpack_method)


def _do_unpack_zip(
    logger: RuyiLogger,
    filename: str,
    dest: str | os.PathLike[Any] | None,
) -> None:
    argv = ["unzip", filename]
    if dest is not None:
        argv.extend(("-d", str(dest)))
    logger.D(f"about to call unzip: argv={argv}")
    retcode = subprocess.call(argv, cwd=dest)
    if retcode != 0:
        raise RuntimeError(
            _("unzip failed: command {cmd} returned {retcode}").format(
                cmd=" ".join(argv),
                retcode=retcode,
            )
        )


def _do_unpack_bare_file(
    logger: RuyiLogger,
    destdir: str | os.PathLike[Any] | None,
    unpack_method: UnpackMethod,
    filename: str,
) -> None:
    dest_filename = os.path.splitext(os.path.basename(filename))[0]

    if destdir is not None:
        os.chdir(destdir)

    bufsize = 0  # means "use default" for shutil.copyfileobj
    if unpack_method == UnpackMethod.ZST:
        import zstandard

        # replicate ZstdDecompressor.copy_stream()'s choice of buffer size
        bufsize = zstandard.DECOMPRESSION_RECOMMENDED_OUTPUT_SIZE

    logger.D(f"decompressing {unpack_method}: {filename}")
    with (
        open_decompressed(unpack_method, filename=filename) as src,
        open(dest_filename, "wb") as out,
    ):
        shutil.copyfileobj(src, out, length=bufsize)


def _do_unpack_deb(
    logger: RuyiLogger,
    filename: str,
    destdir: str | os.PathLike[Any] | None,
) -> None:
    with ar.ArpyArchiveWrapper(filename) as a:
        for f in a.infolist():
            name = f.name.decode("utf-8")
            if name.startswith("data.tar"):
                inner_unpack_method = determine_unpack_method(name)
                return _do_unpack_tar(
                    logger,
                    name,
                    destdir,
                    0,
                    inner_unpack_method,
                    a.open(f),
                )

    raise RuntimeError(
        _("file '{filename}' does not appear to be a deb").format(
            filename=filename,
        )
    )


def _get_unpack_cmds_for_method(m: UnpackMethod) -> list[str]:
    match m:
        case (
            UnpackMethod.UNKNOWN
            | UnpackMethod.RAW
            | UnpackMethod.DEB
            | UnpackMethod.GZ
            | UnpackMethod.BZ2
            | UnpackMethod.LZ4
            | UnpackMethod.XZ
            | UnpackMethod.ZST
        ):
            return []
        case (
            UnpackMethod.TAR
            | UnpackMethod.TAR_AUTO
            | UnpackMethod.TAR_GZ
            | UnpackMethod.TAR_BZ2
            | UnpackMethod.TAR_LZ4
            | UnpackMethod.TAR_XZ
            | UnpackMethod.TAR_ZST
        ):
            return ["tar"]
        case UnpackMethod.ZIP:
            return ["unzip"]
        case UnpackMethod.AUTO:
            raise ValueError(f"the unpack method {m} must be resolved prior to use")


def ensure_unpack_cmd_for_method(
    logger: RuyiLogger,
    m: UnpackMethod,
) -> None | NoReturn:
    required_cmds = _get_unpack_cmds_for_method(m)
    if not required_cmds:
        return None

    return prereqs.ensure_cmds(logger, required_cmds, interactive_retry=True)
