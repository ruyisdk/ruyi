# Starlark's type() returns a type name string.
val = (
    type(None),
    type(True),
    type(1),
    type(1.0),
    type("x"),
    type([]),
    type({})
)
