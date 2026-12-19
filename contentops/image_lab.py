# -*- coding: utf-8 -*-
"""生图实验台：新「买家秀」模块的第一版，只解决一个问题——**脸是从哪来的**。

为什么单独一个模块：
    现有「买家秀」页其实是整条「批量出 4 张套图 + 文案 + 发布」的生产链
    （素材大师规划场景 → 即梦出图 → 审核 → 搜推/光合/主图视频）。要试「中模脸」
    就得反复换参考图策略，改在生产链里风险太大。所以这里另起一套表、另起 worker、
    另起页面，怎么折腾都不碰现有链路（`buyershow.py` 一行不改）。

已经查清的事实（2026-12-04）：
    prompt 里 **24/24 篇都写了** `Chinese woman` / `East Asian woman`，出图还是外模脸 →
    说明文字锚点在 i2i 里被参考图压过去了。所以实验变量必须是**参考图**，不是提示词。

四个策略（同商品、同场景、同 prompt，只有参考图不同）：
    face     对照组：用主图（`image_clean.pick_cleanest` 挑最干净那张）做 i2i
    noface   用一张「没有人物」的图（平铺 / 背面 / 局部 / 衣架）做 i2i
    twostep  先把主图「去人留衣」→ 再用产物做 i2i（两次即梦，积分翻倍）
    t2i      纯文生图，完全不给参考图（直接回答「文字能不能决定脸」）
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.request
from pathlib import Path
from uuid import uuid4

from . import db, image_clean, jimeng_image, scene_planner

STRATEGIES = ("face", "noface", "twostep", "t2i")
# 「策略」只有一个含义：**拿哪张图当参考图**。别的（场景、文案、商品锁定、脸处理）四档完全一样。
STRATEGY_LABEL = {
    "face": "标准出图（推荐）",
    "noface": "指定一张参考图",
    "twostep": "先做白底图再出图",
    "t2i": "不给参考图（仅诊断）",
}

# 脸怎么处理（运营 2026-12-06 提的两种方案）：
#   ① 拍摄角度：不露脸 —— 无头风（裁到下巴以下）/ 侧背影 / 手机挡脸
#   ② 遮挡：戴口罩 / 贴一个可爱的卡通贴纸
FACE_MODES = ("face", "nohead", "mask", "sticker", "doodle")
FACE_MODE_LABEL = {
    "face": "露脸（中模脸）",
    "nohead": "无头风（画面里完全不出现头部）",
    "mask": "戴口罩",
    "sticker": "卡通贴纸整张遮脸",
    "doodle": "涂鸦风（脸部浅色画笔涂掉）",
}
FACE_MODE_PROMPT = {
    "face": "",
    "nohead": ("Casual smartphone try-on photo of a real person wearing the exact reference garment. "
               "The top edge of the photo cuts across the neck just below the chin, so the face is above the frame. "
               "A short section of natural skin is visible above the collar, and the neck continues through the top edge. "
               "The camera is at chest height, angled slightly toward the front of the wearer. "
               "Show the entire garment down to its hem, with the collar and front details clearly visible. "
               "Any hair that reaches the shoulders is swept behind them."),
    "mask": ("She wears a simple light-coloured cloth face mask covering nose and mouth, only the eyes are visible.\n"
             "人物戴着浅色布口罩，遮住口鼻，只看到眼睛。"),
    # 整张贴纸盖脸：第一版只说「脸被贴纸挡住」，模型给的是腮红小贴纸（2026-12-06 实测），
    # 所以这里明确「从额头到下巴整张脸盖住」。
    "sticker": ("Her WHOLE face is completely covered by one large cute cartoon sticker (kawaii style), "
                "covering from forehead to chin edge to edge — no eyes, nose or mouth visible at all. "
                "The sticker is flat and clearly pasted on top of the photo, the way real buyers hide their face.\n"
                "整张脸被一个大型可爱卡通贴纸完全遮住：从额头到下巴盖满，完全看不到眼睛、鼻子、嘴巴；"
                "贴纸是平面的、明显是后期贴上去的，就像真实买家遮脸打码那样。"),
    # 涂鸦风：真实买家最常见的打码方式是拿手机相册的画笔随手把脸涂掉。
    # 注意底色要浅（浅驼/暖米色）：红色马克笔太抢眼，会让人一眼盯着脸看（2026-12-06 运营要求）。
    # 2026-12-06 第二版（实测第一版 8 张里 5 张露眼）：第一版写的是「a few quick, loose strokes」，
    # 模型照字面给 1–3 条细线压在眼线上，眼睛从线的上/下露出来。所以这一版把
    #   ① 涂抹范围写死（发际线→下巴、左耳→右耳，一整块连续叠涂）
    #   ② 明确禁止「一条细线压在眼睛上」「只划两三道」
    #   ③ 颜色从 off-white 改成暖米色 #E3D5BE（比肤色深一档，不然在暖光里和皮肤糊成一片）
    # 涂鸦风（回退版，2026-12-06 运营确认「这种也行」）：
    # 这是最早那版——「随手划几道、略透明」，实测出图能保住场景/动作/光，
    # 涂抹范围由模型自己决定。后面 v2/v3 把范围写死反而把人挤没了，已放弃。
    # 已知代价：约一半的图会涂不全（露眼/露嘴），需要人工挑图。
    # 想换成「代码盖脸」请改 `_generate_post` 里的开关，提示词这一档留空即可。
    "doodle": ("Her whole face is scribbled out with a few quick, loose strokes of a pale marker "
               "(off-white / light beige), the way a buyer scrawls over her own face in a phone photo "
               "editor. The strokes are visible and slightly translucent, covering eyes, nose and mouth "
               "completely with messy edges. Not red, not a neat sticker, not a blur or mosaic.\n"
               "整张脸用浅色画笔（米白/浅米色）随手涂掉，像买家在手机相册里用涂鸦笔草草划几道；"
               "笔触看得见、略透明、边缘不整齐，眼睛鼻子嘴巴全部盖住；"
               "不要红色马克笔、不要卡通贴纸、不要马赛克或高斯模糊。"),
}

# 涂鸦档是否在出图后用代码再盖一层脸（contentops/face_cover.py）。
# 默认 False：2026-12-06 运营确认「提示词版」够用；代码盖脸因人脸检测不稳
# （纹理背景上会报出整张图大的假框，把画面盖满）暂时下线。
# 想重新启用就改成 True，并把 FACE_MODE_PROMPT["doodle"] 置空。
DOODLE_POST_COVER = False

# 每篇的「拍摄介质」，和 buyershow.LOOKS 同一套口径（实验要和现网可比）
LOOKS = (
    "手机随手拍，轻微噪点，不是棚拍",
    "胶片质感，颗粒感明显，轻微漏光",
    "生活抓拍，抓拍感强，允许轻微手抖",
    "干净的数码直出，锐度高，色彩克制",
    "前置摄像头自拍的轻微广角畸变",
    "旧手机拍的，肤色略暖，暗部有噪点",
)

# 所有策略共用同一段后缀：这里必须**一模一样**，否则对照组就不可比了。
# 上一版产线里这段人种描述是素材大师写进 `en` 的（"a young East Asian woman"），
# 实验台不走素材大师，所以在后缀里补回去，保证和现网同一个条件。
# 2026-12-06：年龄不能写数字（"22-28 year old"）——实测会漏进 T 恤印花，变成衣服上印着
# "22-28" 的字样（和「画面里不要出现任何文字」冲突），所以改成「二十多岁」的说法。
FACE_ANCHOR = (
    "The wearer is an East Asian (Chinese) woman in her mid twenties, natural warm skin tone, "
    "oval face, black hair, light everyday makeup, looks like a real customer rather than a model."
    " 画面人物是二十多岁的中国女性，东亚面孔、自然偏暖肤色、黑色头发、淡妆，"
    "像真实买家而不是模特。"
)
NEGATIVE = (
    "画面中不要出现任何文字、字母、品牌字样、logo、价格、折扣标签、促销贴纸、横幅、水印、二维码；"
    "参考图里的促销信息一律不要画进结果，只还原商品本身的款式、颜色、面料和工艺细节。"
)

# 商品锁定段：买家秀反馈「生出来的完全是别的衣服」，根因之一是提示词里对商品只有
# 「一件毛衣」这种粗描述，模型只能自由发挥。这里把商品特征**显式写进提示词**并要求
# 与参考图逐项一致；特征来源见 `product_features()`。
PRODUCT_LOCK_TEMPLATE = (
    "The garment must be exactly this item — {features}. "
    "Keep the colour, the print/pattern and its exact placement, the silhouette, "
    "the trims, seams, buttons and cuffs identical to the reference. "
    "Do not redesign, recolour, restyle or move any detail; do not invent new patterns or logos.\n"
    "衣服必须就是这件：{features_zh}。颜色、图案及其位置、版型、门襟/袖口/下摆等细节都要和参考图一致；"
    "不要改款、不要改色、不要换图案、不要挪动细节位置、不要自己加 logo 或花纹。"
)

# 无袖品类的「内搭」约束（2026-12-07 运营反馈：马甲生图出来光着膀子，很怪）。
# 原因：白底平铺图里**只有马甲**，模型不知道该在里面配什么，于是直接画在皮肤上。
# 有袖子的品类不需要这条，所以只在品类命中下面这些词时才追加。
SLEEVELESS_WORDS = ("马甲", "背心", "吊带", "坎肩", "抹胸")
INNER_LAYER = (
    "She is layering: under the vest she wears a plain light-coloured long-sleeve top, "
    "so her shoulders and arms are fully covered by the inner top. The vest is worn OVER a top, "
    "not directly on bare skin — no bare arms, no bare shoulders.\n"
    "这是叠穿：马甲里面穿着一件素色浅色长袖内搭，肩膀和手臂都被内搭盖住；"
    "马甲是套在内搭外面的，不是直接穿在皮肤上——不要出现裸露的手臂和肩膀。"
)


def _inner_hint(title: str) -> str:
    """无袖品类返回内搭约束，其它品类返回空串（别给连衣裙/外套硬塞内搭）。"""
    profile = scene_planner.profile_from_title(str(title or ""))
    category = str(profile.get("category_zh") or "")
    return INNER_LAYER if any(word in category for word in SLEEVELESS_WORDS) else ""

# 取景固定在下巴以下。保留场景和能在画框内看清的动作。
_PERSON_CLAUSE = re.compile(r",\s*a Chinese woman with[^.]*\.", re.IGNORECASE)
_CAMERA_CLAUSE = re.compile(
    r"(?:^|\s+)A\s+[^.!?]+?\s+captures\s+the\s+[^.!?]+?\s+she is wearing\.\s*$", re.IGNORECASE)
_NOHEAD_ACTIONS = {
    "reaches up to touch her hat": "rests one hand by their hip",
    "looks down to answer a text": "holds a phone at waist height",
    "tucks a strand of hair behind one ear": "smooths one sleeve at wrist height",
    "walks on while glancing back": "takes a relaxed step forward",
    "crouches to tie a shoelace": "stands with their weight on one foot",
    "stretches and turns around": "rests one hand on their hip",
    "looks back over one shoulder": "turns their torso slightly toward the camera",
    "drapes the jacket over one arm": "rests one hand by their hip",
    "sits on the windowsill scrolling her phone": "sits on the windowsill with a phone held near their lap",
    "tidies the coat on the rack": "stands casually near the clothes rack",
}


def _nohead_scene(text: str, action: str) -> str:
    """移除旧的人物外貌与机位，保留地点、光线和可见的身体动作。"""
    scene = _CAMERA_CLAUSE.sub("", text)
    scene = _PERSON_CLAUSE.sub(".", scene).strip()
    pose = _NOHEAD_ACTIONS.get(action, action) or "stands naturally with one arm relaxed at their side"
    return f"{scene} The wearer {pose}.".strip()


# 第一步「去人留衣」的提示词：把模特从图里去掉，只留服装
STRIP_PROMPT = (
    "Remove the person from this product photo completely. Keep only the garment itself: "
    "same color, same fabric texture, same pattern, same trims and details, same silhouette. "
    "Output a clean e-commerce still-life shot of this exact item laid flat on a plain light grey background, "
    "no person, no hands, no face, no skin, no text overlay, no watermark, no price tag.\n"
    "把参考图里的人完全去掉，只保留这件衣服：颜色、面料、花纹、工艺细节、版型都不能变；"
    "输出平铺在纯浅灰背景上的干净商品图，不要出现人、手、脸、皮肤、文字、水印、价签。"
)


def _now() -> str:
    return db.now()


# 买家秀在即梦里**自己一个画布**出图（运营 2026-12-06 建的 `Image test`），
# 生图中心继续用当前画布，两边的节点/产物/积分记录彻底分开。
LAB_PROJECT_NAME = "Image test"


def lab_project_id(connection=None) -> str:
    """买家秀专用即梦画布 ID：设置 `lab_jimeng_project` 优先，否则按画布名去找并缓存。

    找不到就返回空串，调用方会退回「当前画布」（不阻断出图）。
    """
    cached = ""
    if connection is not None:
        cached = str(db.get_setting(connection, "lab_jimeng_project", "") or "").strip()
    if cached:
        return cached
    try:
        project = jimeng_image.project_by_name(LAB_PROJECT_NAME)
    except Exception:  # noqa: BLE001
        project = ""
    if project and connection is not None:
        try:
            db.set_setting(connection, "lab_jimeng_project", project)
        except Exception:  # noqa: BLE001
            pass
    return project


def canvas_info() -> dict:
    """给页面显示：买家秀用的画布名/ID，以及是否成功解析。"""
    try:
        rows = jimeng_image.list_projects()
    except Exception:  # noqa: BLE001
        return {"name": LAB_PROJECT_NAME, "project_id": "", "found": False, "error": "取不到画布列表"}
    wanted = LAB_PROJECT_NAME.strip().lower()
    for row in rows:
        if row["name"].strip().lower() == wanted:
            return {"name": row["name"], "project_id": row["project_id"], "found": True}
    return {"name": LAB_PROJECT_NAME, "project_id": "", "found": False,
            "error": f"账号里没有叫「{LAB_PROJECT_NAME}」的画布",
            "projects": [row["name"] for row in rows]}


def ensure_tables(connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS image_lab_runs (
            run_id TEXT PRIMARY KEY,
            shop_id TEXT,
            product_id TEXT,
            strategy TEXT,
            count INTEGER,
            ref_kind TEXT,
            ref_source TEXT,
            ref_note TEXT,
            title TEXT,
            status TEXT,
            error TEXT,
            points INTEGER DEFAULT 0,
            scenes TEXT,
            archive_dir TEXT DEFAULT '',
            face_mode TEXT DEFAULT 'face',
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS image_lab_posts (
            run_id TEXT,
            idx INTEGER,
            status TEXT,
            image_prompt TEXT,
            intermediate TEXT,
            image_keys TEXT,
            error TEXT,
            points INTEGER DEFAULT 0,
            created_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (run_id, idx)
        );
        CREATE INDEX IF NOT EXISTS idx_image_lab_runs_product
            ON image_lab_runs(product_id, created_at);
        """
    )
    connection.commit()
    # 老库补列（CREATE TABLE IF NOT EXISTS 不会给已存在的表加字段）
    columns = {row[1] for row in connection.execute("PRAGMA table_info(image_lab_runs)")}
    if "archive_dir" not in columns:
        connection.execute("ALTER TABLE image_lab_runs ADD COLUMN archive_dir TEXT DEFAULT ''")
        connection.commit()
    if "face_mode" not in columns:
        connection.execute("ALTER TABLE image_lab_runs ADD COLUMN face_mode TEXT DEFAULT 'face'")
        connection.commit()


# --------------------------------------------------------------- 参考图候选
def refs_for_product(product_id: str, shop_id: str = "") -> list[dict]:
    """列出这个商品已采集的主图（给页面做「选哪张当参考图」）。

    文件是 sha256 命名的无扩展名文件，缩略图走 `/api/materials/local/thumb`。
    """
    root = db.DATA / "browser-materials"
    product_id = str(product_id or "").strip()
    if not product_id or not root.is_dir():
        return []
    folders = []
    if shop_id:
        folders.append(root / str(shop_id))
    folders += [item for item in sorted(root.iterdir()) if item.is_dir() and item.name != str(shop_id)]
    for folder in folders:
        manifest = folder / product_id / "manifest.json"
        if not manifest.is_file():
            continue
        try:
            saved = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = []
        for asset in saved.get("assets") or []:
            if str(asset.get("asset_type") or "") != "商品主图":
                continue
            sha = str(asset.get("sha256") or "").strip()
            local = folder / product_id / sha
            rows.append({
                "sha256": sha,
                "url": str(asset.get("reference") or ""),
                "path": str(local) if sha and local.is_file() else "",
                "exists": bool(sha and local.is_file()),
            })
        return rows
    return []


def _cached_remote_reference(url: str) -> Path | None:
    """把远程兜底参考图下载到 data/tmp 缓存，交给 reference_score 过一遍。

    为什么必须过一遍：`buyershow.resolve_main_image` 返回的是商品详情页原图地址，
    完全没筛过——活动期那张往往带「双12 / 到手价 149.9」的促销横幅，图生图会照抄进成品
    （2026-12-06 实测：1047173413254 的成品底部整条促销横幅被画了出来）。
    """
    text = str(url or "").strip()
    if not text.startswith(("http://", "https://")):
        return None
    folder = Path(db.DATA) / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"remote-ref-{hashlib.sha1(text.encode('utf-8')).hexdigest()[:16]}.jpg"
    if target.is_file() and target.stat().st_size > 1024:
        return target
    try:
        request = urllib.request.Request(text, headers={
            "User-Agent": "Mozilla/5.0", "Referer": "https://item.taobao.com/"})
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = response.read()
        if len(payload) < 1024:
            return None
        target.write_bytes(payload)
        return target
    except Exception:  # noqa: BLE001
        return None


def _pick_main_reference(product_id: str, shop_id: str) -> tuple[str, str]:
    """默认参考图：**白底/平铺/正面全身优先**（`image_clean.pick_reference`）。

    以前用 `buyershow.resolve_main_image()`（按「贴图最少」挑），实测挑出来常常是
    远景/侧身的模特图，细节看不清，图生图就把衣服重画了。
    这里的打分先排除「纯品牌字样占位图」和「促销贴图太重」的图，再按白底占比/主体占比/
    画幅挑；全都不可用时才退回老逻辑。
    """
    from . import image_clean

    refs = refs_for_product(product_id, shop_id)
    local = [row["path"] for row in refs if row.get("exists")]
    picked = image_clean.pick_reference(local)
    if picked is not None:
        info = image_clean.reference_score(picked)
        note = f"主图 · {info.get('why') or '优选'}（白底 {info.get('border_white')}／主体 {info.get('subject')}）"
        if info.get("person"):
            note += (f"；⚠ 参考图里有人（皮肤 {float(info.get('skin') or 0):.0%}），"
                     f"出图会继承那张脸——想避免外模脸请改用「无头风」或换一张没人的图")
        return str(picked), note
    try:
        from . import buyershow
        legacy = buyershow.resolve_main_image(str(product_id), str(shop_id), legacy=True)
    except Exception:  # noqa: BLE001
        legacy = ""
    if legacy:
        # 远程兜底必须下载下来过一遍评分：带促销横幅的原图会把横幅画进成品
        cached = _cached_remote_reference(str(legacy))
        if cached is not None:
            info = image_clean.reference_score(cached)
            if info.get("score", -1) > 0:
                note = (f"主图（远程兜底，已下载校验：{info.get('why')}"
                        f"；白底 {info.get('border_white')}／主体 {info.get('subject')}）")
                if info.get("person"):
                    note += (f"；⚠ 参考图里有人（皮肤 {float(info.get('skin') or 0):.0%}），"
                             f"建议改用「无头风」或换一张没人的图")
                return str(cached), note
            return "", (f"没有可用的参考图：远程兜底那张不合格（{info.get('why')}）。"
                        f"请去「素材中心」重新采集，或改用「无人物参考图」策略")
        return str(legacy), "主图（远程 URL 兜底，未能下载校验）"
    for row in refs:
        if row["url"]:
            return row["url"], "主图（素材库第一张 URL）"
    return "", ""


def product_features(connection, product_id: str, title: str = "") -> tuple[str, str]:
    """取商品特征（英文/中文），给提示词的「商品锁定段」用。

    优先级：
      1. 素材大师给过的 `features`（最准：颜色+图案+细节位置，都是看图写的）；
      2. 本地按标题解析的 `features_en/features_zh`（只有品类/材质/版型，粒度粗）；
      3. 都拿不到就返回空串（锁定段只保留「与参考图一致」的要求）。
    """
    if connection is not None:
        try:
            # buyershow_items 没有 title 列（只有 product_meta / scenes / copies），别去 SELECT 它
            row = connection.execute(
                "SELECT product_meta FROM buyershow_items WHERE product_id=?"
                " ORDER BY updated_at DESC LIMIT 1", (str(product_id),)).fetchone()
            if row is not None:
                meta = json.loads(row["product_meta"] or "{}")
                features = str(meta.get("features") or "").strip()
                if features:
                    return features, _zh_features(features, title)
        except Exception:  # noqa: BLE001
            pass
    profile = scene_planner.profile_from_title(str(title or ""))
    return str(profile.get("features_en") or ""), str(profile.get("features_zh") or "")


def _zh_features(features_en: str, title: str = "") -> str:
    """把素材大师的英文特征粗译成中文锁定句：中文标题能覆盖的部分直接用标题描述。"""
    profile = scene_planner.profile_from_title(str(title or ""))
    zh = str(profile.get("features_zh") or "").strip()
    if zh and zh != "单品":
        return zh
    return str(features_en or "").strip()


# --------------------------------------------------------------- 白底平铺图缓存
def flatlay_path(product_id: str) -> Path | None:
    """缓存的两步走第一步产物（白底平铺图）：有就复用，省一次即梦积分。"""
    path = Path(db.DATA) / "output" / "image-lab" / "flatlay" / f"{str(product_id)}.jpg"
    return path if path.is_file() else None


def save_flatlay(product_id: str, source) -> str:
    """把第一步产物存成该商品的「标准白底平铺图」，以后所有策略都能直接拿它当参考。"""
    folder = Path(db.DATA) / "output" / "image-lab" / "flatlay"
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"{str(product_id)}.jpg"
    try:
        import shutil
        shutil.copy2(str(source), destination)
    except OSError:
        return ""
    return str(destination)


# --------------------------------------------------------------- 提示词
def _post_prompt(scene_en: str, scene_zh: str, look: str, features_en: str = "",
                 features_zh: str = "", face_mode: str = "face", *,
                 scene_action: str = "", inner_hint: str = "") -> str:
    base = str(scene_en or scene_zh or "").strip()
    lock = ""
    if features_en or features_zh:
        lock = "\n" + PRODUCT_LOCK_TEMPLATE.format(
            features=features_en or features_zh, features_zh=features_zh or features_en)
    mode = str(face_mode or "face")
    lead = ""
    if mode == "nohead":
        lead = FACE_MODE_PROMPT["nohead"] + "\n"
        base = _nohead_scene(str(scene_en or "").strip(), scene_action)
        face = ""
        snapshot = ""
    else:
        # doodle 档也走这里：它的提示词是空串，生成时和 face 档一模一样（脸另行处理）
        face = " " + FACE_ANCHOR + ((" " + FACE_MODE_PROMPT[mode]) if FACE_MODE_PROMPT.get(mode) else "")
        snapshot = "\n\nRealistic casual snapshot of this exact product. 真人穿着，镜子自拍/半身为主，生活化光."
    return (lead
            + base
            + snapshot
            + face
            + f" Look: {look}."
            + " Not a studio render, no text overlay, no watermark."
            + lock
            + (("\n" + inner_hint) if inner_hint else "")
            + "\n" + NEGATIVE)


_OUTERWEAR_TITLE = re.compile(r"羽绒|棉服|大衣|外套|加厚|羊羔绒|毛呢|风衣|冲锋衣")


def _allows_outerwear(title: str) -> bool:
    """商品本身是不是外套 —— 只有外套才允许「当季生活痕迹」把外套/围巾套在人物身上。

    实验台经常拿不到标题（页面不填，库里也只存了款号），所以默认按「不是外套」处理：
    宁可少一条季节痕迹，也不要给一件短袖 T 恤裹上羽绒服+羊毛围巾（2026-12-06 实测）。
    """
    return bool(_OUTERWEAR_TITLE.search(str(title or "")))


def _plan_scenes(product_id: str, title: str, count: int, salt: str = "",
                 face_mode: str = "face") -> list[dict]:
    """本地规划场景（不走素材大师）：同一批策略共用同一批场景，对比才干净。

    salt 每次开跑都不同（run 里带了随机串），所以**同一个商品反复跑得到的是不同场景**——
    以前种子只有商品+标题，同一商品每次都排到一模一样的地点，看起来「场景太单调」。

    face_mode 为口罩/贴纸/涂鸦时要求脸在画面里（排掉领口/袖口/面料特写机位）。
    """
    profile = scene_planner.profile_from_title(str(title or ""))
    season = scene_planner.season_of(str(title or ""))
    seed = f"lab|{product_id}|{title}|{salt}"
    need_face = str(face_mode) in ("mask", "sticker", "doodle")
    axes = scene_planner.batch_axes(max(int(count), 1), count=int(count), style="model",
                                   season=season, seed=seed, need_face=need_face,
                                   outerwear_ok=_allows_outerwear(title),
                                   heavy_outer=scene_planner.is_heavy_outerwear(title, profile),
                                   title=str(title or ""))
    planned = scene_planner.plan(profile, int(count), style="model", axes=axes, seed=seed)
    return list(planned.get("scenes") or [])


# --------------------------------------------------------------- 起跑
def parse_product_ids(value) -> list[str]:
    """把「一堆商品 ID」解析成列表：支持空格 / 逗号 / 顿号 / 分号 / 换行分隔，
    也支持直接传 list。非数字的片段丢掉（顺手去掉 0 和全角空格）。"""
    if isinstance(value, (list, tuple, set)):
        chunks = [str(item) for item in value]
    else:
        text = str(value or "")
        for sep in ("，", "、", ";", "；", "|", "\t", "\r", "\n", ","):
            text = text.replace(sep, " ")
        chunks = text.split(" ")
    seen, rows = set(), []
    for chunk in chunks:
        token = str(chunk).strip().strip("。.").replace("\u3000", "")
        if not token:
            continue
        digits = "".join(char for char in token if char.isdigit())
        if digits != token or not (6 <= len(digits) <= 20):
            continue
        if digits in seen:
            continue
        seen.add(digits)
        rows.append(digits)
    return rows


def _usable_refs(product_id: str, shop_id: str) -> list[dict]:
    """与 _pick_main_reference 一致的「能真正当参考图」判定：要有本地文件或可下载地址。"""
    return [row for row in refs_for_product(product_id, shop_id)
            if row.get('exists') or row.get('url')]


def _inflight_collect(connection, product_id: str) -> bool:
    """这个商品是否已经有排队中/采集中的主图采集任务（避免重复点击堆任务）。"""
    row = connection.execute(
        "SELECT rpa_id FROM rpa_queue WHERE action='collect_product'"
        " AND status IN ('queued','claimed') AND payload LIKE ? LIMIT 1",
        ('%' + str(product_id) + '%',)).fetchone()
    return row is not None


def _auto_collect_missing(connection, targets: list[str], shop_id: str, refs: dict,
                          wait_seconds: float) -> dict[str, str]:
    """缺主图的商品先自动派采集任务（复用内容任务的 L3 采集通道），再等它落图。

    返回 {商品ID: 'ready' | 'pending' | 'failed'}：
      ready   已有可用主图（本批次可以直接开跑）
      pending 采集任务已排队/进行中（稍后重试即可，不当成失败）
      failed  采集跑了但没拿到图（商品页无图：下架/删除/ID 不属于该店）
    """
    from . import engine

    status: dict[str, str] = {}
    pending: dict[str, str] = {}
    for product in targets:
        if refs.get("face") or refs.get("noface"):
            status[product] = 'ready' if _usable_refs(product, shop_id) else 'pending'
            continue
        if _usable_refs(product, shop_id):
            status[product] = 'ready'
            continue
        if _inflight_collect(connection, product):
            status[product] = 'pending'
            continue
        rpa_id, error = engine.enqueue_collect_materials(connection, product, shop_id)
        if rpa_id:
            pending[product] = rpa_id
            status[product] = 'pending'
        else:
            status[product] = 'failed'
            db.log(connection, str(shop_id or "local"), "lab", "买家秀 · 自动采集", "失败",
                   detail=f"商品 {product}：{error}")
    if not pending:
        return status
    connection.commit()
    engine.wake()
    info = engine.rpa_info()
    db.log(connection, str(shop_id or "local"), "lab", "买家秀 · 自动采集", "排队",
           detail=f"{len(pending)} 个商品缺主图，已派采集任务"
                  + ("" if info.get("online") else "（执行端未连接，仅排队）"))

    deadline = time.time() + max(0.0, wait_seconds)
    while pending and time.time() < deadline:
        time.sleep(2)
        for product, rpa_id in list(pending.items()):
            row = connection.execute("SELECT status FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
            if row is not None and row["status"] in ("done", "failed"):
                pending.pop(product, None)
                status[product] = 'ready' if _usable_refs(product, shop_id) else 'failed'

    for product in list(pending):
        status[product] = 'ready' if _usable_refs(product, shop_id) else 'pending'
    return status


def start(connection, *, shop_id: str, product_id: str = "", strategies=("face", "noface"),
          count: int = 1, refs: dict | None = None, title: str = "", dry_run: bool = False,
          face_mode: str = "face", product_ids=None, auto_collect: bool = True,
          collect_wait: float = 0.0) -> dict:
    """批量开跑：**一个商品 × 一个策略 = 一条 run**。

    product_ids 可以是列表，`product_id` 也可以是「空格/逗号/换行分隔的一串 ID」。
    页面一次粘贴多个商品 ID 就靠这个（2026-12-06：运营反馈「不能批量生」）。

    auto_collect：缺主图的商品先自动派一条采集任务（engine.enqueue_collect_materials，
    走扩展 h5api，不开标签页）。collect_wait=0（默认）只排队不等待——扩展是一个一个采的，
    每个约 1–2 分钟，卡着请求干等没有意义；采集中的商品进 skipped 并提示稍后重试。
    传 collect_wait>0 时最多等这么多秒，采到图就直接开跑。
    """
    ensure_tables(connection)
    targets = parse_product_ids(product_ids if product_ids else product_id)
    if not targets:
        raise ValueError("没有可用的商品 ID（要 6–20 位纯数字，可用空格/逗号/换行分隔多个）")
    wanted = [str(item) for item in (strategies or []) if str(item) in STRATEGIES]
    if not wanted:
        raise ValueError(f"策略只能是 {', '.join(STRATEGIES)}")
    face_mode = str(face_mode or "face")
    if face_mode not in FACE_MODES:
        raise ValueError(f"脸处理只能是 {', '.join(FACE_MODES)}")
    count = max(1, min(int(count or 1), 4))
    refs = refs or {}

    collect_status: dict[str, str] = {}
    if auto_collect:
        collect_status = _auto_collect_missing(connection, targets, shop_id, refs, float(collect_wait or 0))

    created, skipped = [], []
    for product in targets:
        if collect_status.get(product) in ('pending', 'failed'):
            reason = ('主图正在自动采集（扩展每个约 1–2 分钟），稍等再点一次就能开跑'
                      if collect_status[product] == 'pending'
                      else '自动采集没拿到主图（商品页无图：下架/删除/ID 不属于该店），需人工核对商品 ID')
            skipped.append({"product_id": product, "reason": reason})
            continue
        try:
            rows = _start_one(connection, shop_id=shop_id, product_id=product,
                              wanted=wanted, count=count, refs=refs, title=title,
                              dry_run=dry_run, face_mode=face_mode)
        except ValueError as error:
            skipped.append({"product_id": product, "reason": str(error)[:120]})
            continue
        created.extend(rows)
    connection.commit()
    if not created:
        collecting = [row['product_id'] for row in skipped
                      if '主图正在自动采集' in str(row.get('reason'))]
        if collecting and len(collecting) == len(skipped):
            raise ValueError(
                f"已为 {len(collecting)} 个商品提交主图采集任务（扩展在线时每个约 1–2 分钟），"
                f"本次没有开跑；等 2–3 分钟后再点一次即可。")
        raise ValueError("一个都没排上：" + "；".join(
            f"{row['product_id']}（{row['reason']}）" for row in skipped) or "未知原因")
    db.log(connection, str(shop_id or "local"), "lab", "买家秀 · 开跑", "排队",
           detail=f"{len(targets)} 个商品｜策略 {', '.join(wanted)}｜各 {count} 篇｜"
                  f"脸={FACE_MODE_LABEL.get(face_mode, face_mode)}"
                  + (f"｜跳过 {len(skipped)} 个" if skipped else ""))
    if not dry_run:
        for row in created:
            threading.Thread(target=_run_run, args=(row["run_id"],),
                             name=f"lab-{row['strategy']}", daemon=True).start()
    return {"product_ids": targets, "runs": created, "skipped": skipped,
            "dry_run": bool(dry_run), "face_mode": face_mode}


def _start_one(connection, *, shop_id: str, product_id: str, wanted: list[str], count: int,
               refs: dict, title: str, dry_run: bool, face_mode: str) -> list[dict]:
    """单个商品开一组（每个策略一条 run）。"""
    product_id = str(product_id or "").strip()
    if not product_id.isdigit():
        raise ValueError("product_id 必须是数字商品 ID")
    salt = uuid4().hex[:6]      # 每次开跑换场景（同一商品反复跑不再撞同一个地点）
    scenes = _plan_scenes(product_id, title, count, salt=salt, face_mode=face_mode)
    if len(scenes) < count:
        raise ValueError("场景规划失败（条数不足）")
    main_source, main_note = _pick_main_reference(product_id, shop_id)
    features_en, features_zh = product_features(connection, product_id, title)

    created = []
    for strategy in wanted:
        chosen = refs.get(strategy) or {}
        if strategy == "face":
            ref_kind, ref_source = "main", str(chosen.get("path") or chosen.get("url") or main_source)
            ref_note = main_note or "主图"
        elif strategy == "noface":
            ref_kind = "noface"
            ref_source = str(chosen.get("path") or chosen.get("url") or "")
            ref_note = "页面上指定的参考图"
            if not ref_source:
                raise ValueError("「无人物参考图」策略必须指定一张没有人的图（refs.noface）")
        elif strategy == "twostep":
            ref_kind, ref_source = "main", str(chosen.get("path") or chosen.get("url") or main_source)
            cached = flatlay_path(product_id)
            ref_note = (f"复用已缓存的「白底平铺图」（{cached.name}）再出场景"
                        if cached else
                        f"先把参考图去人留衣变白底平铺图，再用它出场景（{main_note or '主图'}）")
        else:  # t2i
            ref_kind, ref_source, ref_note = "none", "", "纯文生图，不给参考图"
        if strategy in ("face", "twostep") and not ref_source:
            raise ValueError(f"策略 {strategy} 需要参考图，但这个商品没有采集到主图")
        run_id = f"lab-{uuid4().hex[:12]}"
        # dry_run 的 run 直接标成 dry（不排 worker），免得在页面上显示成永远「排队中」
        status = "dry" if dry_run else "queued"
        connection.execute(
            "INSERT INTO image_lab_runs (run_id, shop_id, product_id, strategy, count, ref_kind,"
            " ref_source, ref_note, title, status, error, points, scenes, face_mode,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', 0, ?, ?, ?, ?)",
            (run_id, str(shop_id or ""), product_id, strategy, count, ref_kind, ref_source,
             ref_note, str(title or ""), status, json.dumps(scenes, ensure_ascii=False),
             face_mode, _now(), _now()))
        for idx in range(1, count + 1):
            look = LOOKS[(idx - 1) % len(LOOKS)]
            scene = scenes[idx - 1]
            prompt = _post_prompt(str(scene.get("en") or ""), str(scene.get("zh") or ""), look,
                                  features_en=features_en, features_zh=features_zh,
                                  face_mode=face_mode,
                                  scene_action=str((scene.get("axes") or {}).get("action") or ""))
            _hint = _inner_hint(title)
            if _hint:
              _hint = _inner_hint(title)
              if _hint:
                  prompt = prompt + "\n" + _hint
            connection.execute(
                "INSERT INTO image_lab_posts (run_id, idx, status, image_prompt, intermediate,"
                " image_keys, error, points, created_at, updated_at)"
                " VALUES (?, ?, 'pending', ?, '', '', '', 0, ?, ?)",
                (run_id, idx, prompt, _now(), _now()))
        created.append({"run_id": run_id, "product_id": product_id, "strategy": strategy,
                        "count": count, "ref_note": ref_note, "features": features_en,
                        "face_mode": face_mode, "scene": str((scenes[0] or {}).get("zh") or "")})
    return created


def _run_run(run_id: str) -> None:
    """一条 run 一个线程；即梦调用本身由 buyershow._jimeng_call 串行化。"""
    from . import buyershow

    with db.connect() as connection:
        run = connection.execute("SELECT * FROM image_lab_runs WHERE run_id=?", (run_id,)).fetchone()
        if run is None:
            return
        connection.execute("UPDATE image_lab_runs SET status='running', updated_at=? WHERE run_id=?",
                           (_now(), run_id))
        connection.commit()
        run = dict(run)
    try:
        for idx in range(1, int(run["count"]) + 1):
            with db.connect() as connection:
                row = connection.execute(
                    "SELECT status FROM image_lab_posts WHERE run_id=? AND idx=?", (run_id, idx)
                ).fetchone()
                stopped = connection.execute(
                    "SELECT status FROM image_lab_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None or (stopped and stopped[0] == "stopped"):
                return
            _generate_post(run, idx, buyershow)
        with db.connect() as connection:
            ok = connection.execute(
                "SELECT COUNT(*) FROM image_lab_posts WHERE run_id=? AND status='done'", (run_id,)
            ).fetchone()[0]
            connection.execute(
                "UPDATE image_lab_runs SET status=?, error=?, updated_at=? WHERE run_id=?",
                ("done" if ok else "failed", "" if ok else "一篇都没出图", _now(), run_id))
            connection.commit()
    except Exception as error:  # noqa: BLE001
        with db.connect() as connection:
            connection.execute(
                "UPDATE image_lab_runs SET status='failed', error=?, updated_at=? WHERE run_id=?",
                (str(error)[:300], _now(), run_id))
            connection.commit()


def _generate_post(run: dict, idx: int, buyershow) -> None:
    """出一篇：按策略决定参考图（可能先跑一次去人留衣）。"""
    run_id = run["run_id"]
    strategy = str(run["strategy"])
    scenes = json.loads(run["scenes"] or "[]")
    scene = scenes[idx - 1] if len(scenes) >= idx else (scenes[-1] if scenes else {})
    look = LOOKS[(idx - 1) % len(LOOKS)]
    with db.connect() as connection:
        features_en, features_zh = product_features(connection, str(run["product_id"]),
                                                    str(run.get("title") or ""))
        prompt = _post_prompt(str(scene.get("en") or ""), str(scene.get("zh") or ""), look,
                              features_en=features_en, features_zh=features_zh,
                              face_mode=str(run.get("face_mode") or "face"),
                              scene_action=str((scene.get("axes") or {}).get("action") or ""))
        _hint = _inner_hint(str(run.get("title") or ""))
        if _hint:
            prompt = prompt + "\n" + _hint
        connection.execute(
            "UPDATE image_lab_posts SET status='generating', image_prompt=?, updated_at=?"
            " WHERE run_id=? AND idx=?", (prompt, _now(), run_id, idx))
        connection.commit()
        gen = buyershow.gen_settings(connection)
        project = lab_project_id(connection)
    model, ratio, resolution = gen["model"], gen["ratio"], gen["resolution"]
    points = 0
    try:
        ref_source = str(run["ref_source"] or "")
        intermediate = ""
        if strategy == "twostep":
            cached = flatlay_path(str(run["product_id"]))
            if cached is not None:
                # 这个商品已经做过「去人留衣」：直接拿缓存的白底平铺图当参考，省 4 积分
                ref_source = str(cached)
                intermediate = str(cached)
            else:
                strip = buyershow._jimeng_call(
                    lambda: _one_shot(buyershow, STRIP_PROMPT, ref_source,
                                      f"{run_id}-p{idx}-strip",
                                      model, ratio, resolution, count=1, project=project))
                intermediate = strip["paths"][0]
                if not intermediate:
                    raise RuntimeError("第一步去人留衣没有产出")
                save_flatlay(str(run["product_id"]), intermediate)
                ref_source = intermediate
                points += strip["credits"]
        if strategy == "t2i":
            result = buyershow._jimeng_call(
                lambda: _one_shot(buyershow, prompt, "", f"{run_id}-p{idx}",
                                  model, ratio, resolution, count=4, project=project))
        else:
            result = buyershow._jimeng_call(
                lambda: _one_shot(buyershow, prompt, ref_source, f"{run_id}-p{idx}",
                                  model, ratio, resolution, count=4, project=project))
        points += result["credits"]
        # 涂鸦档「代码盖脸」后处理——默认关闭（DOODLE_POST_COVER=False）。
        # 现在涂鸦由提示词自己完成；这里留着是为了以后能一键切回代码方案。
        if DOODLE_POST_COVER and str(run.get("face_mode") or "") == "doodle" and result.get("paths"):
            from . import face_cover
            covered, failed = 0, []
            for item in result["paths"]:
                ok, note = face_cover.cover_file(item)
                if ok:
                    covered += 1
                else:
                    failed.append(f"{Path(item).name}：{note}")
            total = len(result["paths"])
            if failed:
                with db.connect() as conn_log:
                    db.log(conn_log, str(run.get("shop_id") or ""), "lab",
                           "买家秀 · 涂鸦盖脸", "警告" if covered else "失败",
                           detail=f"盖了 {covered}/{total}｜" + "；".join(failed)[:220])
        keys = [f"local:{Path(item).relative_to(jimeng_image.ROOT).as_posix()}"
                for item in result["paths"]]
        # 共享盘再存一份：Ai\AI买家秀\<月>月\<MMDD>\<款号>-<商品ID>\（失败只记日志，不影响出图）
        archive_dir = ""
        try:
            from . import archive as archive_module
            with db.connect() as conn2:
                saved = archive_module.archive_lab_images(
                    conn2, shop_id=str(run.get("shop_id") or ""),
                    product_id=str(run["product_id"]), paths=result["paths"], strategy=strategy)
            archive_dir = str(saved.get("dir") or "")
        except Exception:  # noqa: BLE001
            archive_dir = ""
        with db.connect() as connection:
            connection.execute(
                "UPDATE image_lab_posts SET status='done', image_keys=?, intermediate=?, points=?,"
                " updated_at=? WHERE run_id=? AND idx=?",
                (json.dumps(keys), intermediate, points, _now(), run_id, idx))
            connection.execute(
                "UPDATE image_lab_runs SET points=points+?, updated_at=?, archive_dir=? WHERE run_id=?",
                (points, _now(), archive_dir, run_id))
            connection.commit()
    except Exception as error:  # noqa: BLE001
        with db.connect() as connection:
            connection.execute(
                "UPDATE image_lab_posts SET status='failed', error=?, points=?, updated_at=?"
                " WHERE run_id=? AND idx=?", (str(error)[:300], points, _now(), run_id, idx))
            connection.commit()


def _one_shot(buyershow, prompt: str, ref_source: str, name: str, model: str, ratio: str,
              resolution: str, count: int = 4, project: str = "") -> dict:
    """一次即梦调用 + 下载；返回本地路径与积分报价。ref_source 为空则走纯文生图。

    project：写进哪个画布。买家秀传 `Image test` 的 ID，和生图中心分开；
    传空串就退回「当前画布」。
    """
    folder = Path(db.DATA) / "output" / "image-lab"
    folder.mkdir(parents=True, exist_ok=True)
    project = str(project or "") or None
    resource = ""
    if ref_source:
        resource = jimeng_image.upload_reference(ref_source, project=project, name=name[:40])
    result = jimeng_image.generate(prompt, resource, count=count, title=name[:60],
                                   model=model, ratio=ratio, resolution=resolution,
                                   project=project)
    paths = []
    for index, rid in enumerate(result["resource_ids"], 1):
        destination = Path(db.DATA) / "output" / "image-lab" / f"{name}-{index}.jpg"
        if destination.exists():
            try:
                destination.unlink()
            except OSError:
                pass
        one = jimeng_image.download(rid, destination, project=project)
        paths.append(str(buyershow._as_jpeg(one.get("path"))))
    return {"paths": paths, "credits": int(result.get("max_credits") or 0)}


# --------------------------------------------------------------- 查询
def list_runs(connection, limit: int = 20) -> list[dict]:
    ensure_tables(connection)
    rows = connection.execute(
        "SELECT * FROM image_lab_runs ORDER BY created_at DESC LIMIT ?", (int(limit),)
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        posts = connection.execute(
            "SELECT idx, status, image_keys, intermediate, image_prompt, error, points"
            " FROM image_lab_posts WHERE run_id=? ORDER BY idx", (item["run_id"],)
        ).fetchall()
        images = []
        for post in posts:
            for key in json.loads(post["image_keys"] or "[]"):
                local = str(key).split(":", 1)[1] if str(key).startswith("local:") else str(key)
                full = jimeng_image.ROOT / local
                images.append({"key": str(key), "path": str(full), "exists": full.is_file()})
        item["posts"] = [dict(post) for post in posts]
        item["images"] = images
        item["label"] = STRATEGY_LABEL.get(str(item["strategy"]), str(item["strategy"]))
        out.append(item)
    return out


def get_run(connection, run_id: str) -> dict | None:
    ensure_tables(connection)
    for row in list_runs(connection, 200):
        if row["run_id"] == run_id:
            return row
    return None


def stop_run(connection, run_id: str) -> dict:
    ensure_tables(connection)
    connection.execute("UPDATE image_lab_runs SET status='stopped', updated_at=? WHERE run_id=?",
                       (_now(), str(run_id)))
    connection.commit()
    return {"run_id": run_id, "status": "stopped"}


__all__ = ["STRATEGIES", "STRATEGY_LABEL", "ensure_tables", "start", "list_runs", "get_run",
           "stop_run", "refs_for_product"]
