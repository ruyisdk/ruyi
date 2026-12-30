# From the "Iteration" section of the Starlark spec.
def mutate_while_iterating():
    a = [5, 11, 12, 13, 8]
    for x in a:
        if x > 10:
            a.remove(x)
    return a


val = mutate_while_iterating()
