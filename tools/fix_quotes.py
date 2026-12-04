"""贪心补引号：每遇到一个开引号，就在 const 常量表里找最长的原文匹配，缺收尾引号就补上。

能处理一行里被吃掉好几个引号的情况（例如 READINESS_GUIDE 里 ("A, "B, "C), 这种）。
"""

import marshal
import pathlib

SOURCE = pathlib.Path("contentops/const.py")
PYC = pathlib.Path("contentops/__pycache__/const.cpython-314.pyc")

from const_dump import collect  # noqa: E402

original = {}
exec(marshal.loads(PYC.read_bytes()[16:]), original)  # noqa: S102
KNOWN = {item for item in collect(original) if len(item) >= 2}


def repair(line: str) -> tuple[str, int]:
    out = []
    index = 0
    added = 0
    while True:
        quote = line.find('"', index)
        if quote < 0:
            out.append(line[index:])
            break
        out.append(line[index:quote + 1])
        rest = line[quote + 1:]
        best = ""
        for candidate in KNOWN:
            if rest.startswith(candidate) and len(candidate) > len(best):
                best = candidate
        if not best:
            index = quote + 1
            continue
        end = quote + 1 + len(best)
        out.append(best)
        if line[end:end + 1] != '"':
            out.append('"')
            added += 1
        index = end
    return "".join(out), added


def main():
    lines = SOURCE.read_text(encoding="utf-8").split("\n")
    changed = 0
    for position, line in enumerate(lines):
        repaired, added = repair(line)
        if added:
            lines[position] = repaired
            changed += 1
            print(f"L{position + 1} 补 {added} 个引号: {repaired}")
    SOURCE.write_text("\n".join(lines), encoding="utf-8")
    print("修好行数:", changed)


if __name__ == "__main__":
    main()
