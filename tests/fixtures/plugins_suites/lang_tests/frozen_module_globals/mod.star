load("./exported.star", "items")

# Starlark freezes all values in a loaded module's top-level environment.
val = items
items.append(1)
