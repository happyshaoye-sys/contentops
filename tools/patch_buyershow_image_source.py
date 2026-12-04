"""主图来源自动化：create_run 时未给 image，就从已采集的素材库
（data/browser-materials/<shop>/<product>/manifest.json）里取第一张主图。

同时放宽前端：商品行可以只填商品 ID。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("contentops/buyershow.py")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")


# ① 解析主图
sub('''def _origin_token(connection):''',
    '''def resolve_main_image(product_id, shop_id):
    """没手工给主图时，从已采集的素材库里取第一张（返回本地路径或原始 URL）。"""
    try:
        import workflow as flow  # 延迟导入，避免与 engine 循环依赖
    except Exception:  # noqa: BLE001
        return ""
    try:
        materials = flow.load_browser_materials(str(product_id), str(shop_id)) or {}
    except Exception:  # noqa: BLE001
        return ""
    images = materials.get("images") or []
    if not images:
        return ""
    first = images[0]
    references = materials.get("browser_references") or {}
    return str(references.get(str(first)) or first)


def _origin_token(connection):''', "resolve_main_image")

# ② create_run 里用它
sub('''        try:
            if not image:
                raise client.PlatformError("没有主图（image 为空）", code="NO_IMAGE")
            key = client.upload_image(origin, token, image)''',
    '''        used_image = image
        if not used_image:
            used_image = resolve_main_image(product_id, shop_id)
        try:
            if not used_image:
                raise client.PlatformError(
                    "没有主图：既没手工给，素材库里也没采到（先跑一次「采集商品素材」）",
                    code="NO_IMAGE")
            key = client.upload_image(origin, token, used_image)''', "用自动解析的主图")

sub('''        uploaded.append({"product_id": product_id, "input_oss_key": key, "error": row_error})''',
    '''        uploaded.append({"product_id": product_id, "input_oss_key": key, "error": row_error,
                         "image": str(used_image)[:80]})''', "回执带主图来源")

PATH.write_text(text, encoding="utf-8")
print("done")
