import pathlib

SOURCE = pathlib.Path("contentops/const.py")
lines = SOURCE.read_text(encoding="utf-8").split("\n")
bad = []
for index, line in enumerate(lines, 1):
    stripped = line.replace('"""', "")
    if stripped.count('"') % 2 == 1:
        bad.append((index, line))
print("odd-quote lines:", len(bad))
for index, line in bad:
    print(f"{index}\t{line}")
