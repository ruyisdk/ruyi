from collections.abc import Iterable
import hashlib
import sys
from typing import TYPE_CHECKING, BinaryIO, Final, Protocol, Self

if TYPE_CHECKING:
    if sys.version_info >= (3, 12):
        from collections.abc import Buffer
    else:
        from typing_extensions import Buffer

from ..i18n import _

SUPPORTED_CHECKSUM_KINDS: Final = {"sha256", "sha512"}


class _Hasher(Protocol):
    """Based on hashlib.py docstring."""

    def update(self, data: "Buffer", /) -> None: ...
    def digest(self) -> bytes: ...
    def hexdigest(self) -> str: ...
    def copy(self) -> Self: ...


def get_hash_instance(kind: str) -> _Hasher:
    if kind not in SUPPORTED_CHECKSUM_KINDS:
        raise ValueError(_("checksum algorithm {kind} not supported").format(kind=kind))
    return hashlib.new(kind)


class Checksummer:
    def __init__(self, file: BinaryIO, checksums: dict[str, str]) -> None:
        self.file = file
        self.checksums = checksums

    def check(self) -> None:
        computed_csums = self.compute()
        for kind, expected_csum in self.checksums.items():
            if computed_csums[kind] != expected_csum:
                raise ValueError(
                    _("wrong {kind} checksum: want {want}, got {got}").format(
                        kind=kind,
                        want=expected_csum,
                        got=computed_csums[kind],
                    )
                )

    def compute(
        self,
        kinds: Iterable[str] | None = None,
        chunksize: int = 4096,
    ) -> dict[str, str]:
        if kinds is None:
            kinds = self.checksums.keys()

        checksummers = {kind: get_hash_instance(kind) for kind in kinds}
        while chunk := self.file.read(chunksize):
            for h in checksummers.values():
                h.update(chunk)

        return {kind: h.hexdigest() for kind, h in checksummers.items()}
