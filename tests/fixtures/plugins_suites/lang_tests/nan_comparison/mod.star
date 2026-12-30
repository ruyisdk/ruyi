# Starlark defines NaN == NaN and NaN > +Inf.
nan = float("nan")
val = (nan == nan, nan > float("inf"))
