# Starlark text-string octal/hex escapes must be <= 127 and do not have
# Python's \N{...} named escape form.
val = ("\377", "\N{SNOWMAN}")
