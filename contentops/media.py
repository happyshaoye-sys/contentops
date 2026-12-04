"""成片渲染、封面与发布包制作（本机 FFmpeg，零模型费用通道）。"""

from __future__ import annotations

import json
import os
import subprocess
import zipfile
from contextlib import closing
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageOps

from . import const, db


class MediaError(Exception):
    pass


def ffmpeg(*args, timeout=600):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        timeout=timeout, creationflags=flags,
    )


def run(*args, timeout=600):
    result = ffmpeg(*args, timeout=timeout)
    if result.returncode != 0:
        message = (result.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        raise MediaError(message[-1][:300] if message else "FFmpeg 执行失败")
    return result


FRAMINGS = ("full", "center_zoom", "upper", "lower", "left", "right")
FRAMING_LABEL = {
    "full": "整图",
    "center_zoom": "中心特写",
    "upper": "上半身区",
    "lower": "下摆细节",
    "left": "左侧细节",
    "right": "右侧细节",
}


def _crop_region(image: Image.Image, framing: str) -> Image.Image:
    """按取景方式裁剪原图，让同一批素材也能产出不同画面的成片。"""
    width, height = image.size
    if framing == "center_zoom":
        return image.crop((int(width * 0.15), int(height * 0.15), int(width * 0.85), int(height * 0.85)))
    if framing == "upper":
        return image.crop((0, 0, width, int(height * 0.62)))
    if framing == "lower":
        return image.crop((0, int(height * 0.38), width, height))
    if framing == "left":
        return image.crop((0, 0, int(width * 0.62), height))
    if framing == "right":
        return image.crop((int(width * 0.38), 0, width, height))
    return image


def prepare_frame(image: Image.Image, path: Path, width: int, height: int, mode: str = "cover", framing: str = "full"):
    """把商品图铺进目标画幅：cover 裁切填满，contain 留边。"""
    canvas = Image.new("RGB", (width, height), "#f4f2ee")
    if mode == "contain":
        photo = ImageOps.contain(image.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
        canvas.paste(photo, ((width - photo.width) // 2, (height - photo.height) // 2))
    else:
        photo = ImageOps.fit(_crop_region(image.convert("RGB"), framing), (width, height), Image.Resampling.LANCZOS)
        canvas.paste(photo, (0, 0))
    canvas.save(path, quality=94)


def render_clip(frame: Path, target: Path, seconds: float, motion: str, width: int, height: int, fps: int):
    frames = max(8, int(round(seconds * fps)))
    overscan = 1.12
    base = f"scale={int(width * overscan)}:{int(height * overscan)}:force_original_aspect_ratio=increase,crop={int(width * overscan)}:{int(height * overscan)}"
    if motion == "pan_lr":
        zoom = "z='1.08':x='(iw-iw/zoom)*on/%d':y='(ih-ih/zoom)/2'" % frames
    elif motion == "pan_rl":
        zoom = "z='1.08':x='(iw-iw/zoom)*(1-on/%d)':y='(ih-ih/zoom)/2'" % frames
    elif motion == "zoom_out":
        zoom = "z='if(lte(zoom,1.0),1.14,max(1.001,zoom-0.0014))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
    elif motion == "tilt_up":
        zoom = "z='1.08':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)*(1-on/%d)'" % frames
    else:
        zoom = "z='if(lte(zoom,1.0),1.0,min(1.14,zoom+0.0012))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
    graph = f"{base},zoompan={zoom}:d={frames}:s={width}x{height}:fps={fps},format=yuv420p"
    try:
        run("-i", frame, "-vf", graph, "-frames:v", frames, "-an", "-c:v", "libx264",
            "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-threads", 4, target)
    except MediaError:
        # 运镜滤镜失败时退回静态帧，保证成片仍可产出（运镜差异随查重记录标注）
        run("-loop", 1, "-framerate", fps, "-i", frame, "-t", f"{seconds:.3f}",
            "-vf", f"scale={width}:{height},format=yuv420p", "-frames:v", frames, "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-threads", 4, target)


def bgm_path(audio_code: str):
    if audio_code == "silent":
        return None
    folder = db.DATA / "bgm"
    if not folder.is_dir():
        return None
    files = sorted(path for path in folder.iterdir() if path.suffix.lower() in (".mp3", ".m4a", ".wav", ".aac"))
    if not files:
        return None
    if audio_code == "bgm_warm":
        files = list(reversed(files))
    return files[0]


def render(work: Path, plan, *, width: int, height: int, fps: int, audio_code: str, seconds: int) -> dict:
    """按帧计划渲染成片，返回元信息。"""
    work.mkdir(parents=True, exist_ok=True)
    clips = []
    for index, entry in enumerate(plan):
        image, seconds_frame, motion = entry[0], entry[1], entry[2]
        framing = entry[3] if len(entry) > 3 else "full"
        frame_path = work / f"frame-{index}.jpg"
        prepare_frame(image, frame_path, width, height, "cover", framing)
        clip = work / f"clip-{index}.mp4"
        render_clip(frame_path, clip, seconds_frame, motion, width, height, fps)
        clips.append(clip)
    listing = work / "clips.txt"
    listing.write_text("\n".join(f"file '{clip.name}'" for clip in clips), encoding="utf-8")
    silent_video = work / "video-silent.mp4"
    run("-f", "concat", "-safe", 1, "-i", listing, "-c", "copy", silent_video)

    video = work / "video.mp4"
    music = bgm_path(audio_code)
    if music is not None:
        try:
            run("-i", silent_video, "-stream_loop", -1, "-i", music, "-shortest",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", video)
        except MediaError:
            video.write_bytes(silent_video.read_bytes())
            music = None
    else:
        video.write_bytes(silent_video.read_bytes())

    cover_source = plan[0][0]
    prepare_frame(cover_source, work / "cover.jpg", width, height, "contain")
    for temp in [*work.glob("frame-*.jpg"), *work.glob("clip-*.mp4"), listing, silent_video]:
        temp.unlink(missing_ok=True)
    meta = probe(video)
    if meta["width"] != width or meta["height"] != height:
        raise MediaError(f"成片尺寸 {meta['width']}×{meta['height']} 与目标 {width}×{height} 不一致")
    if meta["duration"] <= 0 or abs(meta["duration"] - seconds) > 1.0:
        raise MediaError(f"成片时长 {meta['duration']:.2f} 秒与目标 {seconds} 秒偏差过大")
    return {"video": video, "cover": work / "cover.jpg", "meta": meta, "audio": "bgm" if music else "silent"}


def probe(path: Path) -> dict:
    try:
        with closing(imageio_ffmpeg.read_frames(str(path))) as frames:
            meta = next(frames)
        width, height = meta["size"]
        return {"width": int(width), "height": int(height), "duration": float(meta.get("duration") or 0),
                "fps": float(meta.get("fps") or 0), "bytes": path.stat().st_size}
    except (StopIteration, OSError, RuntimeError, ValueError) as error:
        raise MediaError("无法读取成片元信息") from error


def make_package(task, work: Path, meta: dict) -> Path:
    """发布包：成片 + 封面 + 文案 + 可审计 manifest。"""
    package = work / "package.zip"
    manifest = {
        "task_id": task["id"],
        "shop_id": task["shop_id"],
        "product_id": task["product_id"],
        "style_code": task["style_code"],
        "module": task["module"],
        "position_type": task["position_type"],
        "spec_id": task["spec_id"],
        "publish_channel": task["publish_channel"],
        "generator": task["generator"],
        "ai_generated": task["generator"] in ("jimeng", "seedance"),
        "ai_label": bool(task["ai_label"]),
        "caption": task["caption"],
        "tags": json.loads(task["tags"] or "[]"),
        "linked_products": json.loads(task["product_ids"] or "[]"),
        "variant": json.loads(task["variant_config"] or "{}"),
        "spec_applied": {"ratio": task["ratio"], "width": meta["width"], "height": meta["height"],
                         "duration": meta["duration"]},
        "audio": meta["audio"],
        "title": task["title"],
        "created_at": db.now(),
    }
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr("文案.txt", f"{task['caption']}\n\n标签：{' #'.join(manifest['tags'])}\n")
        archive.write(work / "cover.jpg", "cover.jpg")
        archive.write(work / "video.mp4", "video.mp4")
    return package


def digest(path: Path) -> str:
    import hashlib

    hasher = hashlib.sha256()
    with path.open("rb") as content:
        for chunk in iter(lambda: content.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def load_image(path: Path) -> Image.Image:
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        if min(image.size) < 200:
            raise MediaError("素材图片尺寸过小")
        image.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
        return image.copy()
