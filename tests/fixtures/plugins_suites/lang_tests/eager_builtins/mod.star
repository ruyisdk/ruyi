# Starlark's enumerate(), zip(), and reversed() return lists rather than
# iterator objects.
val = (
    enumerate(["a"]) == [(0, "a")],
    zip([1], [2]) == [(1, 2)],
    reversed([1, 2]) == [2, 1]
)
