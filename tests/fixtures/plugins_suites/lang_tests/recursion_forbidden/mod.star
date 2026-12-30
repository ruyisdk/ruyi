# From the "Functions" section of the Starlark spec: recursion is a dynamic
# error.
def fact(n):
    if n <= 1:
        return 1
    return n * fact(n - 1)


val = fact(5)
