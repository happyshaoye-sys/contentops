"""即梦（dreamina-canvas CLI）图生图封装：给买家秀出 4 张套图用。

实测命令链（2026-11-30）：
  1) 主图登记为资源
       dreamina-canvas resource upload --project-id <proj> --source-url <url> --type image
       → data.resourceId
  2) 图生图
       dreamina-canvas node create image --project-id <proj> --mode i2i --model seedream_4.7
         --title <t> --prompt <p> --ratio 3:4 --resolution 2K --count N --ref res:<rid>
         --run --wait --timeout 4m
       → data.submission.resources[].resourceId，data.quote.maxCredits
  3) 下载
       dreamina-canvas resource download <rid> --project-id <proj> -o <path>
       → data.path / data.contentType（注意：扩展名可能与实际内容不符，按 contentType 存）

注意：`--run` 时引用只能是 res:<id> 或 node:<id>，**不能传 uri:**（dry-run 不报，真跑会报
"Generation reference type uri is not supported when saving a node"）。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
BINARY = ROOT / "tools" / "jimeng-canvas" / "bin" / "dreamina-canvas.exe"
DEFAULT_MODEL = "seedream_4.7"
DEFAULT_RATIO = "3:4"
DEFAULT_RESOLUTION = "2K"
# prompt 字数上限（2026-12-21 从 2000 提到 2600；2026-12-22 运营「直接把字数改到 3000」提到 3000）。
# 原来 2000：12-21 那 12 篇模特款 2097~2167 字，每篇被砍 97~167 字，正好砍掉整段中文否定清单
# （不要文字/水印/促销贴纸）——那是当初特意用中文写的一条。
# 用 `dreamina-canvas node create image --dry-run` 试过：本地校验对 2167 字的 prompt 放行（ok:true），
# 说明 2000 是我们自己设的保险值，不是服务端报错。
# 2600 这段在线上真出过图（实测 2543 字成功）；3000 还没真跑过——
# 万一服务端报参数错误，把这里调回 2600 即可（buyershow._fit_prompt 会自动按新上限重新降级）。
PROMPT_LIMIT = 3000


class JimengError(RuntimeError):
    def __init__(self, message, code=None, reason="", request_id=""):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.request_id = request_id


def _cli(*arguments, timeout=240):
    """跑 CLI 并解析 schemaVersion=2 的回执（错误抛 JimengError）。"""
    if not BINARY.is_file():
        raise JimengError("项目里没有即梦 CLI：tools/jimeng-canvas/bin/dreamina-canvas.exe")
    try:
        result = subprocess.run(
            [str(BINARY), *arguments, "--profile", "default", "--region", "cn",
             "--format", "json", "--non-interactive"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as error:
        raise JimengError(f"即梦 CLI 超时（{timeout}s）：{' '.join(arguments[:3])}") from error
    except OSError as error:
        raise JimengError(f"无法启动即梦 CLI：{error}") from error

    document = None
    for stream in (result.stdout, result.stderr):
        for line in reversed(stream.decode("utf-8", errors="replace").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict) and parsed.get("schemaVersion") == "2" \
                    and parsed.get("event") is None:
                document = parsed
                break
        if document:
            break
    if document is None:
        raise JimengError("即梦 CLI 没返回可解析的回执")
    if document.get("ok") is not True:
        error = document.get("error") or {}
        diagnostics = error.get("diagnostics") or []
        detail = "; ".join(str(item.get("detail") or "") for item in diagnostics)[:200]
        raise JimengError(
            f"即梦报错：{error.get('message') or '未知'} {detail}".strip(),
            code=error.get("code"), request_id=str((document.get("meta") or {}).get("requestId") or ""))
    data = document.get("data")
    return data if isinstance(data, dict) else {}


def project_id():
    """当前画布项目 ID（所有节点都写进这个项目）。"""
    data = _cli("canvas", "current", timeout=60)
    canvas = ((data.get("currentCanvas") or {}).get("canvas") or {})
    value = str(canvas.get("projectId") or "")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", value):
        raise JimengError("即梦当前画布没有项目 ID（先在即梦里打开一个画布）")
    return value


def list_projects() -> list[dict]:
    """列出账号下所有画布：{project_id, name, updated_at}。"""
    data = _cli("canvas", "ls", timeout=120)
    items = data.get("items") or ((data.get("data") or {}).get("items") or [])
    rows = []
    for item in items:
        project = str(item.get("projectId") or "")
        if project:
            rows.append({"project_id": project, "name": str(item.get("name") or ""),
                         "updated_at": int(item.get("updatedAt") or 0)})
    return rows


def project_by_name(name: str) -> str:
    """按画布名找项目 ID（找不到返回空串）。

    用途：买家秀要在自己的画布（如 `Image test`）里出图，和生图中心分开，
    这样两边的节点、产物、积分记录不会混在一个画布里。
    """
    wanted = str(name or "").strip().lower()
    if not wanted:
        return ""
    rows = list_projects()
    for row in rows:
        if row["name"].strip().lower() == wanted:
            return row["project_id"]
    return ""


def auth_ok():
    try:
        data = _cli("auth", "status", timeout=30)
    except JimengError:
        return False
    return bool(data.get("loggedIn"))


def upload_reference(source, project=None, name="买家秀主图"):
    """把主图登记成即梦资源：source 可以是本地路径或公网 URL。返回 resourceId。"""
    project = project or project_id()
    source = str(source)
    arguments = ["resource", "upload", "--project-id", project, "--type", "image", "--name", name[:40]]
    if source.startswith(("http://", "https://")):
        arguments += ["--source-url", source]
    else:
        path = Path(source)
        if not path.is_file():
            raise JimengError(f"找不到主图文件：{source}")
        arguments += ["--file", str(path)]
    data = _cli(*arguments, timeout=180)
    resource_id = str(data.get("resourceId") or "")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", resource_id):
        raise JimengError("即梦上传没有返回 resourceId")
    return resource_id


def generate(prompt, resource_id="", *, count=4, model=DEFAULT_MODEL, ratio=DEFAULT_RATIO,
             resolution=DEFAULT_RESOLUTION, title="买家秀", project=None, timeout=300, refs=None):
    """图生图一次出 count 张，返回 {resource_ids, max_credits, submit_id}。

    resource_id 为空时走**文生图**（t2i）：不给参考图，脸只由提示词决定。
    refs：多个参考资源（A 管商品、B 管人物）。CLI 的 `--ref` 是可重复的 strings
    （`dreamina-canvas node create image --help`：可重复传入），所以能传多个；
    **效果没在真机验证过**，只由 buyershow 的 `buyershow_reference_mode=dual` 试产开关打开。
    """
    project = project or project_id()
    prompt = str(prompt or "").strip()
    if not prompt:
        raise JimengError("prompt 不能为空")
    resource_id = str(resource_id or "")
    refs = [str(item) for item in (refs or []) if str(item or "")]
    if resource_id and resource_id not in refs:
        refs.insert(0, resource_id)
    arguments = [
        "node", "create", "image",
        "--project-id", project,
        "--mode", "i2i" if refs else "t2i",
        "--model", model,
        "--title", str(title)[:60],
        "--prompt", prompt[:PROMPT_LIMIT],
        "--ratio", ratio,
        "--resolution", resolution,
        "--count", str(int(count)),
        "--run", "--wait",
        "--timeout", f"{max(60, int(timeout))}s",
    ]
    for ref in refs:
        arguments += ["--ref", f"res:{ref}"]
    data = _cli(*arguments, timeout=int(timeout) + 60)
    submission = data.get("submission") or {}
    resources = [str(item.get("resourceId")) for item in (submission.get("resources") or [])
                 if item.get("resourceId")]
    state = str(submission.get("state") or "")
    if state != "succeeded" or not resources:
        raise JimengError(f"即梦生成未成功（state={state or '未知'}，产出 {len(resources)} 张）")
    quote = data.get("quote") or {}
    return {"resource_ids": resources, "max_credits": int(quote.get("maxCredits") or 0),
            "submit_id": str(submission.get("submitId") or ""),
            "node_id": str((data.get("node") or {}).get("nodeId") or "")}


def download(resource_id, target, project=None):
    """下载产物到本地；扩展名按服务端 contentType 纠正（2K 图是 png，视频是 mp4）。"""
    project = project or project_id()
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = _cli("resource", "download", str(resource_id), "--project-id", project,
                "-o", str(target), timeout=600)
    stored = Path(str(data.get("path") or target))
    content_type = str(data.get("contentType") or "")
    # 视频下载回执里没有 contentType（实测），这时**保留调用方给的扩展名**
    suffix = ""
    if "mp4" in content_type:
        suffix = ".mp4"
    elif "webm" in content_type:
        suffix = ".webm"
    elif "quicktime" in content_type or "mov" in content_type:
        suffix = ".mov"
    elif "png" in content_type:
        suffix = ".png"
    elif "webp" in content_type:
        suffix = ".webp"
    elif content_type:
        suffix = ".jpg"
    final = stored.with_suffix(suffix) if suffix else stored
    if stored != final and stored.is_file():
        if final.is_file():
            final.unlink()
        stored.rename(final)
    if not final.is_file():
        raise JimengError(f"下载失败：{final}")
    return {"path": final, "bytes": int(data.get("size") or final.stat().st_size),
            "sha256": str(data.get("sha256") or ""), "content_type": content_type}


def run_dir(name):
    """不建目录，只算路径（恢复侧要用）。"""
    return ROOT / "data" / "output" / "buyershow" / str(name or "")


def make_run_dir(name):
    folder = ROOT / "data" / "output" / "buyershow" / str(name or uuid4().hex[:12])
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def probe_models():
    """列出图片模型（调试用）。"""
    data = _cli("model", "ls", "--type", "image", "--refresh", timeout=90)
    return [{"model": item.get("model"), "name": item.get("displayName"),
             "modes": [mode.get("name") for mode in (item.get("modes") or [])]}
            for item in (data.get("items") or [])]


if __name__ == "__main__":  # 手工冒烟：python -m contentops.jimeng_image
    print("auth:", auth_ok())
    print("project:", project_id())
    started = time.time()
    ref = upload_reference("https://gw.alicdn.com/imgextra/O1CN01DA2pFJmHNBK2vHAO_!!2216480708602-0-picasso.jpg")
    print("ref:", ref)
    result = generate("The exact product on a wooden table; casual phone still-life photo",
                      ref, count=1)
    print("gen:", result, f"{time.time() - started:.0f}s")
    folder = make_run_dir("smoke")
    for index, rid in enumerate(result["resource_ids"], 1):
        print("download:", download(rid, folder / f"img-{index}.jpg"))
