"""主图兜底：默认店铺 local 找不到时，扫其它店铺目录（素材可能采在别的 shop 下）。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("contentops/buyershow.py")
text = PATH.read_text(encoding="utf-8")

old = '''    images = materials.get("images") or []
    if not images:
        return ""'''

new = '''    images = materials.get("images") or []
    if not images:
        # 默认店铺是 local，但素材可能采在别的店铺目录下：扫一遍同商品的所有店铺
        try:
            base = flow.DATA / "browser-materials"
            folders = sorted(base.iterdir()) if base.is_dir() else []
            for folder in folders:
                if not folder.is_dir() or folder.name == str(shop_id):
                    continue
                candidate = flow.load_browser_materials(str(product_id), folder.name) or {}
                if candidate.get("images"):
                    materials = candidate
                    images = candidate["images"]
                    break
        except Exception:  # noqa: BLE001
            pass
    if not images:
        return ""'''

assert old in text, "锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
