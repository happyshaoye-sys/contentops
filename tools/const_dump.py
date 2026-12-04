"""从已加载的 const 命名空间里收集所有字符串常量。"""


def collect(namespace):
    out = set()

    def walk(value):
        if isinstance(value, str):
            out.add(value)
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(key)
                walk(item)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                walk(item)

    for name, value in namespace.items():
        if name.startswith("__"):
            continue
        walk(value)
    return out
