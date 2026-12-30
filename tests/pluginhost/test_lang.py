"""Starlark semantic tests for the plugin host.

Assertions are to be authored to test Starlark semantics, even though the
current backend is an unsandboxed Python runtime. Any deviations from
Starlark are to be marked as ``xfail``, and must not be read as Python
behavior to preserve when refactoring.
"""

import pytest

from ruyi.log import RuyiLogger
from ruyi.pluginhost.ctx import PluginHostContext

from ..fixtures import RuyiFileFixtureFactory


@pytest.mark.xfail(
    reason="unsandboxed backend does not support freezing yet",
    strict=True,
)
def test_lang_frozen_values(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        # Should fail because in the test plugin we're trying to append to a
        # frozen list.
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("frozen_values", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend is literally unsandboxed",
    strict=True,
)
def test_lang_trivial_sandbox_escape(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("trivial_sandbox_escape", "real_builtins")


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's bool/int semantics",
    strict=True,
)
def test_lang_bool_not_int(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("bool_not_int", "val") == (False, 2)


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's NaN comparison semantics",
    strict=True,
)
def test_lang_nan_comparison(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("nan_comparison", "val") == (True, True)


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's iterable strings",
    strict=True,
)
def test_lang_string_not_iterable(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("string_not_iterable", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's iterable bytes",
    strict=True,
)
def test_lang_bytes_not_iterable(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("bytes_not_iterable", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend does not detect mutation during iteration",
    strict=True,
)
def test_lang_mutation_during_iteration(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("mutation_during_iteration", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend does not reject recursion",
    strict=True,
)
def test_lang_recursion_forbidden(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("recursion_forbidden", "val")


def test_lang_eager_builtins(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("eager_builtins", "val") == (
            True,
            True,
            True,
        )


@pytest.mark.parametrize(
    "plugin_id",
    [
        "eager_enumerate_non_iterable",
        "eager_reversed_non_iterable",
        "eager_zip_non_iterable",
    ],
)
def test_lang_eager_builtins_reject_non_iterables(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
    plugin_id: str,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin(plugin_id, "val")


def test_lang_type_returns_string(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("type_returns_string", "val") == (
            "NoneType",
            "bool",
            "int",
            "float",
            "string",
            "list",
            "dict",
        )


def test_lang_repr_string_quoting(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("repr_string_quoting", "val") == (
            '"x"',
            '["x"]',
        )


def test_lang_repr_escaping(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("repr_escaping", "val") == (
            '"a\\"b"',
            'b"\\xff"',
            "(1,)",
            '{"k": ["x"]}',
            '"\\u0085"',
        )


def test_lang_repr_cycles(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("repr_cycles", "val") == (
            "[[...]]",
            '{"self": {...}}',
            "[[...]]",
            "([(...)],)",
        )


def test_lang_str_formatting(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("str_formatting", "val") == (
            '["x"]',
            '{"k": "v"}',
            "abc",
        )


def test_lang_global_reassignment(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("global_reassignment", "x")


@pytest.mark.xfail(
    reason="unsandboxed backend does not implement freezing yet",
    strict=True,
)
def test_lang_frozen_module_globals(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("frozen_module_globals", "val")


def test_lang_undefined_name_static(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("undefined_name_static", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's % formatting",
    strict=True,
)
def test_lang_percent_formatting(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("percent_formatting", "val") == (
            '["x"]',
            '"x"',
        )


@pytest.mark.xfail(
    reason="unsandboxed backend accepts Python's % format extensions",
    strict=True,
)
def test_lang_percent_formatting_extensions(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("percent_formatting_extensions", "val")


def test_lang_bytes_constructor(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("bytes_constructor", "val") == (
            b"abc",
            b"AB",
        )


def test_lang_bytes_rejects_int(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("bytes_rejects_int", "val")


def test_lang_hash_semantics(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("hash_semantics", "val") == (
            96354,
            440920331,
            -2147483648,
        )


def test_lang_hash_rejects_non_string(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("hash_rejects_non_string", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python set iteration order",
    strict=True,
)
def test_lang_set_insertion_order(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("set_insertion_order", "val") == [
            3,
            1,
            2,
            4,
        ]


@pytest.mark.xfail(
    reason="unsandboxed backend allows Python set ordering comparisons",
    strict=True,
)
def test_lang_set_ordered_comparison(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("set_ordered_comparison", "val")


def test_lang_top_level_control_flow(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("top_level_control_flow", "val")


def test_lang_load_in_function(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("load_in_function", "val")


def test_lang_set_builtin(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        assert phctx.get_from_plugin("set_basic", "val") == 2


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's lexer for plugin source",
    strict=True,
)
def test_lang_lexical_tab_indentation(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("lexical_tab_indentation", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's lexer for plugin source",
    strict=True,
)
def test_lang_lexical_numeric_underscores(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("lexical_numeric_underscores", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's lexer for plugin source",
    strict=True,
)
def test_lang_lexical_trailing_comma(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("lexical_trailing_comma", "val")


@pytest.mark.xfail(
    reason="unsandboxed backend uses Python's lexer for plugin source",
    strict=True,
)
def test_lang_lexical_string_escapes(
    ruyi_file: RuyiFileFixtureFactory,
    ruyi_logger: RuyiLogger,
) -> None:
    with ruyi_file.plugin_suite("lang_tests") as plugin_root:
        phctx = PluginHostContext.new(ruyi_logger, plugin_root)
        with pytest.raises(RuntimeError):
            phctx.get_from_plugin("lexical_string_escapes", "val")
