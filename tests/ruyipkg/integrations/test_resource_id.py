"""Tests for integration resource identifiers."""

import pytest

from ruyi.ruyipkg.integrations.resource_id import encode_component, resource_id


def test_encode_component_preserves_lowercase_ascii_and_digits() -> None:
    assert encode_component("abc0129xyz") == "abc0129xyz"


def test_encode_component_encodes_other_bytes() -> None:
    assert encode_component("A Z-._/~") == "_41_20_5a_2d_2e_5f_2f_7e"
    assert encode_component("é") == "_c3_a9"
    assert encode_component("x") == "x"


def test_encode_component_is_injective() -> None:
    values = ["a_b", "a-5fb", "A", "a", "_", "-", "é", "e\u0301", "汉"]
    encoded = [encode_component(value) for value in values]
    assert len(set(encoded)) == len(values)


def test_resource_id_uses_hyphen_separators() -> None:
    assert (
        resource_id("toolchain", "gcc", "desktop", "launcher")
        == "ruyi-toolchain-gcc-desktop-launcher"
    )


def test_resource_id_encodes_components() -> None:
    assert (
        resource_id("Toolchain", "gcc-riscv64", "desktop_1", "My App")
        == "ruyi-_54oolchain-gcc_2driscv64-desktop_5f1-_4dy_20_41pp"
    )
    components = resource_id("a-b", "c-d", "e-f", "g-h").split("-")
    assert components == ["ruyi", "a_2db", "c_2dd", "e_2df", "g_2dh"]


def test_resource_id_is_unique_for_distinct_tuples() -> None:
    first = resource_id("toolchain", "gcc", "desktop", "launcher")
    second = resource_id("toolchain", "gcc", "desktop", "Launcher")
    reordered = resource_id("gcc", "toolchain", "desktop", "launcher")
    assert len({first, second, reordered}) == 3


def test_resource_id_rejects_empty_name() -> None:
    with pytest.raises(ValueError):
        resource_id("toolchain", "gcc", "desktop", "")
