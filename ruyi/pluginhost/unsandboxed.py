"""Unsandboxed Python plugin host.

Plugin code is still Starlark, not Python
-----------------------------------------

For all practical purposes, treat plugin sources as Starlark, not
Python. This backend merely happens to parse, lint, and execute them
with CPython today; the Python runtime is an implementation detail and
may be replaced or sandboxed later. Syntax and semantics specific to
Python are unreliable for plugin usage, and may be actively linted or
checked against without precaution. Do not treat Python behavior as the
intended contract when changing this backend.

Rationale
---------

Ruyi plugins were originally authored in Starlark and executed through
``xingque`` (a binding to ``starlark-rust``), which provided genuine
language-level isolation. That backend was dropped in October 2024;
see commits ``bc458ce`` (the introduction of this file), ``a9d66bd``
(making it the default), and ``2b7c24d`` / ``9e5abe1`` (removal of the
Starlark backend).

The stated reason in ``bc458ce`` is that the plugin surface was
restricted to standard Python 3 rather than any dialect of it. The
underlying project-level goal is broader: the whole of RuyiSDK is kept
to Python and shell so that onboarding is trivial, so that loss of
project staff is survivable, and so that third-party commercial
partners can take over maintenance of their own forks without being
blocked by any non-trivial piece of code in a less widely known
language. Reintroducing Starlark -- or any other embedded language or
Rust-backed sandbox -- would reintroduce exactly the kind of
specialist-knowledge cliff this policy exists to avoid, and is
therefore not on the table regardless of its technical merits.

Threat model and non-goals
--------------------------

This module is intentionally *not* a sandbox. Plugin sources are
parsed, AST-linted, compiled, and ``exec``-ed in the host interpreter
with a curated ``__builtins__`` mapping. A malicious plugin can escape
trivially.

The original justification, as recorded in ``bc458ce`` in 2024, was:

    No "outsiders" are involved in plugin creation yet, and attacks
    from "insiders" are not going to be thwarted by code-level
    sandboxing alone.

That premise has since lapsed and the quote should be read as
historical rather than current. Third-party addon repositories are a
supported feature, which means plugin code loaded by Ruyi can now
originate from authors outside the project. An unsandboxed Python
runtime provides no meaningful defence against a hostile or
compromised third-party addon; in particular, the capability set in
``PluginHostContext`` (``call-subprocess-v1``, ``build-recipe-v1``,
``i18n-v1``, ...) is an API-shape boundary, not a security boundary,
and is trivially escapable from in-process Python.

The present mitigations against this are operational rather than
technical: a prominent warning and explicit user confirmation on
``ruyi repo add``, and the expectation that users extend trust to
third-party repos on the same footing as any other third-party code
they choose to run. Revisiting this with an actual sandbox (process
isolation, a reintroduced Starlark backend, or another mechanism) is
out of scope of this module and currently gated on project-level
decisions rather than technical ones; see
https://github.com/ruyisdk/ruyi/issues/444 for tracking.

Recursion detection, resource limits, timeouts, and filesystem or
network isolation are likewise out of scope here; they are not
soundly achievable with pure AST inspection plus ``exec`` in CPython.

What the module does enforce, and why, is documented on the
individual enforcement points themselves: ``BUILTINS_TO_EXPOSE``,
``GatedLanguageFeaturesPass``, and ``_load_stmt_helper`` below, plus
the ``PluginHostContext`` capability set in ``api.py`` /
``build_api.py``. The unifying goal of those checks is not security
but *Starlark portability*: keeping plugin sources close to the shape
of the original Starlark subset so that a future move back to a real
Starlark runtime -- should the project-level policy above ever shift
-- would not require rewriting every in-tree plugin.
"""

import ast
import builtins
from collections.abc import Callable, Iterable, MutableMapping
import inspect
import io
import os
import pathlib
from types import CodeType
from typing import TYPE_CHECKING, Final, NoReturn

if TYPE_CHECKING:
    from typing_extensions import Buffer

from .api import RuyiHostAPI
from .ctx import BasePluginLoader, PluginHostContext, PluginLoadMode


class UnsandboxedModuleDict(dict[str, object]):
    def get_option(self, key: str) -> object:
        return self.get(key, None)


class UnsandboxedTrivialEvaluator:
    def eval_function(
        self,
        function: object,
        *args: object,
        **kwargs: object,
    ) -> object:
        if callable(function):
            return function(*args, **kwargs)
        raise RuntimeError(f"the Python value {function!r} is not callable")


def _starlark_enumerate(
    x: Iterable[object],
    start: int = 0,
) -> list[tuple[int, object]]:
    _reject_starlark_non_iterable(x, "enumerate")
    return list(enumerate(x, start))


def _starlark_reversed(x: Iterable[object]) -> list[object]:
    _reject_starlark_non_iterable(x, "reversed")
    return list(x)[::-1]


def _starlark_zip(*iterables: Iterable[object]) -> list[tuple[object, ...]]:
    for iterable in iterables:
        _reject_starlark_non_iterable(iterable, "zip")
    return list(zip(*iterables))


def _starlark_type(x: object) -> str:
    if x is None:
        return "NoneType"
    if isinstance(x, bool):
        return "bool"
    if isinstance(x, int):
        return "int"
    if isinstance(x, float):
        return "float"
    if isinstance(x, str):
        return "string"
    if isinstance(x, bytes):
        return "bytes"
    if isinstance(x, list):
        return "list"
    if isinstance(x, tuple):
        return "tuple"
    if isinstance(x, dict):
        return "dict"
    if isinstance(x, set):
        return "set"
    if isinstance(x, range):
        return "range"
    if inspect.isfunction(x):
        return "function"
    if inspect.isbuiltin(x) or inspect.ismethod(x):
        return "builtin_function_or_method"
    return builtins.type(x).__name__


def _reject_starlark_non_iterable(value: object, func_name: str) -> None:
    if isinstance(value, (str, bytes)):
        raise RuntimeError(f"{func_name}: {_starlark_type(value)} is not iterable")


_STARLARK_STRING_ESCAPES: Final = {
    "\\": "\\\\",
    '"': '\\"',
    "\a": "\\a",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\v": "\\v",
}


class _StarlarkReprBuilder:
    """StringIO-backed builder for Starlark repr output.

    Writing fragments directly into the buffer avoids retaining an
    unbounded list of fragment strings until the final join; the buffer
    grows amortized while fragments can be released immediately.
    """

    __slots__ = ("_buffer",)

    def __init__(self) -> None:
        self._buffer = io.StringIO()

    def append(self, text: str) -> None:
        self._buffer.write(text)

    def build(self) -> str:
        return self._buffer.getvalue()


def _append_starlark_string_literal(
    builder: _StarlarkReprBuilder,
    s: str,
) -> None:
    builder.append('"')
    chunk_start = 0
    for i, ch in enumerate(s):
        escaped = _STARLARK_STRING_ESCAPES.get(ch)
        code = ord(ch)
        if escaped is None and not (
            code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F
        ):
            continue
        if chunk_start < i:
            builder.append(s[chunk_start:i])
        if escaped is not None:
            builder.append(escaped)
        elif code <= 0x7F:
            builder.append(f"\\x{code:02x}")
        else:
            builder.append(f"\\u{code:04x}")
        chunk_start = i + 1
    if chunk_start < len(s):
        builder.append(s[chunk_start:])
    builder.append('"')


def _append_starlark_bytes_literal(
    builder: _StarlarkReprBuilder,
    b: bytes,
) -> None:
    builder.append('b"')
    chunk_start = 0
    for i, byte in enumerate(b):
        ch = chr(byte)
        escaped = _STARLARK_STRING_ESCAPES.get(ch)
        if escaped is None and 0x20 <= byte < 0x7F:
            continue
        if chunk_start < i:
            builder.append(b[chunk_start:i].decode("ascii"))
        builder.append(escaped if escaped is not None else f"\\x{byte:02x}")
        chunk_start = i + 1
    if chunk_start < len(b):
        builder.append(b[chunk_start:].decode("ascii"))
    builder.append('"')


def _append_starlark_repr(
    builder: _StarlarkReprBuilder,
    x: object,
    active: set[int],
) -> None:
    if isinstance(x, str):
        _append_starlark_string_literal(builder, x)
        return
    if isinstance(x, bytes):
        _append_starlark_bytes_literal(builder, x)
        return
    if isinstance(x, list):
        builder.append("[")
        if id(x) in active:
            builder.append("...")
        else:
            active.add(id(x))
            try:
                for i, v in enumerate(x):
                    if i:
                        builder.append(", ")
                    _append_starlark_repr(builder, v, active)
            finally:
                active.remove(id(x))
        builder.append("]")
        return
    if isinstance(x, tuple):
        if id(x) in active:
            builder.append("(...)")
            return
        active.add(id(x))
        try:
            if not x:
                builder.append("()")
                return
            builder.append("(")
            if len(x) == 1:
                _append_starlark_repr(builder, x[0], active)
                builder.append(",)")
                return
            for i, v in enumerate(x):
                if i:
                    builder.append(", ")
                _append_starlark_repr(builder, v, active)
            builder.append(")")
        finally:
            active.remove(id(x))
        return
    if isinstance(x, dict):
        builder.append("{")
        if id(x) in active:
            builder.append("...")
        else:
            active.add(id(x))
            try:
                for i, (k, v) in enumerate(x.items()):
                    if i:
                        builder.append(", ")
                    _append_starlark_repr(builder, k, active)
                    builder.append(": ")
                    _append_starlark_repr(builder, v, active)
            finally:
                active.remove(id(x))
        builder.append("}")
        return
    if isinstance(x, set):
        builder.append("set([")
        for i, v in enumerate(x):
            if i:
                builder.append(", ")
            _append_starlark_repr(builder, v, active)
        builder.append("])")
        return
    builder.append(builtins.repr(x))


def _starlark_repr(x: object) -> str:
    builder = _StarlarkReprBuilder()
    _append_starlark_repr(builder, x, set())
    return builder.build()


def _starlark_str(x: object) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, bytes):
        return x.decode("utf-8", errors="replace")
    if isinstance(x, (list, tuple, dict, set)):
        return _starlark_repr(x)
    return builtins.str(x)


def _encode_starlark_utf8(s: str) -> bytes:
    try:
        return s.encode("utf-8")
    except UnicodeEncodeError:
        parts: list[bytes] = []
        for ch in s:
            try:
                parts.append(ch.encode("utf-8"))
            except UnicodeEncodeError:
                parts.append("\ufffd".encode("utf-8"))
        return b"".join(parts)


def _starlark_bytes(x: object) -> bytes:
    if isinstance(x, bytes):
        return x
    if isinstance(x, str):
        return _encode_starlark_utf8(x)
    if isinstance(x, (int, bool)):
        raise RuntimeError(
            f"bytes: got {_starlark_type(x)}, want string, bytes, or iterable of int"
        )
    try:
        values = list(x)  # type: ignore[call-overload]
    except TypeError as e:
        raise RuntimeError(
            f"bytes: got {_starlark_type(x)}, want string, bytes, or iterable of int"
        ) from e
    for value in values:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 255
        ):
            raise RuntimeError("bytes: expected iterable of integers in range(0, 256)")
    return builtins.bytes(values)


def _starlark_hash(x: object) -> int:
    if isinstance(x, str):
        data = x.encode("utf-16-be", errors="surrogatepass")
        h = 0
        for i in range(0, len(data), 2):
            unit = (data[i] << 8) | data[i + 1]
            h = (h * 31 + unit) & 0xFFFFFFFF
        if h & 0x80000000:
            h -= 0x100000000
        return h
    if isinstance(x, bytes):
        h = 2166136261
        for byte in x:
            h ^= byte
            h = (h * 16777619) & 0xFFFFFFFF
        return h
    raise RuntimeError(f"hash: got {_starlark_type(x)}, want string or bytes")


# The set of Python builtins exposed to plugin code in place of the real
# ``builtins`` module. Membership criterion: the name must either exist in
# Starlark or map cleanly onto a Starlark equivalent, so that keeping a
# plugin portable to a future Starlark backend does not require giving up
# any builtin listed here. Introspection / reflection / dynamic-eval
# builtins (``eval``, ``exec``, ``compile``, ``globals``, ``locals``,
# ``vars``, ``__import__``, ``open``, ...) are deliberately absent for the
# same reason: they have no Starlark counterpart. This is a portability
# fence, not a security boundary -- see the module docstring.
BUILTINS_TO_EXPOSE: Final = {
    k: getattr(builtins, k)
    for k in [
        "abs",
        "any",
        "all",
        "bool",
        "dict",
        "dir",
        "float",
        "getattr",
        "hasattr",
        "int",
        "len",
        "list",
        "max",
        "min",
        "print",
        "range",
        "set",
        "sorted",
        "tuple",
    ]
} | {
    "bytes": _starlark_bytes,
    "enumerate": _starlark_enumerate,
    "hash": _starlark_hash,
    "repr": _starlark_repr,
    "reversed": _starlark_reversed,
    "str": _starlark_str,
    "type": _starlark_type,
    "zip": _starlark_zip,
}

_PREDECLARED_NAMES: Final = frozenset(BUILTINS_TO_EXPOSE) | {
    "fail",
    "load",
    "ruyi_plugin_rev",
}


def _fail_helper(*args: object) -> NoReturn:
    raise RuntimeError(f"fail: {''.join(str(x) for x in args)}")


class UnsandboxedPluginHostContext(
    PluginHostContext[UnsandboxedModuleDict, UnsandboxedTrivialEvaluator]
):
    def make_loader(
        self,
        originating_file: pathlib.Path,
        module_cache: MutableMapping[str, UnsandboxedModuleDict],
        load_mode: PluginLoadMode,
    ) -> BasePluginLoader[UnsandboxedModuleDict]:
        return UnsandboxedRuyiPluginLoader(
            self, originating_file, module_cache, load_mode
        )

    def make_evaluator(self) -> UnsandboxedTrivialEvaluator:
        return UnsandboxedTrivialEvaluator()


def _is_name_private(n: str) -> bool:
    return n.startswith("_")


def _assert_name_is_public(n: str) -> None | NoReturn:
    if _is_name_private(n):
        raise RuntimeError(f"error: trying to load private name {n}")
    return None


class UnsandboxedRuyiPluginLoader(BasePluginLoader[UnsandboxedModuleDict]):
    def do_load_module(
        self,
        resolved_path: pathlib.Path,
        program: str,
        ruyi_host_bridge: Callable[[object], RuyiHostAPI],
    ) -> UnsandboxedModuleDict:
        self.host_logger.D(f"unsandboxed module load: path {resolved_path}")

        sub_loader = self.make_sub_loader(resolved_path)

        def _load_stmt_helper(
            spec: str,
            *values_to_bind: str,
            **renamed_values_to_bind: str,
        ) -> None:
            """Starlark-style ``load()`` exposed to plugins.

            This is deliberately *not* a wrapper over Python ``import``:
            it mirrors Starlark's ``load()`` statement so that plugin
            sources remain portable to a real Starlark backend. In
            particular, it binds names by injection into the caller's
            frame (matching Starlark semantics), and it refuses to bind
            names beginning with ``_``, matching Starlark's rule that
            underscore-prefixed symbols are module-private.

            ``import`` / ``from ... import ...`` are separately rejected
            by ``GatedLanguageFeaturesPass`` so that ``load()`` is the
            only way for plugins to pull in other modules.
            """
            mod = sub_loader.load(spec)

            curr_frame = inspect.currentframe()
            if curr_frame is None:
                raise RuntimeError(
                    "cannot inspect the Python runtime for the current frame"
                )

            parent_frame = curr_frame.f_back
            if parent_frame is None:
                raise RuntimeError(
                    "internal error: no parent frame for load() statement"
                )

            g = parent_frame.f_locals
            for name in values_to_bind:
                _assert_name_is_public(name)
                g[name] = mod[name]
            for dst_name, src_name in renamed_values_to_bind.items():
                _assert_name_is_public(src_name)
                g[dst_name] = mod[src_name]
            return  # noqa: PLR1711  # this is the end of the helper for readability

        code = self.source_to_code(program, resolved_path)
        mod_globals: dict[str, object] = {
            "__builtins__": BUILTINS_TO_EXPOSE,
            "fail": _fail_helper,
            "load": _load_stmt_helper,
            "ruyi_plugin_rev": ruyi_host_bridge,
        }
        # pylint: disable-next=exec-used
        exec(code, mod_globals)  # noqa: S102  # intentional, see the module doc for rationale
        return UnsandboxedModuleDict(mod_globals)

    # intentionally follows the importlib.abc.InspectLoader protocol, for
    # easier refactoring whenever necessary.
    @staticmethod
    def source_to_code(
        data: "Buffer | str | ast.Module",
        path: "str | os.PathLike[str]" = "<string>",
    ) -> CodeType:
        mod_ast: ast.Module
        if isinstance(data, ast.Module):
            mod_ast = data
        else:  # isinstance(data, str) or isinstance(data, Buffer)
            mod_ast = ast.parse(data, path, "exec")

        # lint the module on a best-effort basis to help fight syntax feature
        # creep
        lint_module(mod_ast)

        return compile(mod_ast, path, "exec")


def lint_module(mod: ast.Module) -> None:
    """Run best-effort parse-time lints over a plugin module AST.

    Runs ``GatedLanguageFeaturesPass`` followed by static-semantics
    checks that are cheap enough to be maintained and run, that serves
    to limit the potential deviation from real Starlark. Additional
    best-effort checks (for example a call-graph pass flagging obvious
    direct or mutual recursion) may be layered in over time. Anything
    added here should be understood as a lint, not a soundness
    guarantee -- see the module docstring for why real enforcement is
    out of scope.
    """
    try:
        GatedLanguageFeaturesPass().visit(mod)
    except _GatedFeatureError as e:
        raise RuntimeError(
            f"line {e.node.lineno}: {e.feature} is not allowed in plugin code"
        ) from e
    try:
        TopLevelControlFlowPass().visit(mod)
        LoadPlacementPass().visit(mod)
        GlobalReassignmentPass().visit(mod)
        NameResolutionPass().visit(mod)
    except _StaticSemanticError as e:
        raise RuntimeError(f"line {e.node.lineno}: {e.message}") from e


class _GatedFeatureError(Exception):
    """Internal signal raised by ``GatedLanguageFeaturesPass`` when it
    encounters a gated construct. Carries the offending AST node (for
    its line number) and a short human-readable name of the feature,
    so ``lint_module`` can surface a useful diagnostic instead of the
    bare node type.
    """

    def __init__(self, node: ast.stmt | ast.expr | ast.arg, feature: str) -> None:
        super().__init__(feature)
        self.node = node
        self.feature = feature


class _StaticSemanticError(Exception):
    """Internal signal raised by the Starlark static-semantics passes."""

    def __init__(
        self,
        node: ast.stmt | ast.expr | ast.arg,
        message: str,
    ) -> None:
        super().__init__(message)
        self.node = node
        self.message = message


def _bind_target_names(target: ast.expr) -> list[ast.Name]:
    """Return the ``Name`` nodes bound by an assignment/loop target."""
    if isinstance(target, ast.Name) and isinstance(target.ctx, ast.Store):
        return [target]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[ast.Name] = []
        for elt in target.elts:
            names.extend(_bind_target_names(elt))
        return names
    if isinstance(target, ast.Starred):
        return _bind_target_names(target.value)
    return []


def _load_stmt_binding_names(call: ast.Call) -> list[str]:
    """Return the local names bound by a ``load(...)`` call."""
    names: list[str] = []
    for arg in call.args[1:]:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            names.append(arg.value)
    for kw in call.keywords:
        if kw.arg is not None:
            names.append(kw.arg)
    return names


def _is_load_call(node: ast.AST) -> ast.Call | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "load"
    ):
        return node
    return None


class GlobalReassignmentPass(ast.NodeVisitor):
    """Reject multiple top-level bindings of the same name.

    Starlark checks module-scope name bindings statically and forbids
    rebinding a global; augmented assignment to a global is likewise
    rejected because it binds the name again.
    """

    def __init__(self) -> None:
        self._module_bindings: dict[str, int] = {}
        self._load_bindings: dict[str, int] = {}

    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            self._visit_module_stmt(stmt)

    def _record_module_binding(
        self,
        name: str,
        node: ast.stmt | ast.expr | ast.arg,
    ) -> None:
        if name in self._module_bindings:
            raise _StaticSemanticError(
                node,
                f"cannot reassign global `{name}` (first bound on line "
                f"{self._module_bindings[name]})",
            )
        if name in self._load_bindings:
            raise _StaticSemanticError(
                node,
                f"global `{name}` conflicts with name bound by load",
            )
        self._module_bindings[name] = node.lineno

    def _record_load_binding(
        self,
        name: str,
        node: ast.stmt | ast.expr | ast.arg,
    ) -> None:
        if name in self._load_bindings:
            raise _StaticSemanticError(
                node,
                f"cannot bind `{name}` more than once by load",
            )
        if name in self._module_bindings:
            raise _StaticSemanticError(
                node,
                f"load binding `{name}` conflicts with global",
            )
        self._load_bindings[name] = node.lineno

    def _visit_module_stmt(self, stmt: ast.stmt) -> None:
        if isinstance(stmt, ast.FunctionDef):
            self._record_module_binding(stmt.name, stmt)
            return
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                for name_node in _bind_target_names(target):
                    self._record_module_binding(name_node.id, name_node)
            return
        if isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                raise _StaticSemanticError(
                    stmt.target,
                    f"augmented assignment to global `{stmt.target.id}` is not allowed",
                )
            return
        if isinstance(stmt, ast.Expr):
            if (load_call := _is_load_call(stmt.value)) is not None:
                for name in _load_stmt_binding_names(load_call):
                    self._record_load_binding(name, load_call)
            return
        if isinstance(stmt, ast.If):
            for child in (*stmt.body, *stmt.orelse):
                self._visit_module_stmt(child)
            return
        if isinstance(stmt, ast.For):
            for name_node in _bind_target_names(stmt.target):
                self._record_module_binding(name_node.id, name_node)
            for child in (*stmt.body, *stmt.orelse):
                self._visit_module_stmt(child)


class TopLevelControlFlowPass(ast.NodeVisitor):
    """Reject ``if`` and ``for`` statements at module top level."""

    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            if isinstance(stmt, ast.If):
                raise _StaticSemanticError(
                    stmt,
                    "`if` statement at top level is not allowed",
                )
            if isinstance(stmt, ast.For):
                raise _StaticSemanticError(
                    stmt,
                    "`for` statement at top level is not allowed",
                )


class LoadPlacementPass(ast.NodeVisitor):
    """Reject ``load()`` calls except standalone top-level statements."""

    def __init__(self) -> None:
        self._function_depth = 0
        self._allowed_load_call: ast.Call | None = None

    def visit_Module(self, node: ast.Module) -> None:
        for stmt in node.body:
            if (
                isinstance(stmt, ast.Expr)
                and (load_call := _is_load_call(stmt.value)) is not None
            ):
                previous = self._allowed_load_call
                self._allowed_load_call = load_call
                try:
                    self.visit(stmt)
                finally:
                    self._allowed_load_call = previous
            else:
                self.visit(stmt)

    def _visit_function(self, node: ast.AST) -> None:
        self._function_depth += 1
        try:
            self.generic_visit(node)
        finally:
            self._function_depth -= 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._visit_function(node)

    def visit_Call(self, node: ast.Call) -> None:
        if _is_load_call(node) is not None and node is not self._allowed_load_call:
            if self._function_depth:
                raise _StaticSemanticError(
                    node,
                    "`load()` statement inside function is not allowed",
                )
            raise _StaticSemanticError(
                node,
                "`load()` call must be a standalone top-level statement",
            )
        self.generic_visit(node)


def _arg_names(args: ast.arguments) -> set[str]:
    names = {arg.arg for arg in args.posonlyargs}
    names.update(arg.arg for arg in args.args)
    names.update(arg.arg for arg in args.kwonlyargs)
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _collect_scope_bindings(stmts: Iterable[ast.stmt]) -> set[str]:
    names: set[str] = set()

    def visit_stmt(stmt: ast.stmt) -> None:
        if isinstance(stmt, ast.FunctionDef):
            names.add(stmt.name)
            return
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                names.update(n.id for n in _bind_target_names(target))
            return
        if isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                names.add(stmt.target.id)
            return
        if isinstance(stmt, ast.For):
            names.update(n.id for n in _bind_target_names(stmt.target))
            for child in (*stmt.body, *stmt.orelse):
                visit_stmt(child)
            return
        if isinstance(stmt, ast.If):
            for child in (*stmt.body, *stmt.orelse):
                visit_stmt(child)
            return
        if isinstance(stmt, ast.Expr):
            if (load_call := _is_load_call(stmt.value)) is not None:
                names.update(_load_stmt_binding_names(load_call))
            return
        if isinstance(stmt, ast.While):
            for child in (*stmt.body, *stmt.orelse):
                visit_stmt(child)

    for stmt in stmts:
        visit_stmt(stmt)
    return names


class NameResolutionPass:
    """Reject references to names with no binding in lexical scope.

    Starlark's name resolution is static and purely lexical: all bindings
    in a block are visible throughout that block, nested scopes see
    enclosing bindings, and the predeclared set covers builtins and host
    functions. This pass only checks existence, not dynamic
    definite-assignment.
    """

    def visit(self, mod: ast.Module) -> None:
        module_bindings = _collect_scope_bindings(mod.body)
        scopes = [module_bindings]
        for stmt in mod.body:
            self._check_stmt(stmt, scopes)

    def _check_name(self, name: ast.Name, scopes: list[set[str]]) -> None:
        if not isinstance(name.ctx, ast.Load):
            return
        if name.id in _PREDECLARED_NAMES or any(name.id in scope for scope in scopes):
            return
        raise _StaticSemanticError(name, f"undefined name `{name.id}`")

    def _check_defaults(
        self,
        args: ast.arguments,
        scopes: list[set[str]],
    ) -> None:
        for default in args.defaults:
            self._check_expr(default, scopes)
        for kw_default in args.kw_defaults:
            if kw_default is not None:
                self._check_expr(kw_default, scopes)

    def _check_comprehension(
        self,
        expr: ast.ListComp | ast.DictComp | ast.SetComp | ast.GeneratorExp,
        scopes: list[set[str]],
    ) -> None:
        bindings: set[str] = set()
        for gen in expr.generators:
            bindings.update(n.id for n in _bind_target_names(gen.target))
        comp_scopes = [*scopes, bindings]
        for index, gen in enumerate(expr.generators):
            iter_scopes = scopes if index == 0 else comp_scopes
            self._check_expr(gen.iter, iter_scopes)
            self._check_expr(gen.target, comp_scopes)
            for if_expr in gen.ifs:
                self._check_expr(if_expr, comp_scopes)
        if isinstance(expr, ast.DictComp):
            self._check_expr(expr.key, comp_scopes)
            if expr.value is not None:
                self._check_expr(expr.value, comp_scopes)
        else:
            self._check_expr(expr.elt, comp_scopes)

    def _check_expr(self, expr: ast.expr, scopes: list[set[str]]) -> None:
        if isinstance(expr, ast.Name):
            self._check_name(expr, scopes)
            return
        if isinstance(expr, ast.Lambda):
            self._check_defaults(expr.args, scopes)
            lambda_bindings = _arg_names(expr.args)
            self._check_expr(expr.body, [*scopes, lambda_bindings])
            return
        if isinstance(
            expr,
            (ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp),
        ):
            self._check_comprehension(expr, scopes)
            return
        self._check_children(expr, scopes)

    def _check_children(self, node: ast.AST, scopes: list[set[str]]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                self._check_expr(child, scopes)
            elif isinstance(child, ast.stmt):
                self._check_stmt(child, scopes)
            elif isinstance(child, ast.arguments):
                continue
            elif isinstance(child, ast.AST):
                self._check_children(child, scopes)

    def _check_stmt(self, stmt: ast.stmt, scopes: list[set[str]]) -> None:
        if isinstance(stmt, ast.FunctionDef):
            self._check_defaults(stmt.args, scopes)
            func_bindings = _collect_scope_bindings(stmt.body) | _arg_names(stmt.args)
            func_scopes = [*scopes, func_bindings]
            for child in stmt.body:
                self._check_stmt(child, func_scopes)
            return
        if isinstance(stmt, ast.If):
            self._check_expr(stmt.test, scopes)
            for child in (*stmt.body, *stmt.orelse):
                self._check_stmt(child, scopes)
            return
        if isinstance(stmt, ast.For):
            self._check_expr(stmt.iter, scopes)
            self._check_expr(stmt.target, scopes)
            for child in (*stmt.body, *stmt.orelse):
                self._check_stmt(child, scopes)
            return
        if isinstance(stmt, ast.While):
            self._check_expr(stmt.test, scopes)
            for child in (*stmt.body, *stmt.orelse):
                self._check_stmt(child, scopes)
            return
        if isinstance(stmt, ast.Assign):
            self._check_expr(stmt.value, scopes)
            for target in stmt.targets:
                self._check_expr(target, scopes)
            return
        if isinstance(stmt, ast.AugAssign):
            self._check_expr(stmt.target, scopes)
            self._check_expr(stmt.value, scopes)
            return
        if isinstance(stmt, ast.Expr):
            self._check_expr(stmt.value, scopes)
            return
        if isinstance(stmt, ast.Return):
            if stmt.value is not None:
                self._check_expr(stmt.value, scopes)
            return
        if isinstance(stmt, (ast.Pass, ast.Break, ast.Continue)):
            return
        self._check_children(stmt, scopes)


def _reject_annotated_args(args: ast.arguments) -> None:
    """Raise ``_GatedFeatureError`` if any parameter in ``args`` carries
    a type annotation. Starlark's Parameter grammar has no annotation
    production, so annotations on any category of parameter -- regular,
    positional-only, keyword-only, ``*args``, or ``**kwargs`` -- are
    rejected uniformly.
    """
    for arg in (
        *args.posonlyargs,
        *args.args,
        *args.kwonlyargs,
        *((args.vararg,) if args.vararg is not None else ()),
        *((args.kwarg,) if args.kwarg is not None else ()),
    ):
        if arg.annotation is not None:
            raise _GatedFeatureError(arg.annotation, "parameter type annotation")


def _reject_duplicate_params(args: ast.arguments) -> None:
    """Raise ``_GatedFeatureError`` on duplicate parameter names."""
    all_args: list[ast.arg] = [
        *args.posonlyargs,
        *args.args,
        *args.kwonlyargs,
    ]
    if args.vararg is not None:
        all_args.append(args.vararg)
    if args.kwarg is not None:
        all_args.append(args.kwarg)
    seen: set[str] = set()
    for arg in all_args:
        if arg.arg in seen:
            raise _GatedFeatureError(arg, "duplicate parameter name")
        seen.add(arg.arg)


def _find_slice_assign_target(target: ast.expr) -> ast.Subscript | None:
    """Return the offending ``Subscript`` node if ``target`` is, or
    directly contains within a top-level tuple/list unpacking, a
    subscript whose slice is an ``ast.Slice``. Return ``None`` otherwise.

    The check is deliberately shallow: Starlark's spec says "Starlark
    does not allow a slice expression to be the target of an assignment,
    although it may appear as a subexpression in the target," and
    forms like ``a[b[c:d]] = x`` are explicitly legal. We therefore
    only inspect the target spine itself (tuple/list unpacking), not
    arbitrary sub-expressions underneath a Subscript's value.
    """
    if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Slice):
        return target
    if isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            if (found := _find_slice_assign_target(elt)) is not None:
                return found
    return None


def _find_starred_in_target(target: ast.expr) -> ast.Starred | None:
    """Return the offending ``Starred`` node if ``target`` is, or
    contains anywhere within a tuple/list unpacking spine, a starred
    expression. Return ``None`` otherwise.

    Starlark's ``LoopVariables`` and ``AssignStmt`` LHS grammars do not
    permit ``*x`` unpacking; a starred target would have no portable
    equivalent. Starred expressions on the *right-hand side* or inside
    call arguments (``f(*args)``) are a separate grammatical position
    and are not checked here.
    """
    if isinstance(target, ast.Starred):
        return target
    if isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            if (found := _find_starred_in_target(elt)) is not None:
                return found
    return None


class GatedLanguageFeaturesPass(ast.NodeVisitor):
    """Reject Python syntax that has no Starlark analogue.

    Each ``visit_*`` override below names one construct that is gated
    at parse time. The selection criterion is *Starlark portability*,
    not safety: a feature is gated if accepting it would make it
    materially harder to move plugin sources back to a real Starlark
    runtime later. Rejected constructs include, among others:

    * ``NamedExpr`` (walrus) -- not in Starlark.
    * Decorators, return type annotations, parameter annotations and
      positional-only parameters on ``FunctionDef`` -- none of these
      have a production in Starlark's ``DefStmt`` or Parameter grammar.
    * ``AnnAssign`` (variable type annotations) -- no analogue.
    * ``JoinedStr`` (f-strings) and ``TemplateStr`` (t-strings) --
      Starlark has only plain string and bytes literals.
    * ``Set`` / ``SetComp`` -- Starlark has no set type or set
      comprehensions.
    * ``GeneratorExp`` -- Starlark has no generators.
    * ``Delete`` (``del`` statement) -- not in Starlark.
    * ``BinOp`` / ``AugAssign`` with ``MatMult`` (``@``, ``@=``) or
      ``Pow`` (``**``, ``**=``) -- not in Starlark's operator list.
    * ``Compare`` with more than one operator (chained comparisons) --
      Starlark's comparison operators are non-associative.
    * ``While`` -- not in Starlark's Statement grammar.
    * Slice expressions in assignment targets, and starred expressions
      in assignment / loop-variable targets -- forbidden by Starlark's
      ``AssignStmt`` and ``LoopVariables`` grammars respectively.
    * ``Raise``, ``Assert`` -- Starlark uses ``fail()`` for errors.
    * ``Import`` / ``ImportFrom`` -- Starlark uses ``load()``; see
      ``_load_stmt_helper``.
    * ``Try`` / ``TryStar`` / ``With`` -- no Starlark equivalents.
    * ``Match`` -- not in Starlark.
    * ``Yield`` / ``YieldFrom`` -- Starlark has no generators.
    * ``Global`` / ``Nonlocal`` -- Starlark's scoping rules differ.
    * ``ClassDef`` -- Starlark has no user-defined classes.
    * ``TypeAlias`` and function type parameters -- no type syntax in
      Starlark.
    * ``AsyncFunctionDef`` / ``Await`` / ``AsyncFor`` / ``AsyncWith``
      -- Starlark has no async model.
    * Ellipsis, complex literals, and ``u``-prefixed strings -- no
      Starlark literals.
    * Call argument forms disallowed by Starlark: multiple ``*args``,
      positional/keyword arguments after ``*args``, and duplicate
      keyword arguments.

    The gate is necessarily best-effort: CPython's grammar is larger
    than Starlark's and evolves between releases. When a new language
    feature lands in CPython, the default choice should be to add it
    here -- anything not already required by an existing plugin is
    cheaper to forbid now than to un-ship later.

    This is a portability fence, not a security boundary; see the
    module docstring.
    """

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        raise _GatedFeatureError(node, "walrus operator (`:=`)")

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        # Decorators have no analogue in the Starlark ``DefStmt`` grammar.
        # Reject them, but continue recursing into the body so that other
        # gated constructs inside the function are still reported.
        if node.decorator_list:
            raise _GatedFeatureError(node.decorator_list[0], "decorator")
        if getattr(node, "type_params", ()):
            raise _GatedFeatureError(node, "type parameter")
        # Starlark's parameter grammar has no annotation syntax, and its
        # function headers have no return-type annotation. Reject both.
        if node.returns is not None:
            raise _GatedFeatureError(node.returns, "return type annotation")
        _reject_annotated_args(node.args)
        # Starlark's Parameter grammar has no ``/`` marker (PEP 570), so
        # positional-only parameters have no way to be expressed there.
        if node.args.posonlyargs:
            raise _GatedFeatureError(
                node.args.posonlyargs[0], "positional-only parameter (`/`)"
            )
        _reject_duplicate_params(node.args)
        self.generic_visit(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        if node.args.posonlyargs:
            raise _GatedFeatureError(
                node.args.posonlyargs[0], "positional-only parameter (`/`)"
            )
        _reject_duplicate_params(node.args)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        star_args = [arg for arg in node.args if isinstance(arg, ast.Starred)]
        if len(star_args) > 1:
            raise _GatedFeatureError(star_args[1], "multiple `*args` arguments in call")
        if star_args:
            star = star_args[0]
            star_index = node.args.index(star)
            for arg in node.args[star_index + 1 :]:
                if not isinstance(arg, ast.Starred):
                    raise _GatedFeatureError(arg, "positional argument after `*args`")
            star_pos = (star.lineno, star.col_offset)
            for kw in node.keywords:
                if (
                    kw.arg is not None
                    and (kw.value.lineno, kw.value.col_offset) > star_pos
                ):
                    raise _GatedFeatureError(kw.value, "keyword argument after `*args`")
        seen_keywords: set[str] = set()
        for kw in node.keywords:
            if kw.arg is None:
                continue
            if kw.arg in seen_keywords:
                raise _GatedFeatureError(kw.value, "duplicate keyword argument")
            seen_keywords.add(kw.arg)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        raise _GatedFeatureError(node, "variable type annotation")

    def visit_TypeAlias(self, node: ast.stmt) -> None:
        raise _GatedFeatureError(node, "`type` statement")

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        # Starlark's lexical grammar offers only plain string and bytes
        # literals. Reject f-strings so that plugin sources stay portable.
        raise _GatedFeatureError(node, "f-string")

    def visit_TemplateStr(self, node: ast.expr) -> None:
        raise _GatedFeatureError(node, "template string (t-string)")

    def visit_Constant(self, node: ast.Constant) -> None:
        if node.value is Ellipsis:
            raise _GatedFeatureError(node, "ellipsis literal (`...`)")
        if isinstance(node.value, complex):
            raise _GatedFeatureError(node, "complex literal")
        if node.kind == "u":
            raise _GatedFeatureError(node, "unicode string prefix (`u`)")

    def visit_Set(self, node: ast.Set) -> None:
        # Starlark has no set type and therefore no set-display syntax.
        raise _GatedFeatureError(node, "set display")

    def visit_SetComp(self, node: ast.SetComp) -> None:
        # Starlark's comprehension grammar offers only ListComp and
        # DictComp; set comprehensions have no equivalent.
        raise _GatedFeatureError(node, "set comprehension")

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        # Starlark has no generators and no generator-expression
        # production in its grammar.
        raise _GatedFeatureError(node, "generator expression")

    def visit_Delete(self, node: ast.Delete) -> None:
        # Starlark's spec explicitly states that it does not have a
        # ``del`` statement.
        raise _GatedFeatureError(node, "`del` statement")

    def visit_While(self, node: ast.While) -> None:
        # Starlark's Statement grammar only has DefStmt, IfStmt, ForStmt
        # and SimpleStmt; ``while`` is listed among the reserved-but-
        # unused keywords. Rejecting it here also keeps plugin loops
        # bounded in the same way Starlark intends.
        raise _GatedFeatureError(node, "`while` loop")

    def visit_BinOp(self, node: ast.BinOp) -> None:
        # ``@`` (matrix multiplication) and ``**`` (power) are not in
        # Starlark's binary operator list. Other binary operators are fine.
        if isinstance(node.op, ast.MatMult):
            raise _GatedFeatureError(node, "matrix-multiplication operator (`@`)")
        if isinstance(node.op, ast.Pow):
            raise _GatedFeatureError(node, "power operator (`**`)")
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        # Same reasoning for the in-place forms ``@=`` and ``**=``.
        if isinstance(node.op, ast.MatMult):
            raise _GatedFeatureError(node, "matrix-multiplication assignment (`@=`)")
        if isinstance(node.op, ast.Pow):
            raise _GatedFeatureError(node, "power assignment (`**=`)")
        # Starlark forbids a slice expression on the LHS of an assignment.
        if (bad := _find_slice_assign_target(node.target)) is not None:
            raise _GatedFeatureError(bad, "slice as assignment target")
        # Starlark does not permit ``*x`` unpacking in an assignment LHS.
        if (starred := _find_starred_in_target(node.target)) is not None:
            raise _GatedFeatureError(starred, "starred assignment target")
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        # Starlark forbids a slice expression on the LHS of an assignment.
        for target in node.targets:
            if (bad := _find_slice_assign_target(target)) is not None:
                raise _GatedFeatureError(bad, "slice as assignment target")
            if (starred := _find_starred_in_target(target)) is not None:
                raise _GatedFeatureError(starred, "starred assignment target")
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        if (bad := _find_slice_assign_target(node.target)) is not None:
            raise _GatedFeatureError(bad, "slice as assignment target")
        # Starlark's LoopVariables grammar permits no ``*x`` unpacking.
        if (starred := _find_starred_in_target(node.target)) is not None:
            raise _GatedFeatureError(starred, "starred loop variable")
        self.generic_visit(node)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        for gen in node.generators:
            if (bad := _find_slice_assign_target(gen.target)) is not None:
                raise _GatedFeatureError(bad, "slice as assignment target")
            if (starred := _find_starred_in_target(gen.target)) is not None:
                raise _GatedFeatureError(starred, "starred loop variable")
        self.generic_visit(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        for gen in node.generators:
            if (bad := _find_slice_assign_target(gen.target)) is not None:
                raise _GatedFeatureError(bad, "slice as assignment target")
            if (starred := _find_starred_in_target(gen.target)) is not None:
                raise _GatedFeatureError(starred, "starred loop variable")
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        # Starlark spec: "Comparison operators, ``in``, and ``not in`` are
        # non-associative, so the parser will not accept ``0 <= i < n``."
        # Reject chained comparisons (more than one operator in a single
        # Compare node) accordingly.
        if len(node.ops) > 1:
            raise _GatedFeatureError(node, "chained comparison")
        # Starlark's comparison operator list is ``==``, ``!=``, ``<``,
        # ``>``, ``<=``, ``>=``, ``in`` and ``not in``; there are no
        # identity operators.
        for op in node.ops:
            if isinstance(op, ast.Is):
                raise _GatedFeatureError(node, "`is` operator")
            if isinstance(op, ast.IsNot):
                raise _GatedFeatureError(node, "`is not` operator")
        self.generic_visit(node)

    def visit_Raise(self, node: ast.Raise) -> None:
        raise _GatedFeatureError(node, "`raise` statement")

    def visit_Assert(self, node: ast.Assert) -> None:
        raise _GatedFeatureError(node, "`assert` statement")

    def visit_Import(self, node: ast.Import) -> None:
        raise _GatedFeatureError(node, "`import` statement")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        raise _GatedFeatureError(node, "`from ... import ...` statement")

    def visit_Try(self, node: ast.Try) -> None:
        raise _GatedFeatureError(node, "`try` statement")

    def visit_TryStar(self, node: ast.TryStar) -> None:
        raise _GatedFeatureError(node, "`try ... except*` statement")

    def visit_With(self, node: ast.With) -> None:
        raise _GatedFeatureError(node, "`with` statement")

    def visit_Match(self, node: ast.Match) -> None:
        raise _GatedFeatureError(node, "`match` statement")

    def visit_Yield(self, node: ast.Yield) -> None:
        raise _GatedFeatureError(node, "`yield` expression")

    def visit_YieldFrom(self, node: ast.YieldFrom) -> None:
        raise _GatedFeatureError(node, "`yield from` expression")

    def visit_Global(self, node: ast.Global) -> None:
        raise _GatedFeatureError(node, "`global` statement")

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        raise _GatedFeatureError(node, "`nonlocal` statement")

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        raise _GatedFeatureError(node, "`class` definition")

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        raise _GatedFeatureError(node, "`async def` function")

    def visit_Await(self, node: ast.Await) -> None:
        raise _GatedFeatureError(node, "`await` expression")

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        raise _GatedFeatureError(node, "`async for` loop")

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        raise _GatedFeatureError(node, "`async with` statement")
