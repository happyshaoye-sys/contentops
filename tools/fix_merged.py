import pathlib

SOURCE = pathlib.Path("contentops/const.py")
lines = SOURCE.read_text(encoding="utf-8").split("\n")
target = lines[69]
assert target.startswith("# 需要产出视频素材的模块"), target
lines[69] = (
    "# 需要产出视频素材的模块（走生成管线）；商机发现是批量提报，不产出素材\n"
    'MATERIAL_MODULES = ("soutui", "content", "follow")'
)
SOURCE.write_text("\n".join(lines), encoding="utf-8")
print("fixed L70")
