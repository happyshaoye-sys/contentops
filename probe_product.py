"""List primary and description image links from an authorized product response."""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

from workflow import (
    IMAGE_HOSTS, DetailImages, WorkflowError, catalog, lookup_taobao, permitted_url, top_enabled,
)


def product_id(value):
    value = value.strip()
    if not value.isdecimal():
        try:
            url = urlsplit(value)
        except ValueError:
            raise argparse.ArgumentTypeError("请输入商品 ID 或标准天猫商品链接。") from None
        if url.scheme == "https" and url.netloc == "detail.tmall.com" and url.path == "/item.htm":
            ids = parse_qs(url.query).get("id", [])
            value = ids[0] if len(ids) == 1 else ""
    if not re.fullmatch(r"[0-9]{6,20}", value):
        raise argparse.ArgumentTypeError("请输入商品 ID 或标准天猫商品链接。")
    return value


def saved_response(path, expected_id):
    with path.open("rb") as source:
        limit = 8 * 1024 * 1024
        payload = source.read(limit + 1)
    if len(payload) > limit:
        raise WorkflowError("响应文件超过 8 MB。")
    item = json.loads(payload.decode("utf-8-sig"))
    for key in ("item_seller_get_response", "data", "item"):
        if isinstance(item, dict) and isinstance(item.get(key), dict):
            item = item[key]
    keys = ("num_iid", "product_id", "item_id", "itemId")
    response_ids = {str(item[key]) for key in keys if key in item} if isinstance(item, dict) else set()
    if response_ids != {expected_id}:
        raise WorkflowError("没有找到与输入 ID 一致的商品响应。请检查是否选了商品响应 JSON。")

    gallery = item.get("item_imgs")
    entries = gallery.get("item_img") if isinstance(gallery, dict) else None
    primary = [item.get("pic_url")]
    if isinstance(entries, list):
        rows = [entry for entry in entries if isinstance(entry, dict)]
        rows.sort(key=lambda row: int(row["position"]) if str(row.get("position", "")).isdecimal() else 999)
        primary.extend(row.get("url") for row in rows)
    if isinstance(item.get("main_images"), list):
        primary.extend(item["main_images"])

    description = DetailImages()
    for field in ("desc", "wireless_desc"):
        if isinstance(item.get(field), str):
            description.feed(item[field])
    if isinstance(item.get("detail_images"), list):
        description.urls.extend(item["detail_images"])
    return {"images": primary, "detail_images": description.urls}


def image_links(values, excluded_name, seen):
    links = []
    for value in values:
        if not isinstance(value, str):
            continue
        value = value.strip()
        if value.startswith("//"):
            value = "https:" + value
        elif value.startswith("http://"):
            value = "https://" + value[7:]
        try:
            url = urlsplit(permitted_url(value, IMAGE_HOSTS))
        except (ValueError, WorkflowError):
            continue
        path = re.sub(r"(\.(?:jpe?g|png|webp))_.+$", r"\1", unquote(url.path), flags=re.IGNORECASE)
        if not path or path in seen or path.rsplit("/", 1)[-1] == excluded_name:
            continue
        seen.add(path)
        links.append(urlunsplit((url.scheme, url.netloc, url.path, "", "")))
    return links


def main():
    parser = argparse.ArgumentParser(description="检查商品主图和详情图链接。")
    parser.add_argument("product", type=product_id, help="商品 ID 或天猫商品链接")
    parser.add_argument("--response", type=Path, help="已保存的商品响应 JSON。此模式不访问网络。")
    args = parser.parse_args()
    try:
        if args.response:
            item = saved_response(args.response, args.product)
        else:
            if not top_enabled():
                raise WorkflowError("淘宝开放平台授权尚未配置。也可以用 --response 检查已保存的商品响应。")
            item = lookup_taobao(args.product, basic=True)
        excluded_name = catalog().get(args.product, {}).get("excluded_photo", "")
    except WorkflowError as error:
        parser.exit(2, f"{error}\n")
    except (OSError, ValueError):
        parser.exit(2, "无法读取文件，请确认它是 UTF-8 编码的商品响应 JSON。\n")

    seen = set()
    main_images = image_links(item.get("images", []), excluded_name, seen)
    detail_images = image_links(item.get("detail_images", []), excluded_name, seen)
    print(json.dumps({
        "product_id": args.product,
        "main_count": len(main_images), "main_images": main_images,
        "detail_count": len(detail_images), "detail_images": detail_images,
    }, indent=2))
    return 0 if main_images or detail_images else 1


if __name__ == "__main__":
    sys.exit(main())
