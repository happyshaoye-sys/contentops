import pathlib

raw = pathlib.Path("product-page-extension/manifest.json").read_bytes()
print("bytes:", len(raw))
print(raw.decode("utf-8", "replace"))
print("---- corrupt positions ----")
for index, byte in enumerate(raw):
    if byte != 0x3F or index < 2:
        continue
    if not (0x80 <= raw[index - 1] <= 0xBF):
        continue
    if not (0xE0 <= raw[index - 2] <= 0xEF):
        continue
    line_no = raw[:index].count(b"\n") + 1
    print(index, "line", line_no, raw[max(0, index - 12):index + 6].decode("utf-8", "replace"))
