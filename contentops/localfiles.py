"""本地素材文件夹扫描：列出图片/视频，并按需生成缩略图（视频取首帧）。

用途：素材中心新增的「本地文件夹扫描」——运营把素材放在任意盘符目录里，
在网页上填路径点扫描，就能看到缩略图 + 文件名 + 所在路径，勾选后复制路径。

只读：不移动、不改名、不删除任何文件；缩略图缓存写在 data/tmp/local-thumbs/。
路径限制：必须是绝对路径且是已存在的目录；只列白名单扩展名。
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

from . import db

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
MAX_FILES = 800
THUMB_DIR = db.DATA / "tmp" / "local-thumbs"


class ScanError(ValueError):
    """路径不合法 / 不存在 / 不是目录。"""


def _folder(path: str) -> Path:
    text = str(path or "").strip().strip('"').strip("'")
    if not text:
        raise ScanError("请填写文件夹路径")
    folder = Path(text).expanduser()
    if not folder.is_absolute():
        raise ScanError("请填写绝对路径，例如 E:\\素材\\1204")
    if not folder.exists():
        raise ScanError(f"路径不存在：{folder}")
    if not folder.is_dir():
        raise ScanError(f"这不是文件夹：{folder}")
    return folder


def scan(path: str, recursive: bool = False, limit: int = MAX_FILES, *, kind: str = "") -> dict:
    """列出目录下的图片与视频（按文件名排序），带相对路径与体积。"""
    folder = _folder(path)
    if kind not in ("", "image", "video"):
        raise ScanError("素材类型必须是 image 或 video")
    limit = max(1, min(int(limit or MAX_FILES), 5000))
    files = []
    truncated = False
    iterator = folder.rglob("*") if recursive else folder.glob("*")
    for item in iterator:
        try:
            if not item.is_file():
                continue
        except OSError:
            continue
        suffix = item.suffix.lower()
        if suffix in IMAGE_EXT:
            file_kind = "image"
        elif suffix in VIDEO_EXT:
            file_kind = "video"
        else:
            continue
        if kind and file_kind != kind:
            continue
        try:
            stat = item.stat()
        except OSError:
            continue
        if len(files) >= limit:
            truncated = True
            break
        files.append({
            "name": item.name,
            "path": str(item),
            "rel": str(item.relative_to(folder)) if item != folder else item.name,
            "kind": file_kind,
            "size": int(stat.st_size),
            "mtime": int(stat.st_mtime),
        })
    files.sort(key=lambda row: (row["rel"].lower()))
    return {
        "folder": str(folder),
        "count": len(files),
        "truncated": truncated,
        "limit": limit,
        "images": sum(1 for row in files if row["kind"] == "image"),
        "videos": sum(1 for row in files if row["kind"] == "video"),
        "files": files,
    }


def _cache_path(path: Path, size: int) -> Path:
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    try:
        stamp = int(path.stat().st_mtime)
    except OSError:
        stamp = 0
    digest = hashlib.sha1(f"{path}|{stamp}|{size}".encode("utf-8")).hexdigest()[:20]
    return THUMB_DIR / f"{digest}.jpg"


def thumbnail(path: str, size: int = 168) -> Path:
    """返回缩略图文件路径（图片直接缩、视频抽第 0.5 秒一帧）。失败抛 ScanError。"""
    file = Path(str(path or "").strip())
    if not file.is_absolute() or not file.is_file():
        raise ScanError("文件不存在或路径不合法")
    suffix = file.suffix.lower()
    if suffix not in IMAGE_EXT and suffix not in VIDEO_EXT:
        raise ScanError("不是受支持的图片/视频类型")
    cache = _cache_path(file, size)
    if cache.is_file() and cache.stat().st_size > 0:
        return cache
    if suffix in IMAGE_EXT:
        _thumb_image(file, cache, size)
    else:
        _thumb_video(file, cache, size)
    return cache


def _thumb_image(source: Path, target: Path, size: int) -> None:
    from PIL import Image

    try:
        with Image.open(source) as image:
            image = image.convert("RGB")
            image.thumbnail((size, size), Image.LANCZOS)
            image.save(target, "JPEG", quality=82, optimize=True)
    except Exception as error:  # noqa: BLE001
        raise ScanError(f"缩略图生成失败：{str(error)[:80]}") from error


def _thumb_video(source: Path, target: Path, size: int) -> None:
    """视频取首帧当缩略图（用 imageio-ffmpeg 自带的可执行文件）。"""
    try:
        import imageio_ffmpeg
    except Exception as error:  # noqa: BLE001
        raise ScanError("没装 imageio-ffmpeg，视频缩略图不可用") from error
    executable = imageio_ffmpeg.get_ffmpeg_exe()
    command = [executable, "-y", "-ss", "0.5", "-i", str(source), "-frames:v", "1",
               "-vf", f"scale={size}:-2", "-q:v", "4", str(target)]
    try:
        result = subprocess.run(command, capture_output=True, timeout=40,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as error:  # noqa: BLE001
        raise ScanError(f"抽帧失败：{str(error)[:80]}") from error
    if result.returncode != 0 or not target.is_file():
        detail = (result.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        raise ScanError(f"抽帧失败：{(detail[-1] if detail else '未知原因')[:100]}")


def preview(path: str) -> Path:
    """原图/原视频（预览用）；只允许白名单扩展名。"""
    file = Path(str(path or "").strip())
    if not file.is_absolute() or not file.is_file():
        raise ScanError("文件不存在或路径不合法")
    suffix = file.suffix.lower()
    if suffix not in IMAGE_EXT and suffix not in VIDEO_EXT:
        raise ScanError("不是受支持的图片/视频类型")
    return file


def copy_to_clipboard_targets(paths) -> list[str]:
    """占位：前端直接复制字符串；后端只做去重与存在性过滤，返回可复制的规范路径。"""
    out = []
    for item in paths or []:
        text = str(item or "").strip()
        if not text:
            continue
        file = Path(text)
        if file.is_absolute() and file.exists() and text not in out:
            out.append(str(file))
    return out
