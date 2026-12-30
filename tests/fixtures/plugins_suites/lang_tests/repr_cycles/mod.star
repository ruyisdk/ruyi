# Starlark repr detects cycles in mutable containers.
a = []
a.append(a)
d = {}
d["self"] = d
l = []
t = (l,)
l.append(t)
val = (repr(a), repr(d), str(a), repr(t))
