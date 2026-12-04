import pathlib

SOURCE = pathlib.Path("contentops/const.py")
lines = SOURCE.read_bytes().split(b"\n")
first = lines[0]
assert first.endswith(b'""'), first[-6:]
lines[0] = first + b'"'
SOURCE.write_bytes(b"\n".join(lines))
print("line1 ->", lines[0][-10:])
