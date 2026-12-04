"""恢复被 Windows PowerShell 5.1 按 CP936 写坏的 const.py。

损坏机理：Get-Content -Raw 用 CP936 解 UTF-8 字节，合法的双字节对可逆；
CJK 连续字串末尾那个字符的第三个字节（0x80..0xBF）落单，被替换成 '?'。
所以每个坏字节都等于某个 3 字节 UTF-8 字符的第三字节。

修复手段：按前两字节枚举候选字，用 __pycache__ 里原始字符串常量约束
（要求命中的常量必须「跨过」被修复的位置，才不算误命中）。
剩下的（多为注释）输出到 tools/_const_left.txt 人工定。
"""

import marshal
import pathlib

PYC = pathlib.Path("contentops/__pycache__/const.cpython-314.pyc")
SOURCE = pathlib.Path("contentops/const.corrupt.bak")
TARGET = pathlib.Path("contentops/const.py")
LEFT = pathlib.Path("tools/_const_left.txt")
FIXED = pathlib.Path("tools/_const_fixed.txt")


def walk(code, out):
    for const in code.co_consts:
        if isinstance(const, str):
            out.add(const)
        elif isinstance(const, (tuple, list)):
            for item in const:
                if isinstance(item, str):
                    out.add(item)
                elif isinstance(item, (tuple, list)):
                    for sub in item:
                        if isinstance(sub, str):
                            out.add(sub)
        elif hasattr(const, "co_consts"):
            walk(const, out)


def pyc_strings():
    code = marshal.loads(PYC.read_bytes()[16:])
    out = set()
    walk(code, out)
    return {s for s in out if s}


def corrupt_positions(data):
    out = []
    for index, byte in enumerate(data):
        if byte != 0x3F or index < 2:
            continue
        if not (0x80 <= data[index - 1] <= 0xBF):
            continue
        if not (0xE0 <= data[index - 2] <= 0xEF):
            continue
        out.append(index)
    return out


def candidates(data, index):
    out = []
    for trail in range(0x80, 0xC0):
        try:
            char = (data[index - 2:index] + bytes([trail])).decode("utf-8")
        except UnicodeDecodeError:
            continue
        out.append((trail, char))
    return out


def covers(text, pos, strings):
    """有常量跨过 pos 这个字符，才算这个候选被原文印证。

    两条证据：1) pos 落在某个字符串字面量里，且整段字面量就在 pyc 常量表里（单字标签也能认）；
    2) pos 落在某个长度 >=2 的常量的跨度内。
    """
    hit = []
    left = text.rfind('"', 0, pos)
    right = text.find('"', pos + 1)
    if left >= 0 and right > pos:
        literal = text[left + 1:right]
        if literal in strings:
            hit.append(literal)
    for item in strings:
        if len(item) < 2:
            continue
        start = text.find(item)
        while start >= 0:
            if start <= pos < start + len(item):
                hit.append(item)
                break
            start = text.find(item, start + 1)
    return hit


def main():
    strings = pyc_strings()
    data = bytearray(SOURCE.read_bytes())
    positions = corrupt_positions(data)
    print("corrupt positions:", len(positions), "pyc strings:", len(strings))

    resolved = {}
    fixed_log = []
    for _round in range(8):
        progressed = 0
        for index in positions:
            if index in resolved:
                continue
            start = data.rfind(b"\n", 0, index) + 1
            end = data.find(b"\n", index)
            end = len(data) if end < 0 else end
            # 前两字节是待恢复字符自己的前两字节，不能算进上文
            before = bytes(data[start:index - 2]).decode("utf-8", "replace")
            after = bytes(data[index + 1:end]).decode("utf-8", "replace")
            hits = []
            for trail, char in candidates(data, index):
                text = before + char + after
                found = covers(text, len(before), strings)
                if found:
                    hits.append((trail, char, found[0]))
            if len(hits) == 1:
                trail, char, evidence = hits[0]
                resolved[index] = trail
                data[index] = trail
                progressed += 1
                line_no = data[:index].count(b"\n") + 1
                fixed_log.append(f"{line_no}\t{char}\t{evidence}")
        print(f"round {_round}: +{progressed} (total {len(resolved)})")
        if not progressed:
            break

    TARGET.write_bytes(bytes(data))
    FIXED.write_text("\n".join(fixed_log), encoding="utf-8")

    report = []
    for index in positions:
        if index in resolved:
            continue
        start = data.rfind(b"\n", 0, index) + 1
        end = data.find(b"\n", index)
        end = len(data) if end < 0 else end
        line_no = data[:index].count(b"\n") + 1
        before = bytes(data[max(start, index - 16):index]).decode("utf-8", "replace")
        after = bytes(data[index + 1:min(end, index + 16)]).decode("utf-8", "replace")
        cands = "".join(ch for _t, ch in candidates(data, index))
        report.append(f"L{line_no}\t{index}\t…{before}◇{after}…\t{cands}")
    LEFT.write_text("\n".join(report), encoding="utf-8")
    print("resolved:", len(resolved), "remaining:", len(report))


if __name__ == "__main__":
    main()
