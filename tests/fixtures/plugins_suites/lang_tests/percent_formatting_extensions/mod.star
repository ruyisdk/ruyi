# Starlark rejects Python's width/flag extensions and %d on booleans.
val = ("%02d" % 5, "%d" % True)
