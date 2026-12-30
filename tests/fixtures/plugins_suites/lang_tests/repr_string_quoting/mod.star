# Starlark's repr() quotes strings with double quotes, including nested values.
val = (repr("x"), repr(["x"]))
