"""按定义顺序导出 __pycache__ 里的字符串常量，供校对 const.py 里的文案。"""

import marshal
import pathlib

code = marshal.loads(pathlib.Path("contentops/__pycache__/const.cpython-314.pyc").read_bytes()[16:])
rows = []


def walk(c, path="module"):
    for index, const in enumerate(c.co_consts):
        where = f"{path}#{index}"
        if isinstance(const, str):
            rows.append(f"{where}\t{const}")
        elif isinstance(const, (tuple, list)):
            for sub_index, item in enumerate(const):
                if isinstance(item, str):
                    rows.append(f"{where}[{sub_index}]\t{item}")
                elif isinstance(item, (tuple, list)):
                    inner = " / ".join(x for x in item if isinstance(x, str))
                    rest = [x for x in item if not isinstance(x, str)]
                    rows.append(f"{where}[{sub_index}]\t{inner}\t{rest}")
        elif hasattr(const, "co_consts"):
            walk(const, f"{where}<{getattr(const, 'co_name', '?')}>")


walk(code)
pathlib.Path("tools/_pyc_strings.txt").write_text("\n".join(rows), encoding="utf-8")
print("rows:", len(rows))
