"""4.5 查重预检：帧级画面相似度 + 语义文案相似度。"""

from __future__ import annotations

import json
import subprocess
import tempfile
from contextlib import closing
from difflib import SequenceMatcher
from pathlib import Path

import imageio_ffmpeg
from PIL import Image

from . import const, db

HASH_SIDE = 8
CACHE = {}


def _ffmpeg(*args):
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        timeout=180, check=True, creationflags=flags,
    )


def probe(path: Path) -> dict:
    """读取时长与尺寸，不依赖 ffprobe。"""
    try:
        with closing(imageio_ffmpeg.read_frames(str(path))) as frames:
            meta = next(frames)
        width, height = meta["size"]
        return {
            "duration": float(meta.get("duration") or 0),
            "width": int(width),
            "height": int(height),
            "fps": float(meta.get("fps") or 0),
        }
    except (StopIteration, OSError, RuntimeError, ValueError):
        return {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0}


def _dhash(image: Image.Image) -> int:
    small = image.convert("L").resize((HASH_SIDE + 1, HASH_SIDE), Image.Resampling.BILINEAR)
    pixels = list(small.getdata())
    value = 0
    for row in range(HASH_SIDE):
        for column in range(HASH_SIDE):
            left = pixels[row * (HASH_SIDE + 1) + column]
            right = pixels[row * (HASH_SIDE + 1) + column + 1]
            value = (value << 1) | (1 if left > right else 0)
    return value


def _colors(image: Image.Image) -> list:
    palette = image.convert("RGB").resize((16, 16), Image.Resampling.BILINEAR)
    pixels = list(palette.getdata())
    totals = [0, 0, 0]
    for red, green, blue in pixels:
        totals[0] += red
        totals[1] += green
        totals[2] += blue
    count = max(1, len(pixels))
    return [round(channel / count / 255, 4) for channel in totals]


def fingerprint(path, *, frames: int = None) -> dict:
    """抽取等间隔帧，返回 dHash 与主色，用于两两比对。"""
    path = Path(path)
    frames = frames or const.DEFAULTS["dedupe_frames"]
    stat = path.stat()
    key = f"{path}|{stat.st_mtime_ns}|{stat.st_size}|{frames}"
    if key in CACHE:
        return CACHE[key]
    meta = probe(path)
    duration = meta["duration"] or 0
    samples = []
    if duration > 0:
        step = duration / (frames + 1)
        offsets = [round(step * (index + 1), 3) for index in range(frames)]
    else:
        offsets = [0]
    with tempfile.TemporaryDirectory(prefix="dedupe-") as workspace:
        for index, offset in enumerate(offsets):
            target = Path(workspace) / f"f{index}.jpg"
            try:
                _ffmpeg("-ss", f"{offset:.3f}", "-i", path, "-frames:v", 1, "-vf", "scale=160:-2", "-q:v", "4", target)
                if not target.is_file() or target.stat().st_size == 0:
                    continue
                with Image.open(target) as image:
                    samples.append({"hash": _dhash(image), "color": _colors(image)})
            except (subprocess.SubprocessError, OSError):
                continue
    result = {"meta": meta, "frames": samples}
    CACHE[key] = result
    return result


def _hamming(left: int, right: int) -> int:
    return bin(left ^ right).count("1")


DUP_HAMMING = 14     # 64 位 dHash 的重复判定距离
DUP_COLOR = 0.06     # 主色距离上限


def _duplicate(left: dict, right: dict) -> bool:
    return (_hamming(left["hash"], right["hash"]) <= DUP_HAMMING
            and sum(abs(x - y) for x, y in zip(left["color"], right["color"])) / 3 <= DUP_COLOR)


def compare(left: dict, right: dict) -> dict:
    """重复率口径：每条成片有多少帧能在对方成片中找到实质相同的帧（双向取大）。"""
    a_frames, b_frames = left.get("frames", []), right.get("frames", [])
    if not a_frames or not b_frames:
        return {"similarity": 0.0, "forward": 0.0, "backward": 0.0, "frames": 0}

    def ratio(source, target):
        hits = 0
        distance = 0
        for frame in source:
            best = min(
                (_hamming(frame["hash"], other["hash"]),
                 sum(abs(x - y) for x, y in zip(frame["color"], other["color"])) / 3)
                for other in target
            )
            distance += best[0]
            if best[0] <= DUP_HAMMING and best[1] <= DUP_COLOR:
                hits += 1
        return hits / len(source), distance / len(source)

    forward, forward_distance = ratio(a_frames, b_frames)
    backward, backward_distance = ratio(b_frames, a_frames)
    return {
        "similarity": round(max(forward, backward), 4),
        "forward": round(forward, 4),
        "backward": round(backward, 4),
        "average_distance": round((forward_distance + backward_distance) / 2, 2),
        "frames": min(len(a_frames), len(b_frames)),
    }


def text_similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return round(SequenceMatcher(None, left, right).ratio(), 4)


def store(connection, asset_id, task_id, fingerprint_data):
    meta = fingerprint_data.get("meta", {})
    connection.execute(
        "INSERT OR REPLACE INTO fingerprints VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (asset_id, task_id, json.dumps(fingerprint_data.get("frames", [])), len(fingerprint_data.get("frames", [])),
         float(meta.get("duration") or 0), int(meta.get("width") or 0), int(meta.get("height") or 0), db.now()),
    )


def load(connection, asset_id):
    row = connection.execute("SELECT frames FROM fingerprints WHERE asset_id=?", (asset_id,)).fetchone()
    if row is None:
        return None
    return {"frames": json.loads(row["frames"])}


def candidates(connection, *, shop_id, product_id, style_code, position_type, exclude_task=""):
    """同 item_id + style_code + position_type 下已存在的成片（4.5 / 4.9 口径）。"""
    rows = connection.execute(
        """SELECT a.asset_id, a.path, a.task_id, t.caption FROM assets a JOIN tasks t ON t.id=a.task_id
        WHERE a.shop_id=? AND a.product_id=? AND a.style_code=? AND t.position_type=?
          AND a.asset_type='成片' AND a.task_id<>? AND a.path<>''""",
        (shop_id, product_id, style_code, position_type, exclude_task),
    ).fetchall()
    return [dict(row) for row in rows]


def precheck(connection, *, task, asset_id, video_path, caption="", settings=None):
    """执行查重预检并落库，返回 (result, score, detail)。"""
    settings = settings or db.all_settings(connection)
    warn = float(settings.get("dedupe_warn", 0.5))
    block = float(settings.get("dedupe_block", 0.8))
    mine = fingerprint(video_path, frames=int(settings.get("dedupe_frames", 6)))
    store(connection, asset_id, task["id"], mine)
    worst = {"similarity": 0.0}
    worst_asset = ""
    worst_task = ""
    compared = 0
    for candidate in candidates(
        connection, shop_id=task["shop_id"], product_id=task["product_id"],
        style_code=task["style_code"], position_type=task["position_type"], exclude_task=task["id"],
    ):
        path = Path(candidate["path"])
        if not path.is_file():
            continue
        other = load(connection, candidate["asset_id"])
        if other is None:
            other = fingerprint(path, frames=int(settings.get("dedupe_frames", 6)))
            store(connection, candidate["asset_id"], candidate["task_id"], other)
        score = compare(mine, other)
        compared += 1
        if score["similarity"] > worst["similarity"]:
            worst = {**score, "caption": candidate["caption"]}
            worst_asset, worst_task = candidate["asset_id"], candidate["task_id"]

    # 主图与微详情交叉比对（4.9 跨位置复用规则）
    cross = []
    if task["position_type"] in ("main", "micro_detail"):
        other_position = "micro_detail" if task["position_type"] == "main" else "main"
        for candidate in candidates(
            connection, shop_id=task["shop_id"], product_id=task["product_id"],
            style_code=task["style_code"], position_type=other_position, exclude_task=task["id"],
        ):
            path = Path(candidate["path"])
            if not path.is_file():
                continue
            other = load(connection, candidate["asset_id"]) or fingerprint(path)
            score = compare(mine, other)
            if score["similarity"] > worst["similarity"]:
                worst = {**score, "caption": candidate["caption"]}
                worst_asset, worst_task = candidate["asset_id"], candidate["task_id"]
            cross.append({"asset_id": candidate["asset_id"], "similarity": score["similarity"]})

    caption_score = text_similarity(caption, worst.get("caption", "")) if caption else 0.0
    similarity = max(float(worst.get("similarity", 0.0)), caption_score * 0.6)
    if similarity >= block:
        result = "block"
    elif similarity >= warn:
        result = "warn"
    else:
        result = "pass"
    detail = {
        "compared": compared,
        "worst_task": worst_task,
        "worst_asset": worst_asset,
        "frame_similarity": float(worst.get("similarity", 0.0)),
        "caption_similarity": caption_score,
        "cross_position": cross,
        "warn": warn,
        "block": block,
        "reasons": [],
    }
    if result == "block":
        detail["reasons"].append("画面与同主键成片重复率超过拦截阈值" if float(worst.get("similarity", 0.0)) >= block
                                 else "文案与同主键成片重复")
    connection.execute(
        """INSERT INTO checks VALUES (?, ?, ?, 'frame+text', ?, ?, ?, ?, ?, ?)""",
        (__import__("uuid").uuid4().hex, asset_id, task["id"], similarity,
         block, result, worst_asset, json.dumps(detail, ensure_ascii=False), db.now()),
    )
    return result, similarity, detail
