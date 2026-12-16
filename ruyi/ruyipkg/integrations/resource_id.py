"""Deterministic resource identifiers for package integrations."""

_LOWER_ALNUM = frozenset(b"abcdefghijklmnopqrstuvwxyz0123456789")


def encode_component(value: str) -> str:
    """Encode a string into an injective component without ``-`` characters."""
    encoded = []
    for byte in value.encode("utf-8"):
        if byte in _LOWER_ALNUM:
            encoded.append(chr(byte))
        else:
            encoded.append(f"_{byte:02x}")
    return "".join(encoded)


def resource_id(
    category: str,
    package_name: str,
    hook_id: str,
    name: str,
) -> str:
    """Return a deterministic resource ID for an integration-managed resource."""
    if not name:
        raise ValueError("integration name must not be empty")
    return "ruyi-" + "-".join(
        encode_component(component)
        for component in (category, package_name, hook_id, name)
    )
