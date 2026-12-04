"""把还带坏字节的行导成可读的 UTF-8 文本（坏字节位置用 ◇ 标出），供人工补字。"""

import pathlib

import recover_const as rc

SOURCE = pathlib.Path("contentops/const.py")
OUT = pathlib.Path("tools/_const_lines.txt")

data = bytearray(SOURCE.read_bytes())
positions = rc.corrupt_positions(data)
lines = sorted({data[:index].count(b"\n") + 1 for index in positions})
raw = bytes(data).split(b"\n")

chunks = []
for line_no in lines:
    text = raw[line_no - 1].decode("utf-8", "replace")
    chunks.append(f"{line_no}\t{text}")
OUT.write_text("\n".join(chunks), encoding="utf-8")
print("lines:", len(lines), "->", OUT)
