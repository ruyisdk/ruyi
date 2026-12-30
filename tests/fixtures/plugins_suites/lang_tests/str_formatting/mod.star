# Starlark's str() uses Starlark repr formatting for containers and decodes
# bytes to text.
val = (str(["x"]), str({"k": "v"}), str(b"abc"))
