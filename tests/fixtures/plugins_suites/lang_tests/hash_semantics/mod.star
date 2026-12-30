# Starlark hash() uses fixed algorithms for strings and bytes.
val = (hash("abc"), hash(b"abc"), hash("polygenelubricants"))
