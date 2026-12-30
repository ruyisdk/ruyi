# Starlark booleans are not numbers: 1 == True is False, and dict keeps
# distinct entries for keys 1 and True.
val = (1 == True, len({1: "int", True: "bool"}))
