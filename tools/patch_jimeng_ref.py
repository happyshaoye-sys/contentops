"""即梦的参考图用「素材库主图」（本地文件或公网 URL），不用后端 OSS key。"""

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


sub("""    run_id, product_id, idx = run["run_id"], item_row["product_id"], int(post["idx"])
    connection.execute(
        "UPDATE buyershow_posts SET status='generating', submitted_at=?, updated_at=?, next_at=?\"""",
    """    run_id, product_id, idx = run["run_id"], item_row["product_id"], int(post["idx"])
    # 即梦要「本地文件或公网 URL」：优先用素材库主图，退一步用后端图床直链
    ref_source = resolve_main_image(product_id, str(run.get("shop_id") or ""))
    if not ref_source:
        fallback_origin, _fallback_token = _origin_token(connection)
        ref_source = client.image_url(fallback_origin, item_row["input_oss_key"])
    connection.execute(
        "UPDATE buyershow_posts SET status='generating', submitted_at=?, updated_at=?, next_at=?\"""",
    "解析参考图")

sub("""            with database.connect() as own:
                _run_jimeng_post(own, run_id, product_id, idx, item_row["input_oss_key"])""",
    """            with database.connect() as own:
                _run_jimeng_post(own, run_id, product_id, idx, ref_source)""",
    "传参考图给线程")

PATH.write_text(text, encoding="utf-8")
print("done")
