"""商品素材查找、视频生成和渠道提交。"""

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageOps

from operations import MAX_VIDEO_SECONDS

try:
    import win32crypt
    from pywintypes import error as WindowsCryptoError
except ImportError:
    win32crypt = None
    WindowsCryptoError = OSError


ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv("CONTENT_DATA_DIR") or ROOT / "data").resolve()
MATERIALS = Path(os.getenv("CONTENT_MATERIALS_DIR") or ROOT / "素材").resolve()
CATALOG = Path(os.getenv("CONTENT_CATALOG") or ROOT / "products.csv").resolve()
CHANNELS = {
    "guanghe": ("光合视频", "GUANGHE", "https://creator.guanghe.taobao.com"),
    "soutui": ("搜推单品素材", "SOUTUI", ""),
    "basic": ("千牛基础素材 · 视频", "", "https://sale.tmall.com/yinhe/material/index.htm"),
}
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp"}
IMAGE_LIMIT = 12 * 1024 * 1024
VIDEO_LIMIT = 64 * 1024 * 1024
FRAME_SIZE = (720, 1280)
BASIC_FRAME_SIZE = (720, 960)
BASIC_MIN_IMAGE_COUNT = 3
BASIC_IMAGE_COUNT = 5
TEMPLATE_MAIN_IMAGE_COUNT = 4
TEMPLATE_VIDEO_SECONDS = 8
BROWSER_IMAGE_COUNT = TEMPLATE_MAIN_IMAGE_COUNT + 2
# 保留采集接口接收的全部主图，供生图中心选参考。
REFERENCE_MAIN_KEEP = 10
SKU_FALLBACK = "聚水潭 SKU 备用图"
IMAGE_HOSTS = (
    "alicdn.com", "taobao.net", "taobaocdn.com", "tbcdn.cn", "tmall.com",
    *os.getenv("CONTENT_IMAGE_HOSTS", "").lower().split(),
)
ARK_URL = "https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks"


class WorkflowError(Exception):
    pass


class InsufficientMainImages(WorkflowError):
    def __init__(self, count):
        super().__init__(f"商品图剪辑需要 {TEMPLATE_MAIN_IMAGE_COUNT} 张不同的合格主图，目前可用 {count} 张。请补齐主图后重试。")


class SubmissionUnknown(WorkflowError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect())


def read_request(url, *, body=None, headers=None, limit=2_000_000, timeout=30):
    request = urllib.request.Request(url, data=body, headers=headers or {})
    with OPENER.open(request, timeout=timeout) as response:
        payload = response.read(limit + 1)
    if len(payload) > limit:
        raise WorkflowError("服务响应超过文件大小限制。")
    return payload


def read_json(url, *, body=None, headers=None, timeout=30):
    return json.loads(read_request(url, body=body, headers=headers, timeout=timeout))


def permitted_url(url, hosts):
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https" or parsed.username or parsed.password
        or parsed.port not in (None, 443)
        or not any(host == allowed or host.endswith("." + allowed) for allowed in hosts)
    ):
        raise WorkflowError("素材地址不在已配置的 HTTPS 来源中。")
    return url


def catalog():
    if not CATALOG.is_file():
        return {}
    products = {}
    with CATALOG.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            product_id = str(row.get("product_id") or "").strip()
            if not re.fullmatch(r"[0-9]{6,20}", product_id):
                continue
            record = products.setdefault(product_id, {
                "title": (row.get("title") or "").strip(),
                "style_id": (row.get("style_id") or "").strip(),
                "shop": (row.get("shop") or "").strip(),
                "images": [],
            })
            if (row.get("excluded_photo") or "").strip():
                record["excluded_photo"] = row["excluded_photo"].strip()
                digest = (row.get("excluded_sha256") or "").strip().lower()
                if re.fullmatch(r"[a-f0-9]{64}", digest):
                    record["excluded_digest"] = bytes.fromhex(digest)
            if (row.get("image_url") or "").strip():
                record["images"].append(row["image_url"].strip())
    return products


def top_enabled():
    return all(shop_credentials())


def shop_credentials(shop_id="local"):
    prefix = "" if shop_id == "local" else f"CONTENT_SHOP_{shop_id.upper()}_"
    return tuple(os.getenv(prefix + key, "") for key in ("TAOBAO_APP_KEY", "TAOBAO_APP_SECRET", "TAOBAO_SESSION"))


class DetailImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            image = dict(attrs)
            self.urls.append(image.get("data-src") or image.get("data-original") or image.get("src"))


def lookup_taobao(product_id, *, basic=False, credentials=None):
    app_key, secret, session = shop_credentials() if credentials is None else credentials
    if not (app_key and secret and session):
        return {}
    params = {
        "app_key": app_key,
        "session": session,
        "method": "taobao.item.seller.get",
        "sign_method": "md5",
        "format": "json",
        "v": "2.0",
        "timestamp": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S"),
        "num_iid": product_id,
        "fields": "num_iid,title,pic_url,item_img,outer_id,nick" + (",desc,wireless_desc" if basic else ""),
    }
    signature = secret + "".join(key + params[key] for key in sorted(params)) + secret
    params["sign"] = hashlib.md5(signature.encode()).hexdigest().upper()
    try:
        response = read_json(
            "https://eco.taobao.com/router/rest",
            body=urllib.parse.urlencode(params).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        item = response.get("item_seller_get_response", {}).get("item", {})
        if str(item.get("num_iid")) != product_id:
            code = response.get("error_response", {}).get("code")
            suffix = f"（错误码 {code}）" if isinstance(code, int) else ""
            raise WorkflowError(f"淘宝商品查询未返回该店铺商品{suffix}。")
        images = sorted(item.get("item_imgs", {}).get("item_img") or [],
                        key=lambda img: int(img["position"]) if str(img.get("position", "")).isdigit() else 999)
        details = DetailImages()
        if basic:
            for field in ("desc", "wireless_desc"):
                details.feed(item.get(field) or "")
        return {
            "title": item.get("title"), "style_id": item.get("outer_id"), "shop": item.get("nick"),
            "images": [item.get("pic_url"), *(img.get("url") for img in images)],
            "detail_images": details.urls,
        }
    except (OSError, ValueError, AttributeError, TypeError) as error:
        raise WorkflowError("无法读取淘宝商品，请检查店铺授权和网络。") from error


def open_image(payload):
    with Image.open(io.BytesIO(payload)) as source:
        if source.width * source.height > 25_000_000:
            raise WorkflowError("图片像素超过处理上限。")
        image = ImageOps.exif_transpose(source).convert("RGBA")
        if min(image.size) < 240:
            raise WorkflowError("素材图片尺寸过小。")
        image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
        return image


def collect_images(sources, limit, seen, excluded_photo="", evidence=None):
    images, labels = [], []
    for value, label in sources:
        try:
            # 本地文件既可能是 Path，也可能是字符串路径（浏览器采集缓存就是这么传的），
            # 只认 Path 会把缓存里的图全丢掉
            local_path = None
            if isinstance(value, Path):
                local_path = value
            elif isinstance(value, str) and not value.startswith(("http", "//")) and os.path.isfile(value):
                local_path = Path(value)
            if local_path is not None:
                key = local_path
            else:
                url = "https:" + value if value.startswith("//") else value
                if url.startswith("http://"):
                    url = "https://" + url[7:]
                url = permitted_url(url, IMAGE_HOSTS)
                path = urllib.parse.urlsplit(url).path
                key = re.sub(r"(\.(?:jpe?g|png|webp))_.+$", r"\1", urllib.parse.unquote(path), flags=re.IGNORECASE)
            if key in seen or (excluded_photo and Path(key).name == excluded_photo):
                continue
            if local_path is not None:
                with local_path.open("rb") as local:
                    payload = local.read(IMAGE_LIMIT + 1)
            else:
                payload = read_request(url, limit=IMAGE_LIMIT, timeout=12)
            if len(payload) > IMAGE_LIMIT:
                continue
            digest = hashlib.sha256(payload).digest()
            if digest in seen:
                continue
            image = open_image(payload)
            if label == "商品详情图" and image.height > image.width * 2:
                continue
        except (OSError, ValueError, WorkflowError, Image.DecompressionBombError):
            continue
        seen.update((key, digest))
        images.append(image)
        if evidence is not None:
            if local_path is not None:
                reference, source_level = str(local_path), "L4"
            else:
                reference = urllib.parse.urlsplit(url)._replace(query="", fragment="").geturl()
                source_level = "L2"
            evidence.append({"asset_type": label, "source_level": source_level,
                             "reference": reference, "sha256": digest.hex(), "payload": payload})
        if label not in labels:
            labels.append(label)
        # ERP 中是各 SKU 的图。多色商品只取一张，避免自动混剪不同颜色。
        if len(images) == limit or label == "聚水潭素材目录":
            break
    return images, labels


def browser_materials_path(product_id, shop_id="local"):
    if (not isinstance(product_id, str) or not re.fullmatch(r"[0-9]{6,20}", product_id)
            or not isinstance(shop_id, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", shop_id)):
        raise WorkflowError("商品 ID 或店铺标识无效。")
    return DATA / "browser-materials" / shop_id / product_id


def load_browser_materials(product_id, shop_id="local", *, all_main_images=False):
    directory = browser_materials_path(product_id, shop_id)
    manifest = directory / "manifest.json"
    if not manifest.is_file():
        return {}
    try:
        if manifest.stat().st_size > 64_000:
            return {}
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        if saved.get("product_id") != product_id or saved.get("shop_id") != shop_id:
            return {}
        result = {"title": saved.get("title", ""), "images": [], "detail_images": [], "browser_references": {}}
        assets = saved["assets"]
        if all_main_images:
            assets = [asset for asset in assets if asset["asset_type"] == "商品主图"][:REFERENCE_MAIN_KEEP]
        else:
            assets = assets[:BROWSER_IMAGE_COUNT]
        for asset in assets:
            digest = asset["sha256"]
            if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                return {}
            path = directory / digest
            if not path.is_file() or path.stat().st_size > IMAGE_LIMIT:
                return {}
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                return {}
            reference = permitted_url(asset["reference"], IMAGE_HOSTS)
            key = "images" if asset["asset_type"] == "商品主图" else "detail_images"
            result[key].append(path)
            result["browser_references"][str(path)] = reference
        return result if result["images"] or result["detail_images"] else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, WorkflowError):
        return {}


def save_browser_materials(payload):
    product_id, shop_id = payload.get("product_id"), payload.get("shop_id", "local")
    directory = browser_materials_path(product_id, shop_id)
    page_url = payload.get("page_url")
    if not isinstance(page_url, str) or len(page_url) > 4096:
        raise WorkflowError("未返回可核对的商品页面地址。")
    parsed = urllib.parse.urlsplit(page_url)
    if (parsed.scheme != "https" or parsed.netloc not in ("detail.tmall.com", "item.taobao.com")
            or parsed.path != "/item.htm" or urllib.parse.parse_qs(parsed.query).get("id") != [product_id]):
        raise WorkflowError("抓图页面与目标商品 ID 不一致，未保存素材。")
    title = payload.get("title", "")
    if not isinstance(title, str) or len(title) > 500:
        raise WorkflowError("商品标题格式无效。")
    # 采集时顺手记款号（商品详情里的「货号/商家编码」）：归档目录名要用 <款号>-<商品ID>
    style_code = str(payload.get("style_code") or "").strip()
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{5,19}", style_code):
        try:
            from contentops import db as db_module
            with db_module.connect() as mapping:
                mapping.execute(
                    "INSERT INTO style_mappings (shop_id, product_id, style_code, updated_at)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT(shop_id, product_id) DO UPDATE SET"
                    " style_code=excluded.style_code, updated_at=excluded.updated_at",
                    (str(shop_id), str(product_id), style_code,
                     datetime.now(timezone.utc).isoformat()))
        except Exception:  # noqa: BLE001 - 记映射失败不能影响采集
            pass
    sources = []
    seen_urls = set()
    for key, label, maximum in (("main_images", "商品主图", REFERENCE_MAIN_KEEP),
                                ("detail_images", "商品详情图", 15)):
        values = payload.get(key, [])
        if not isinstance(values, list) or len(values) > maximum:
            raise WorkflowError("抓图返回的图片数量或格式无效。")
        group = []
        for value in values:
            if not isinstance(value, str) or len(value) > 2048:
                raise WorkflowError("抓图返回的图片地址无效。")
            url = "https:" + value if value.startswith("//") else value
            url = permitted_url(url, IMAGE_HOSTS)
            if url not in seen_urls:
                group.append((url, label))
                seen_urls.add(url)
        sources.append(group)
    if not seen_urls:
        raise WorkflowError("商品页面没有返回主图或详情图，请检查登录状态及商品是否在售。")
    record = catalog().get(product_id, {})
    seen = {record["excluded_digest"]} if "excluded_digest" in record else set()
    main_assets, detail_assets = [], []
    template = payload.get("generator") == "template"
    excluded_photo = record.get("excluded_photo", "")
    main, _ = collect_images(sources[0], REFERENCE_MAIN_KEEP, seen, excluded_photo, main_assets)
    if template and len(main) < TEMPLATE_MAIN_IMAGE_COUNT:
        local, _ = collect_images(
            local_photos(material_directory(product_id, shop_id) / "主图", "商品主图"),
            TEMPLATE_MAIN_IMAGE_COUNT - len(main), seen.copy(), excluded_photo,
        )
        if len(main) + len(local) < TEMPLATE_MAIN_IMAGE_COUNT:
            raise InsufficientMainImages(len(main) + len(local))
    detail, _ = collect_images(sources[1], max(2, BASIC_IMAGE_COUNT - len(main)), seen, excluded_photo, detail_assets)
    assets = main_assets + detail_assets
    if not assets:
        raise WorkflowError("已识别图片地址，但原图下载失败或尺寸不足；任务尚未入队。")
    directory.mkdir(parents=True, exist_ok=True)
    for asset in assets:
        path = directory / asset["sha256"]
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != asset["sha256"]:
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as pending:
                pending.write(asset["payload"])
                pending_path = Path(pending.name)
            try:
                pending_path.replace(path)
            finally:
                pending_path.unlink(missing_ok=True)
    clean_title = title.strip().splitlines()[0][:160] if title.strip() else ""
    title_missing = is_junk_title(clean_title)
    saved = {
        "product_id": product_id, "shop_id": shop_id,
        "page_url": f"{parsed.scheme}://{parsed.netloc}/item.htm?id={product_id}",
        # 2026-12-19：采集时页面标题常抓到「商品详情」（后台抓 HTML 时页面还没渲染）——
        # 这种占位标题不能再写进素材库（画像会退化成「单品」，文案和提示词一起垮）。
        # 写空串，由中台自动用商品详情接口补回真标题。
        "title": "" if title_missing else clean_title,
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "assets": [{key: value for key, value in asset.items() if key != "payload"} for asset in assets],
    }
    for asset in saved["assets"]:
        asset["source_level"] = "L3"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as pending:
        json.dump(saved, pending, ensure_ascii=False)
        pending_path = Path(pending.name)
    try:
        pending_path.replace(directory / "manifest.json")
    finally:
        pending_path.unlink(missing_ok=True)
    return {"main_count": len(main), "detail_count": len(detail), "title_missing": title_missing,
            "title": clean_title}


JUNK_TITLES = ("商品详情", "商品页面", "商品信息", "淘宝网", "天猫", "淘宝", "商品", "详情",
               "taobao", "tmall", "item", "detail")


def is_junk_title(title: str) -> bool:
    """采集回来的标题是不是占位标题（「商品详情」这类，没有商品信息）。

    只拦明显的占位词，不做严格的商品名判断：短标题（如「羊毛大衣」）也算有效。
    """
    text = "".join(str(title or "").split())
    if not text:
        return True
    folded = text.casefold()
    return folded in JUNK_TITLES or folded.endswith("商品详情") or len(text) < 4


def set_browser_materials_title(product_id, shop_id, title) -> bool:
    """把标题写回素材库 manifest（自动补标题用）。返回是否写到。"""
    text = str(title or "").strip().splitlines()[0][:160] if str(title or "").strip() else ""
    if not text or is_junk_title(text):
        return False
    directory = browser_materials_path(product_id, shop_id)
    manifest = directory / "manifest.json"
    if not manifest.is_file():
        return False
    try:
        saved = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if saved.get("product_id") != product_id or saved.get("shop_id") != shop_id:
        return False
    saved["title"] = text
    saved["title_source"] = "pcdetail"
    saved["title_updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        manifest.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return False
    return True


def local_photos(directory, label):
    if not directory.is_dir():
        return []
    return [(path, label) for path in sorted(directory.iterdir())
            if path.suffix.lower() in IMAGE_TYPES and path.is_file()]


def material_directory(product_id, shop_id):
    return MATERIALS / product_id if shop_id == "local" else MATERIALS / "店铺" / shop_id / product_id


def scoped_primary_materials(product_id, shop_id, online, *, main_only=False, browser=None):
    directory = material_directory(product_id, shop_id)
    if browser is None:
        browser = load_browser_materials(product_id, shop_id)
    online_has_images = online.get("images") or (not main_only and online.get("detail_images"))
    supplemental = browser if main_only and online_has_images else {}
    if not online_has_images:
        online = browser or online
    record = catalog().get(product_id, {})
    excluded_photo = record.get("excluded_photo", "")
    seen = {record["excluded_digest"]} if "excluded_digest" in record else set()
    main_sources = [(url, "商品主图") for url in online.get("images", [])[:10] if url]
    main_sources.extend((path, "商品主图") for path in supplemental.get("images", []))
    main_sources.extend(local_photos(directory / "主图", "商品主图"))
    main_assets, detail_assets = [], []
    main_limit = TEMPLATE_MAIN_IMAGE_COUNT if main_only else BASIC_IMAGE_COUNT
    main, _ = collect_images(main_sources, main_limit, seen, excluded_photo, main_assets)
    if main_only and len(main) != main_limit:
        raise InsufficientMainImages(len(main))
    details = []
    if not main_only:
        detail_sources = [(url, "商品详情图") for url in online.get("detail_images", [])[:15] if url]
        detail_sources.extend(local_photos(directory / "详情图", "商品详情图"))
        details, _ = collect_images(detail_sources, max(2, BASIC_IMAGE_COUNT - len(main)), seen, excluded_photo, detail_assets)
    keep_main = main_limit - len(details)
    images = main[:keep_main] + details
    if not images:
        raise WorkflowError("尚未取得该商品主图或详情图。请连接浏览器自动取图扩展，在已登录淘宝的浏览器中重试。")
    labels = ([f"主图 {min(len(main), keep_main)} 张"] if main else []) + ([f"详情图 {len(details)} 张"] if details else [])
    if shop_id != "local":
        record = {}
    title = online.get("title") or supplemental.get("title") or record.get("title") or f"商品 {product_id}"
    title_file = directory / "title.txt"
    if main_only and title_file.is_file():
        title = title_file.read_text(encoding="utf-8-sig").strip() or title
    product = {"title": title.splitlines()[0][:160], "image_count": len(images), "source": " · ".join(labels)}
    if main_only:
        product.update({key: online.get(key) or record.get(key) or "" for key in ("style_id", "shop")})
    assets = main_assets[:keep_main] + detail_assets
    references = {**online.get("browser_references", {}), **supplemental.get("browser_references", {})}
    for material in assets:
        if material["reference"] in references:
            material.update(reference=references[material["reference"]], source_level="L3")
    if any(material["source_level"] == "L3" for material in assets):
        product["source"] = "浏览器自动取图 · " + product["source"]
    return product, images, assets


def resolve_materials(product_id, *, basic=False, primary_only=False):
    record = catalog().get(product_id, {})
    excluded_photo = record.get("excluded_photo", "")
    primary_only = primary_only or bool(excluded_photo)
    lookup_error = None
    try:
        online = lookup_taobao(product_id, basic=basic or primary_only)
    except WorkflowError as error:
        online = {}
        lookup_error = error
    if not (online.get("images") or online.get("detail_images")):
        online = load_browser_materials(product_id) or online
    product = {key: online.get(key) or record.get(key) or "" for key in ("title", "style_id", "shop")}
    directory = MATERIALS / product_id
    if (directory / "title.txt").is_file():
        title = (directory / "title.txt").read_text(encoding="utf-8-sig").strip()
        product["title"] = title or product["title"]
    local_sources = local_photos(directory, "本地素材库")
    erp_sources = []
    for url in record.get("images", []):
        name = Path(urllib.parse.urlsplit(url).path).name
        if re.fullmatch(r"[a-zA-Z0-9_.!()\-]+", name):
            local_copy = MATERIALS / name
            if local_copy.suffix.lower() in IMAGE_TYPES and local_copy.is_file():
                erp_sources.append((local_copy, "聚水潭素材目录"))
    main_sources = [(url, "商品主图" if basic or primary_only else "淘宝开放平台") for url in online.get("images", []) if url]
    erp_urls = [(url, "聚水潭素材目录") for url in record.get("images", []) if url]
    sources = local_sources + erp_sources + main_sources + erp_urls
    if basic or primary_only:
        detail_sources = [(url, "商品详情图") for url in online.get("detail_images", []) if url]
        main_sources = main_sources[:10] + local_photos(directory / "主图", "商品主图")
        detail_sources = detail_sources[:15] + local_photos(directory / "详情图", "商品详情图")
        seen = {record["excluded_digest"]} if "excluded_digest" in record else set()
        main, _ = collect_images(main_sources, BASIC_IMAGE_COUNT, seen, excluded_photo)
        details, _ = collect_images(detail_sources, max(2, BASIC_IMAGE_COUNT - len(main)), seen, excluded_photo)
        main = main[:BASIC_IMAGE_COUNT - len(details)]
        images = main + details
        labels = ([f"主图 {len(main)} 张"] if main else []) + ([f"详情图 {len(details)} 张"] if details else [])
        if primary_only and not images:
            if lookup_error:
                raise lookup_error
            if not top_enabled() and not main_sources and not detail_sources:
                raise WorkflowError("等待商品主图或详情图。店铺取图授权尚未配置。")
            raise WorkflowError("未读取到商品主图或详情图。")
        sources += main_sources + detail_sources
        if not images:
            images, labels = collect_images(local_sources, BASIC_IMAGE_COUNT, set())
        if not images:
            images, _ = collect_images(erp_sources + erp_urls, 1, set())
            labels = [SKU_FALLBACK] if images else []
    else:
        images, labels = collect_images(sources, 3, set())
    if not images:
        if lookup_error and not sources:
            raise lookup_error
        if sources:
            raise WorkflowError("找到了素材记录，但图片目前无法读取或尺寸不够。")
        if basic and not top_enabled():
            raise WorkflowError("店铺取图未授权，当前素材目录未收录该商品。")
        raise WorkflowError("未找到该商品的素材。请同步店铺商品，或补充该 ID 对应的素材目录。")
    product["title"] = (product["title"] or f"商品 {product_id}").splitlines()[0][:160]
    product["source"] = ("浏览器自动取图 · " if online.get("browser_references") else "") + " · ".join(labels)
    product["image_count"] = len(images)
    return product, images


def prepare_frame(image, path, size=FRAME_SIZE):
    width, height = size
    frame = Image.new("RGB", size, "#eceae5")
    photo = ImageOps.contain(image, (width - 20, height - 64), Image.Resampling.LANCZOS)
    offset = ((width - photo.width) // 2, (height - photo.height) // 2)
    frame.paste(photo, offset, photo)
    frame.save(path, quality=93)


def ffmpeg(*args):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=180, check=True, creationflags=flags,
        )
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise WorkflowError("视频渲染失败，请检查素材和本地 FFmpeg 环境。") from error


def render_video(frames, path, *, basic=False, size=None):
    width, height = size or (BASIC_FRAME_SIZE if basic else FRAME_SIZE)
    fps = 24
    total_frames = TEMPLATE_VIDEO_SECONDS * fps
    frames_per_image, extra_frames = divmod(total_frames, len(frames))
    with io.BytesIO() as listing:
        for index, frame in enumerate(frames):
            count = frames_per_image + (index < extra_frames)
            clip = path.with_name(f"clip-{index}.mp4")
            # Resample around a fixed center so a slow push does not jump between integer crop positions.
            span = max(1, count - 1)
            x = f"W*0.0175*on/{span}"
            y = f"H*0.0175*on/{span}"
            motion = (f"perspective=x0=-{x}:y0=-{y}:x1=W+{x}:y1=-{y}:"
                      f"x2=-{x}:y2=H+{y}:x3=W+{x}:y3=H+{y}:sense=destination:eval=frame:interpolation=cubic")
            ffmpeg("-filter_threads", 2, "-loop", 1, "-framerate", fps, "-i", frame,
                   "-vf", f"scale={width}:{height},{motion}", "-frames:v", count, "-an", "-c:v", "libx264",
                   "-preset", "fast", "-pix_fmt", "yuv420p", "-threads", 2, clip)
            listing.write(f"file '{clip.name}'\n".encode())
        concat = path.with_name("clips.txt")
        concat.write_bytes(listing.getvalue())
    ffmpeg("-f", "concat", "-safe", 1, "-i", concat, "-c", "copy", "-movflags", "+faststart", path)


def video_metadata(path):
    try:
        with closing(imageio_ffmpeg.read_frames(str(path))) as frames:
            return next(frames)
    except (OSError, RuntimeError, ValueError, StopIteration) as error:
        raise WorkflowError("无法读取成片时长或规格。") from error


def shorten_video(source, target, duration):
    speed = duration / MAX_VIDEO_SECONDS
    ffmpeg("-i", source, "-vf", f"setpts=(PTS-STARTPTS)/{speed:.12f}", "-af", f"atempo={speed:.12f}",
           "-t", MAX_VIDEO_SECONDS, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-threads", 2, "-movflags", "+faststart", target)
    seconds = video_metadata(target)["duration"]
    if not 0 < seconds <= MAX_VIDEO_SECONDS:
        raise WorkflowError(f"成片未通过 {MAX_VIDEO_SECONDS} 秒时长校验。")
    return seconds


def encrypted_settings(name):
    if win32crypt is not None:
        try:
            encrypted = (DATA / f"{name}.dpapi").read_bytes()
            _, contents = win32crypt.CryptUnprotectData(encrypted, None, None, None, 1)
            values = json.loads(contents)
            if isinstance(values, dict):
                return values
        except (OSError, ValueError, WindowsCryptoError):
            pass
    return {}


def save_encrypted_settings(name, description, values):
    if win32crypt is None:
        raise WorkflowError("此环境无法保存加密配置。请通过服务进程的环境变量配置。")
    encrypted = win32crypt.CryptProtectData(json.dumps(values).encode(), description, None, None, None, 1)
    with tempfile.NamedTemporaryFile(dir=DATA, prefix=f"{name}-", delete=False) as pending:
        draft = Path(pending.name)
    try:
        draft.write_bytes(encrypted)
        draft.replace(DATA / f"{name}.dpapi")
    finally:
        draft.unlink(missing_ok=True)


def ark_settings():
    saved = encrypted_settings("seedance")
    if "api_key" in saved and "model" in saved:
        return saved["api_key"], saved["model"]
    return os.getenv("ARK_API_KEY", "").strip(), os.getenv("ARK_VIDEO_MODEL", "").strip()


def save_ark_settings(api_key, model):
    save_encrypted_settings("seedance", "内容发布台 Seedance", {"api_key": api_key, "model": model})


def ark_enabled():
    return all(ark_settings())


def ark_video(frame, path, remote_id, save_remote):
    api_key, model = ark_settings()
    if not api_key or not model:
        raise WorkflowError("火山方舟视频生成缺少账号配置。")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if not remote_id:
        encoded = base64.b64encode(frame.read_bytes()).decode("ascii")
        request = {
            "model": model,
            "content": [
                {"type": "text", "text": "女装商品实拍展示。镜头缓慢推进，保持图中的款式、颜色、纹理和比例。不要新增文字、人物或配饰。"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
            ],
            "ratio": "9:16", "resolution": "720p", "duration": 8, "watermark": True,
        }
        try:
            response = read_json(ARK_URL, body=json.dumps(request).encode(), headers=headers)
            remote_id = response["id"]
            if not isinstance(remote_id, str) or not remote_id:
                raise ValueError()
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise WorkflowError("方舟拒绝授权，请检查 API Key 和该模型的调用权限。") from error
            if error.code == 404:
                raise WorkflowError("方舟找不到该模型，请核对已开通的模型 ID 或接入点 ID。") from error
            if 400 <= error.code < 500 and error.code != 408:
                raise WorkflowError(f"火山方舟拒绝了生成请求（HTTP {error.code}）。") from error
            raise SubmissionUnknown("火山方舟生成请求结果待核对。") from error
        except (OSError, ValueError, KeyError, TypeError, WorkflowError) as error:
            raise SubmissionUnknown("火山方舟生成请求结果待核对。") from error
        save_remote(remote_id)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            result = read_json(f"{ARK_URL}/{urllib.parse.quote(remote_id, safe='')}", headers=headers)
            status = result.get("status")
            if status == "succeeded":
                url = permitted_url(result["content"]["video_url"], ("volces.com", "volccdn.com",
                                    *os.getenv("ARK_VIDEO_HOSTS", "").lower().split()))
                path.write_bytes(read_request(url, limit=VIDEO_LIMIT, timeout=90))
                return
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise WorkflowError("视频暂时无法取回，重试会继续查询原生成任务。") from error
        if status in {"failed", "cancelled", "expired"}:
            save_remote("")
            raise WorkflowError(f"火山方舟生成任务已结束（{status}）。请确认模型权限和图片要求。")
        time.sleep(5)
    raise WorkflowError("火山方舟仍在生成，重试会继续查询原生成任务。")


def guanghe_service_origin(url):
    if not isinstance(url, str) or not re.fullmatch(r"[!-~]{1,2048}", url) or any(c in url for c in ("\\", "#")):
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname and parsed.username is None and parsed.password is None:
            port = parsed.port
            if port != 0:
                return parsed.hostname, port or 443
    except ValueError:
        pass
    return None


def guanghe_settings():
    env_url = os.getenv("GUANGHE_PUBLISH_URL", "").strip()
    env_token = os.getenv("GUANGHE_PUBLISH_TOKEN", "")
    managed = bool(guanghe_service_origin(env_url) and env_token)
    if managed:
        saved = {"publish_url": env_url, "token": env_token, "status_url": os.getenv("GUANGHE_STATUS_URL", "").strip()}
    else:
        saved = encrypted_settings("guanghe")
    url, status_url, token = (saved.get(key, "") for key in ("publish_url", "status_url", "token"))
    if not guanghe_service_origin(url) or not isinstance(token, str) or not token:
        url, status_url, token = "", "", ""
    return {"publish_url": url, "status_url": status_url if guanghe_service_origin(status_url) else "",
            "token": token, "managed_by_environment": managed}


def publisher(channel):
    if channel == "guanghe":
        settings = guanghe_settings()
        return (settings["publish_url"], settings["token"]) if settings["publish_url"] else None
    name = CHANNELS[channel][1]
    if not name:
        return None
    url = os.getenv(f"{name}_PUBLISH_URL", "").strip()
    token = os.getenv(f"{name}_PUBLISH_TOKEN", "")
    if url and token and url.startswith("https://"):
        return url, token
    return None


def make_package(job, work, product, generator):
    video = work / "video.mp4"
    seconds = video_metadata(video)["duration"]
    if seconds > MAX_VIDEO_SECONDS:
        capped = video.with_name("video-capped.mp4")
        try:
            seconds = shorten_video(video, capped, seconds)
            capped.replace(video)
        finally:
            capped.unlink(missing_ok=True)
    if not 0 < seconds <= MAX_VIDEO_SECONDS:
        raise WorkflowError(f"成片未通过 {MAX_VIDEO_SECONDS} 秒时长校验。")
    manifest = {
        "task_id": job["id"], "product_id": job["product_id"], "channel": job["channel"],
        "channel_label": CHANNELS[job["channel"]][0], "generator": generator,
        "ai_generated": generator in {"seedance", "jimeng"},
        **product, "duration_seconds": seconds,
    }
    manifest["caption"] = f"{product['title']}｜款式展示"
    with zipfile.ZipFile(work / "package.zip.tmp", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr("文案.txt", manifest["caption"] + "\n")
        archive.write(work / "cover.jpg", "cover.jpg")
        archive.write(work / "video.mp4", "video.mp4")
    (work / "package.zip.tmp").replace(work / "package.zip")


def submit_package(job, package, connection):
    url, token = connection
    body = package.read_bytes()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/zip",
        "Idempotency-Key": job["id"],
        "X-Product-Id": job["product_id"],
        "X-Content-Channel": job["channel"],
        "X-Content-Signature": hmac.new(token.encode(), body, hashlib.sha256).hexdigest(),
    }
    try:
        receipt = read_json(url, body=body, headers=headers, timeout=90)
        reference = receipt.get("receipt_id")
        outcome = receipt.get("status")
        if not isinstance(reference, str) or not reference.strip() or outcome not in {"submitted", "published", "rejected"}:
            raise ValueError()
        return outcome, reference[:160]
    except (OSError, ValueError, TypeError, AttributeError, WorkflowError) as error:
        raise SubmissionUnknown("渠道未返回可核对的凭证，请先查询平台结果。") from error


def guanghe_exchange(job, body, content_type, url, token, *, querying=False):
    headers = {
        "Authorization": f"Bearer {token}", "Content-Type": content_type,
        "Idempotency-Key": job["id"], "X-Shop-Id": job["shop_id"],
        "X-Product-Id": job["product_id"], "X-Content-Channel": "guanghe",
        "X-Content-Signature": hmac.new(token.encode(), body, hashlib.sha256).hexdigest(),
    }
    try:
        result = read_json(url, body=body, headers=headers, timeout=15 if querying else 90)
        receipt, status = result.get("receipt_id"), result.get("status")
        if (result.get("task_id") != job["id"] or result.get("shop_id") != job["shop_id"]
                or result.get("product_id") != job["product_id"]
                or not isinstance(receipt, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", receipt)
                or job["receipt"] and receipt != job["receipt"]
                or status not in ("submitted", "published", "rejected")):
            raise ValueError("Invalid Guanghe receipt")
        return status, receipt
    except (OSError, ValueError, TypeError, AttributeError, WorkflowError) as error:
        raise SubmissionUnknown("光合服务未返回可核对的作品 ID 和状态，请先回查本次提交结果。") from error


def guanghe_package(package, job, caption):
    """Stamp the confirmed shop and caption on the copy sent to the publisher."""
    body = io.BytesIO()
    with zipfile.ZipFile(package) as source, zipfile.ZipFile(body, "w", compression=zipfile.ZIP_DEFLATED) as target:
        manifest = json.loads(source.read("manifest.json"))
        if (manifest.get("task_id") != job["id"] or manifest.get("product_id") != job["product_id"]
                or manifest.get("channel") != "guanghe"):
            raise ValueError("Unexpected Guanghe manifest")
        manifest.update(shop_id=job["shop_id"], shop=job["shop"], caption=caption)
        target.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        target.writestr("文案.txt", caption)
        for name in ("video.mp4", "cover.jpg"):
            target.writestr(name, source.read(name))
    return body.getvalue()
