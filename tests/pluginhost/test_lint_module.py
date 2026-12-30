import ast
import sys

import pytest

from ruyi.pluginhost.unsandboxed import lint_module


def _lint(src: str) -> None:
    lint_module(ast.parse(src))


def test_plain_module_passes() -> None:
    _lint("x = 1\ndef f(a, b):\n    return a + b\ny = [f(i, 1) for i in range(10)]\n")


def test_slice_in_value_position_passes() -> None:
    # Slicing on the RHS of an assignment, and as a subexpression on the
    # LHS but not as the outermost Subscript's slice, is legal Starlark.
    _lint("xs = [1, 2, 3]\na = xs[1:3]\n")
    _lint("xs = [0]\nys = [0, 1, 2]\nxs[ys[1:3]] = 0\n")


def test_starred_in_call_and_rhs_passes() -> None:
    # ``*args`` / ``**kwargs`` in call arguments and starred elements on
    # the RHS of an assignment are valid Starlark and must not be gated.
    _lint("f = None\nargs = []\nkwargs = {}\nf(*args, **kwargs)\n")
    _lint("f = None\nargs = []\nf(x=1, *args)\n")
    _lint("a = [1]\nb = [2]\nxs = [*a, *b]\n")


@pytest.mark.parametrize(
    ("src", "expected_feature"),
    [
        ("y = (x := 1)\n", "walrus"),
        ("raise ValueError('x')\n", "raise"),
        ("assert True\n", "assert"),
        ("import os\n", "import"),
        ("from os import path\n", "from"),
        ("try:\n    pass\nexcept Exception:\n    pass\n", "try"),
        ("with open('x') as f:\n    pass\n", "with"),
        (
            "match x:\n    case 1:\n        pass\n    case _:\n        pass\n",
            "match",
        ),
        ("def g():\n    yield 1\n", "yield"),
        ("def g():\n    yield from [1]\n", "yield from"),
        ("def g():\n    global x\n", "global"),
        (
            (
                "def outer():\n"
                "    x = 1\n"
                "    def inner():\n"
                "        nonlocal x\n"
                "    return inner\n"
            ),
            "nonlocal",
        ),
        ("class C:\n    pass\n", "class"),
        ("async def g():\n    pass\n", "async def"),
        ("@staticmethod\ndef f():\n    pass\n", "decorator"),
        ("x: int = 1\n", "variable type annotation"),
        ("def f() -> int:\n    return 1\n", "return type annotation"),
        ("def f(x: int):\n    return x\n", "parameter type annotation"),
        ("x = f'hello {name}'\n", "f-string"),
        ("x = {1, 2, 3}\n", "set display"),
        ("x = {i for i in range(3)}\n", "set comprehension"),
        ("x = sum(i for i in range(3))\n", "generator expression"),
        ("x = [1]\ndel x\n", "del"),
        ("x = a @ b\n", "matrix-multiplication operator"),
        ("a @= b\n", "matrix-multiplication assignment"),
        ("x = a ** b\n", "power operator"),
        ("def f(a):\n    a **= 2\n    return a\n", "power assignment"),
        ("x = ...\n", "ellipsis literal"),
        ("x = 1j\n", "complex literal"),
        ("x = u'abc'\n", "unicode string prefix"),
        ("f = lambda x, /: x\n", "positional-only parameter"),
        ("f(*a, *b)\n", "multiple `*args` arguments in call"),
        ("f(*a, 1)\n", "positional argument after `*args`"),
        ("f(*a, x=1)\n", "keyword argument after `*args`"),
        ("f(x=1, x=2)\n", "duplicate keyword argument"),
        ("def f(x, x):\n    return x\n", "duplicate parameter name"),
        ("f = lambda x, x: x\n", "duplicate parameter name"),
        ("ok = 0 <= i < n\n", "chained comparison"),
        ("ok = a is b\n", "`is` operator"),
        ("ok = a is not b\n", "`is not` operator"),
        ("def f(a, /, b):\n    return a + b\n", "positional-only parameter"),
        ("def f():\n    while True:\n        pass\n", "while"),
        ("xs[1:3] = [0]\n", "slice as assignment target"),
        ("xs[1:3] += [0]\n", "slice as assignment target"),
        ("(xs[1:3], y[0]) = (0, 1)\n", "slice as assignment target"),
        ("[xs[1:3], y[0]] = [0, 1]\n", "slice as assignment target"),
        (
            "def f(xs, ys):\n    for xs[1:3] in ys:\n        pass\n",
            "slice as assignment target",
        ),
        (
            "def f(xs, ys):\n    return [1 for xs[1:3] in ys]\n",
            "slice as assignment target",
        ),
        (
            "def f(xs, ys):\n    return {1: 1 for xs[1:3] in ys}\n",
            "slice as assignment target",
        ),
        ("a, *rest = xs\n", "starred assignment target"),
        ("for *a, b in xs:\n    pass\n", "starred loop variable"),
        ("y = [x for *a, b in xs]\n", "starred loop variable"),
        ("y = {k: v for *a, (k, v) in xs}\n", "starred loop variable"),
        # `await`, `async for`, `async with` can only occur syntactically
        # inside an `async def`, so they are shadowed by the `async def`
        # rejection above; they have their own ``visit_*`` overrides anyway
        # for defence in depth.
    ],
)
def test_gated_feature_is_rejected(src: str, expected_feature: str) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint(src)
    msg = str(excinfo.value)
    assert "is not allowed in plugin code" in msg
    assert expected_feature in msg
    assert "line " in msg


@pytest.mark.parametrize(
    ("src", "expected_line", "expected_feature"),
    [
        # Walrus on the third line of the module.
        ("x = 1\ny = 2\nz = (w := 3)\n", 3, "walrus"),
        # ``del`` on line 2.
        ("x = [1]\ndel x\n", 2, "del"),
        # Decorator declared on line 1, its function header on line 2;
        # the gate reports the decorator's own line.
        ("@staticmethod\ndef f():\n    return 1\n", 1, "decorator"),
        # Nested gated construct: the inner ``while`` is on line 3.
        ("def f():\n    x = 1\n    while x:\n        x = 0\n", 3, "while"),
    ],
)
def test_gated_feature_reports_correct_line(
    src: str, expected_line: int, expected_feature: str
) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint(src)
    msg = str(excinfo.value)
    assert f"line {expected_line}:" in msg
    assert expected_feature in msg


def test_local_reassignment_passes() -> None:
    _lint("def f():\n    x = 1\n    x = 2\n    return x\n")


def test_predeclared_name_shadowing_passes() -> None:
    # Starlark permits shadowing a predeclared name once per binding.
    _lint("len = 1\nval = len\n")
    _lint("def len():\n    pass\n")
    _lint("def f(len):\n    return len\n")
    _lint('load("mod.star", "len")\nval = len\n')


@pytest.mark.parametrize(
    ("src", "expected_line"),
    [
        ("x = 1\nx = 2\n", 2),
        ("len = 1\nlen = 2\n", 2),
        ("x = 1\ndef f():\n    return x\nx = 2\n", 4),
        ("x = 1\nx, y = 2, 3\n", 2),
        ("def f():\n    pass\ndef f():\n    pass\n", 3),
    ],
)
def test_global_reassignment_is_rejected(src: str, expected_line: int) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint(src)
    msg = str(excinfo.value)
    assert f"line {expected_line}:" in msg
    assert "cannot reassign global" in msg


def test_global_augmented_assignment_is_rejected() -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint("x = 1\nx += 1\n")
    msg = str(excinfo.value)
    assert "line 2:" in msg
    assert "augmented assignment to global" in msg


def test_load_binding_conflicting_with_global_is_rejected() -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint('x = 1\nload("mod.star", "x")\n')
    msg = str(excinfo.value)
    assert "line 2:" in msg
    assert "conflicts with global" in msg


def test_statically_valid_scopes_pass() -> None:
    _lint(
        "x = 1\n"
        "def f(a):\n"
        "    b = a + x\n"
        "    def g(c):\n"
        "        return b + c\n"
        "    return g\n"
        "y = [i * x for i in range(3)]\n"
    )
    _lint('load("mod.star", "x", y="z")\nval = x + y\n')


@pytest.mark.parametrize(
    ("src", "expected_line"),
    [
        ("y = missing\n", 1),
        ("def f():\n    if False:\n        return missing\n    return 0\n", 3),
        ("def f(x=missing):\n    return x\n", 1),
        ("xs = [missing for i in range(3)]\n", 1),
        ("xs = [i for i in range(3)]\ny = i\n", 2),
    ],
)
def test_undefined_name_is_rejected(src: str, expected_line: int) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint(src)
    msg = str(excinfo.value)
    assert f"line {expected_line}:" in msg
    assert "undefined name" in msg


def test_control_flow_inside_function_passes() -> None:
    _lint(
        "def f():\n"
        "    if True:\n"
        "        x = 1\n"
        "    for i in range(1):\n"
        "        x = i\n"
        "    return x\n"
    )


@pytest.mark.parametrize(
    ("src", "expected_line", "expected_feature"),
    [
        ("if True:\n    x = 1\n", 1, "`if` statement at top level"),
        ("for i in range(1):\n    x = i\n", 1, "`for` statement at top level"),
    ],
)
def test_top_level_control_flow_is_rejected(
    src: str,
    expected_line: int,
    expected_feature: str,
) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint(src)
    msg = str(excinfo.value)
    assert f"line {expected_line}:" in msg
    assert expected_feature in msg


def test_load_inside_function_is_rejected() -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint('def f():\n    load("mod.star", "x")\n    return x\n')
    msg = str(excinfo.value)
    assert "line 2:" in msg
    assert "load" in msg
    assert "inside function" in msg


@pytest.mark.parametrize(
    "src",
    [
        'x = load("mod.star", "a")\n',
        'x = 1 + load("mod.star", "a")\n',
        'print(load("mod.star", "a"))\n',
    ],
)
def test_load_expression_is_rejected(src: str) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint(src)
    msg = str(excinfo.value)
    assert "line 1:" in msg
    assert "load" in msg
    assert "standalone top-level statement" in msg


@pytest.mark.skipif(
    sys.version_info < (3, 12),
    reason="requires Python 3.12+ type syntax",
)
@pytest.mark.parametrize(
    ("src", "expected_feature"),
    [
        ("type Alias = tuple[int, str]\n", "`type` statement"),
        ("def f[T](x):\n    return x\n", "type parameter"),
    ],
)
def test_new_type_syntax_is_rejected(src: str, expected_feature: str) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint(src)
    msg = str(excinfo.value)
    assert "is not allowed in plugin code" in msg
    assert expected_feature in msg
    assert "line 1:" in msg


@pytest.mark.skipif(
    sys.version_info < (3, 14),
    reason="requires Python 3.14+ template string syntax",
)
def test_template_string_is_rejected() -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint('name = "x"\nx = t"hello {name}"\n')
    msg = str(excinfo.value)
    assert "line 2:" in msg
    assert "t-string" in msg
    assert "is not allowed in plugin code" in msg


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="requires Python 3.15+ lazy import syntax",
)
def test_lazy_import_is_rejected() -> None:
    with pytest.raises(RuntimeError) as excinfo:
        _lint("lazy import os\n")
    msg = str(excinfo.value)
    assert "line 1:" in msg
    assert "import" in msg
