"""修超时判定：`updated_at` 每次轮询都会刷新，导致 20 分钟超时永远不触发。

新增 submitted_at（建单时间），超时按它算。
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


sub("""    for name in ("space_keyword", "space_rpa", "space_state"):""",
    """    for name in ("space_keyword", "space_rpa", "space_state", "submitted_at"):""",
    "补 submitted_at 列")

sub("""        "UPDATE buyershow_posts SET task_id=?, status='submitted', next_at=?, updated_at=?,"
        " title=?, body=?, topics=? WHERE run_id=? AND product_id=? AND idx=?",
        (order["task_id"], (datetime.now(timezone.utc) + timedelta(seconds=POLL_INTERVAL)).isoformat(),
         _now(), str(copy_item.get("title") or "")[:60], str(copy_item.get("body") or "")[:1000],""",
    """        "UPDATE buyershow_posts SET task_id=?, status='submitted', next_at=?, updated_at=?,"
        " submitted_at=COALESCE(NULLIF(submitted_at,''), ?),"
        " title=?, body=?, topics=? WHERE run_id=? AND product_id=? AND idx=?",
        (order["task_id"], (datetime.now(timezone.utc) + timedelta(seconds=POLL_INTERVAL)).isoformat(),
         _now(), _now(),
         str(copy_item.get("title") or "")[:60], str(copy_item.get("body") or "")[:1000],""",
    "建单时记 submitted_at")

sub("""    if result["status"] == "running":
        waited = datetime.now(timezone.utc) - _ts(post["updated_at"])""",
    """    if result["status"] == "running":
        # 按「建单时间」算超时：updated_at 每轮都刷新，拿它算永远不到期
        started = _ts(post.get("submitted_at") or post.get("created_at"))
        waited = datetime.now(timezone.utc) - started""",
    "超时改用 submitted_at")

PATH.write_text(text, encoding="utf-8")
print("done")
