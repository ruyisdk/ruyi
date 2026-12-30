# Starlark permits load() only at module top level.
def f():
    load("./exported.star", "x")
    return x


val = 1
