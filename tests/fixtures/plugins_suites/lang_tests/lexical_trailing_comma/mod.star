# Starlark rejects a trailing comma in an unparenthesized tuple expression.
def f(d):
    return [(v, k) for k, v, in d.items()]


val = f({"a": 1})
