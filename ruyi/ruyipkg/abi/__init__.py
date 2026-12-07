"""ELF ABI compatibility scanning."""

from .model import (
    DEFAULT_MAX_MEMBER_BYTES,
    DEFAULT_MAX_RAW_ATTR_BYTES,
    DEFAULT_MAX_SIDECAR_BYTES,
    ABIReport,
    ABIScanError,
    ABISummary,
    AttributeVendorBlob,
    ElfABIRecord,
    ElfType,
    GnuProperty,
    VersionNeed,
)
from .scanner import scan_source
from .serialize import dump_abi_report_toml, load_abi_report_toml
from .sources import ABISource

__all__ = [
    "DEFAULT_MAX_MEMBER_BYTES",
    "DEFAULT_MAX_RAW_ATTR_BYTES",
    "DEFAULT_MAX_SIDECAR_BYTES",
    "ABIReport",
    "ABIScanError",
    "ABISource",
    "ABISummary",
    "AttributeVendorBlob",
    "ElfABIRecord",
    "ElfType",
    "GnuProperty",
    "VersionNeed",
    "dump_abi_report_toml",
    "load_abi_report_toml",
    "scan_source",
]
