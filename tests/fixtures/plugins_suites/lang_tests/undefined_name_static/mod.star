# Starlark rejects references to undefined names statically, even in
# unreachable code. Python only resolves the name if the branch runs.
def f():
    if False:
        return undefined_name
    return 0


val = f()
