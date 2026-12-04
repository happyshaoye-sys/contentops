"""把修好的 const.py 与 __pycache__ 里的原始模块命名空间逐项比对。"""

import marshal
import pathlib

PYC = pathlib.Path("contentops/__pycache__/const.cpython-314.pyc")
SOURCE = pathlib.Path("contentops/const.py")

original = {}
code = marshal.loads(PYC.read_bytes()[16:])
exec(code, original)  # noqa: S102 - 只用于取原始常量

current = {}
text = SOURCE.read_text(encoding="utf-8")
exec(compile(text, str(SOURCE), "exec"), current)  # noqa: S102
print("compiled ok")

skip = {"__builtins__", "__name__", "__doc__", "__file__", "__package__", "__loader__", "__spec__"}
diff = 0
for name in sorted(set(original) | set(current)):
    if name in skip:
        continue
    if name not in current:
        print("缺少:", name)
        diff += 1
        continue
    if name not in original:
        print("多出:", name)
        diff += 1
        continue
    if original[name] != current[name]:
        diff += 1
        print(f"不一致: {name}")
        old, new = original[name], current[name]
        if isinstance(old, dict) and isinstance(new, dict):
            for key in set(old) | set(new):
                if old.get(key) != new.get(key):
                    print(f"   [{key}] 原={old.get(key)!r}")
                    print(f"   [{key}] 现={new.get(key)!r}")
        elif isinstance(old, (list, tuple)) and isinstance(new, (list, tuple)):
            for index, (left, right) in enumerate(zip(old, new)):
                if left != right:
                    print(f"   #{index} 原={left!r}")
                    print(f"   #{index} 现={right!r}")
        else:
            print("   原=", repr(old)[:300])
            print("   现=", repr(new)[:300])
print("差异项:", diff)
print("模块 docstring 现=", repr(current.get("__doc__")))
