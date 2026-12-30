# Starlark set iteration follows insertion order.
s = set([3, 1, 3, 2])
s.add(4)
s.add(3)
val = list(s)
