import pathlib

import recover_const as rc

data = bytearray(pathlib.Path("contentops/const.corrupt.bak").read_bytes())
strings = rc.pyc_strings()
index = 7363
print("prefix bytes", data[index - 4:index + 2].hex())
cands = rc.candidates(data, index)
print("n cands", len(cands), "有无比", any(c == "无" for _t, c in cands))
start = data.rfind(b"\n", 0, index) + 1
end = data.find(b"\n", index)
before = bytes(data[start:index - 2]).decode("utf-8", "replace")
after = bytes(data[index + 1:end]).decode("utf-8", "replace")
print("len before", len(before), repr(before))
text = before + "无" + after
print("text", repr(text))
pos = len(before)
left = text.rfind('"', 0, pos)
right = text.find('"', pos + 1)
print("left", left, "right", right)
literal = text[left + 1:right]
print("literal", repr(literal), "in strings", literal in strings)
print("chars of strings with len1", [hex(ord(s)) for s in strings if len(s) == 1])
