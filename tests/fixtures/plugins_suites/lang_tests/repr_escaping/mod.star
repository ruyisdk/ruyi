# repr() preserves Starlark quoting and escaping across nested values.
val = (
    repr('a"b'),
    repr(b"\xff"),
    repr((1,)),
    repr({"k": ["x"]}),
    repr("\u0085")
)
