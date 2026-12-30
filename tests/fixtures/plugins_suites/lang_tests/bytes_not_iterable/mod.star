# Starlark bytes are not iterable; list(b"abc") is a dynamic error.
val = list(b"abc")
