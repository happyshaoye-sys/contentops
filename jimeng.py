"""Official Dreamina Canvas CLI adapter. Only public IDs leave the adapter."""

import hashlib
import json
import os
import re
import secrets
import subprocess
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

import workflow as flow


MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,127}\Z")
NODE_PREFIX = "0123456789abcdefghjkmnpqrstvwxyz"
PROMPT = "以商品原图为首帧。保留服饰的颜色、剪裁、纹理和商品身份，缓慢运镜，清楚展示商品，不增加文字或替换商品。"


class JimengError(Exception):
    def __init__(self, message, *, code=None, reason="", request_id="", uncertain=False):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.request_id = request_id
        self.uncertain = uncertain


def executable():
    return flow.ROOT / "tools" / "jimeng-canvas" / "bin" / "dreamina-canvas.exe"


def cli(*arguments, timeout=45, mutating=False):
    binary = executable()
    if not binary.is_file():
        raise JimengError("当前项目目录中未安装即梦画布 CLI。")
    try:
        result = subprocess.run(
            [str(binary), *arguments, "--profile", "default", "--region", "cn", "--format", "json", "--non-interactive"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as error:
        raise JimengError("即梦 CLI 响应超时。", uncertain=mutating) from error
    except OSError as error:
        raise JimengError("无法启动即梦 CLI。") from error
    response = None
    for stream in (result.stdout, result.stderr):
        for line in reversed(stream.decode("utf-8", errors="replace").splitlines()):
            try:
                document = json.loads(line)
            except ValueError:
                continue
            if isinstance(document, dict) and document.get("schemaVersion") == "2":
                response = document
                break
        if response:
            break
    if response is None:
        raise JimengError("即梦 CLI 未返回可验证的回执。", uncertain=mutating)
    if result.returncode != 0 or response.get("ok") is not True:
        error = response.get("error") or {}
        reason = error.get("reason", "")
        code = error.get("code")
        request_id = (response.get("meta") or {}).get("requestId", "")
        request_id = request_id if isinstance(request_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", request_id) else ""
        if reason in {"credential_store_permission_denied", "credential_store_unavailable", "credential_store_corrupt"}:
            message = "当前发布台进程无法访问即梦凭据。请使用已授权的普通 PowerShell 启动发布台。"
        elif result.returncode == 11 or code == 40010:
            message = "当前发布台进程尚未登录即梦 CLI。"
        else:
            message = "即梦 CLI 未能完成该操作。"
        if isinstance(code, int):
            message += f" 错误码 {code}。"
        if request_id:
            message += f" 请求 ID {request_id}。"
        raise JimengError(message, code=code, reason=reason, request_id=request_id, uncertain=mutating)
    data = response.get("data")
    if not isinstance(data, dict):
        raise JimengError("即梦 CLI 回执缺少数据。", uncertain=mutating)
    return data


def spec_config(canvas_id, model_id):
    try:
        canvas = str(UUID(canvas_id.strip()))
    except (ValueError, AttributeError) as error:
        raise JimengError("请填写已存在的即梦画布 ID。") from error
    if not isinstance(model_id, str) or not MODEL_ID.fullmatch(model_id.strip()):
        raise JimengError("请填写即梦 CLI 的视频模型 ID，例如 seedance_2.5。")
    return canvas, model_id.strip()


def authenticate():
    status = cli("auth", "status")
    if status.get("loggedIn") is not True:
        raise JimengError("当前发布台进程未读到即梦登录态。请从已授权的普通 PowerShell 启动发布台。")
    account = cli("auth", "account")
    if not isinstance(account.get("userId"), (str, int)) or not str(account["userId"]):
        raise JimengError("即梦未返回可核验的当前账号。")
    return str(account["userId"])


def safe_canvas_url(value, canvas_id):
    if not isinstance(value, str):
        return ""
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if url.scheme != "https" or url.netloc != "jimeng.jianying.com" or canvas_id not in value:
        return ""
    query = [(key, value) for key, value in parse_qsl(url.query)
             if key.lower() in {"projectid", "project_id", "canvasid", "canvas_id"} and value == canvas_id]
    if canvas_id not in url.path and not query:
        return ""
    return urlunsplit((url.scheme, url.netloc, url.path, urlencode(query), ""))


def check_canvas(canvas_id):
    snapshot = cli("canvas", "current")
    bound = snapshot.get("currentCanvas") or {}
    canvas = bound.get("canvas") or {}
    if canvas.get("projectId") != canvas_id:
        selected = cli("canvas", "use", canvas_id)
        bound = selected.get("currentCanvas") or {}
        canvas = bound.get("canvas") or {}
    if canvas.get("projectId") != canvas_id:
        raise JimengError("当前即梦空间找不到此画布，请核对画布 ID 和个人或团队空间。")
    if (bound.get("permissions") or {}).get("canEdit") is not True:
        raise JimengError("当前即梦账号对该画布没有编辑权限。")
    return safe_canvas_url(canvas.get("webUrl"), canvas_id)


def available_canvases():
    snapshot = cli("canvas", "current")
    bound = snapshot.get("currentCanvas") or {}
    current = bound.get("canvas") or {}
    can_edit = (bound.get("permissions") or {}).get("canEdit") is True
    blocked = current.get("projectId") if current and not can_edit else None
    choices = {}

    def add(canvas):
        if not isinstance(canvas, dict) or canvas.get("projectId") == blocked:
            return
        try:
            canvas_id = str(UUID(canvas["projectId"]))
        except (KeyError, TypeError, ValueError, AttributeError):
            return
        name = str(canvas.get("name") or "未命名画布").strip()[:160] or "未命名画布"
        choices.setdefault(canvas_id, {"id": canvas_id, "name": name})

    if can_edit:
        add(current)
    suggestion = next(iter(choices), "")
    cursor = None
    seen = set()
    while True:
        extra = ("--cursor", cursor) if cursor else ()
        page = cli("canvas", "ls", "--limit", "100", *extra)
        for canvas in page.get("items", []):
            add(canvas)
        if page.get("hasMore") is not True:
            break
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise JimengError("即梦画布列表的分页回执不完整，请稍后重新读取。")
        seen.add(cursor)
    if not suggestion and len(choices) == 1:
        suggestion = next(iter(choices))
    return list(choices.values()), suggestion


def first_frame_mode(model):
    return next((mode for mode in model.get("modes", []) if mode.get("name") == "first_last_frame"), None)


def model_mode(model_id):
    data = cli("model", "ls", model_id, "--type", "video", "--refresh", timeout=65)
    for model in data.get("items", []):
        if model.get("model") == model_id:
            mode = first_frame_mode(model)
            if mode is not None:
                return mode
    raise JimengError("所选模型在当前即梦账号下没有可用的首帧图生视频模式。")


def require_media(mode, ratio, resolution, seconds):
    flags = {str(flag.get("flag", "")).lstrip("-"): flag for flag in mode.get("flags", [])}
    for name, value in (("resolution", resolution), ("ratio", ratio), ("duration", seconds), ("count", 1)):
        if name == "ratio" and name not in flags:
            # In first/last frame mode the image determines the ratio.
            continue
        rule = flags.get(name, {})
        values = rule.get("values")
        lower, upper = rule.get("min"), rule.get("max")
        if values:
            supported = str(value).lower() in {str(option).lower() for option in values}
        elif isinstance(value, int) and isinstance(lower, (int, float)) and isinstance(upper, (int, float)):
            step = rule.get("step")
            supported = lower <= value <= upper and (not step or (value - lower) % step == 0)
        else:
            supported = False
        if not supported:
            raise JimengError(f"模型的首帧模式无法确认支持当前规格（{ratio}，{resolution}，{seconds} 秒）。")


def available_models(ratio, resolution, seconds):
    data = cli("model", "ls", "--type", "video", "--refresh", timeout=65)
    choices = {}
    for model in data.get("items", []):
        model_id = model.get("model")
        mode = first_frame_mode(model)
        if not isinstance(model_id, str) or not MODEL_ID.fullmatch(model_id) or mode is None:
            continue
        try:
            require_media(mode, ratio, resolution, seconds)
        except JimengError:
            continue
        name = str(model.get("displayName") or model_id).strip()[:160] or model_id
        choices.setdefault(model_id, {"id": model_id, "name": name})
    if not choices:
        raise JimengError(f"即梦暂无符合该渠道规格的首帧视频模型（{ratio}，{resolution}，{seconds} 秒）。")
    suggestion = "seedance_2.5" if "seedance_2.5" in choices else next(iter(choices)) if len(choices) == 1 else ""
    return list(choices.values()), suggestion


def identities():
    return {
        "resource_id": str(uuid4()), "update_id": str(uuid4()), "submit_id": str(uuid4()),
        "node_id": "node_" + "".join(secrets.choice(NODE_PREFIX) for _ in range(10)),
    }


def video_arguments(task, ratio, resolution, seconds):
    return ("node", "create", "video", "--project-id", task["canvas_id"], "--node-id", task["node_id"],
            "--update-id", task["update_id"], "--mode", "first_last_frame", "--ref", "res:" + task["resource_id"],
            "--prompt", PROMPT, "--model", task["model_id"], "--ratio", ratio, "--duration", str(seconds),
            "--resolution", resolution, "--count", "1", "--title", "商品展示视频")


def verify_video_draft(task, ratio, resolution, max_duration):
    """Read the saved canvas node before issuing a quote for a video draft."""
    result = cli("node", "show", "--project-id", task["canvas_id"], "--node-id", task["node_id"])
    items = result.get("nodes")
    version = result.get("draftVersion")
    if (result.get("projectId") != task["canvas_id"] or type(version) is not int
            or not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict)
            or items[0].get("result") != "FOUND"):
        raise JimengError("暂未读到该任务的即梦草稿。")
    node = items[0].get("node") or {}
    if (not isinstance(node, dict) or node.get("projectId") != task["canvas_id"]
            or node.get("nodeId") != task["node_id"] or node.get("type") != "video"
            or node.get("status") != "empty"):
        raise JimengError("即梦草稿的节点身份或状态与任务不符。")
    generation = node.get("generation")
    if not isinstance(generation, dict):
        raise JimengError("即梦草稿暂未返回生成参数。")
    expected = (
        ("mode", "生成模式", "first_last_frame", ""),
        ("model", "模型", task["model_id"], ""),
        ("ratio", "画幅", ratio, ""),
        ("resolution", "清晰度", resolution, ""),
        ("outputCount", "生成数量", 1, " 条"),
    )
    differences = []
    for key, label, target, unit in expected:
        actual = generation.get(key)
        if type(actual) not in (str, int):
            differences.append(f"{label}未返回（要求 {target}{unit}）")
        elif str(actual).casefold() != str(target).casefold():
            differences.append(f"{label}为 {str(actual)[:80]}{unit}（要求 {target}{unit}）")
    duration = generation.get("durationSeconds")
    if type(duration) is not int or duration <= 0:
        differences.append(f"时长无有效读值（上限 {max_duration} 秒）")
    elif duration > max_duration:
        differences.append(f"时长为 {duration} 秒（上限 {max_duration} 秒）")
    if differences:
        raise JimengError("即梦草稿规格不符。" + "，".join(differences) + "。")
    refs = generation.get("references")
    if (not isinstance(refs, list) or len(refs) != 1 or not isinstance(refs[0], dict)
            or refs[0].get("kind") != "resource" or refs[0].get("type") != "image"
            or refs[0].get("id") != task["resource_id"]):
        raise JimengError("即梦草稿的首帧与任务上传的图片不符。")
    return str(version), duration


def subject_facts(subject, account_hash):
    if not isinstance(subject, dict) or not subject.get("kind") or not subject.get("userId"):
        raise JimengError("即梦未返回可核验的扣费空间，请在所选画布核对。")
    account = str(subject["userId"])
    if hashlib.sha256(account.encode()).hexdigest() != account_hash:
        raise JimengError("即梦报价账号与创建任务时的账号不同。")
    team = str(subject.get("teamId") or "")
    key = json.dumps([subject["kind"], account, team], separators=(",", ":"))
    name = str(subject.get("teamName") or "即梦团队空间").strip()[:70]
    return key, f"{name} · {team}" if team else "即梦个人空间"


def quote(task):
    result = cli("node", "quote", "--project-id", task["canvas_id"], "--node-id", task["node_id"])
    items = result.get("items")
    total = result.get("totalMaxCredits")
    if not isinstance(items, list) or len(items) != 1 or type(total) is not int or total < 0:
        raise JimengError("即梦未返回完整的单条视频报价。")
    item = items[0]
    version = result.get("draftVersion")
    if (item.get("nodeId") != task["node_id"] or type(item.get("maxCredits")) is not int or item["maxCredits"] != total
            or item.get("confirmable") is False or result.get("confirmable") is False
            or type(version) is not int):
        raise JimengError("即梦报价与当前视频草稿不匹配。")
    subject, label = subject_facts(result.get("consumptionSubject"), task["account_hash"])
    return total, str(version), subject, label


def initialize(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS jimeng_settings (
        singleton INTEGER PRIMARY KEY CHECK (singleton=1), canvas_id TEXT NOT NULL, model_id TEXT NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS jimeng_jobs (
        job_id TEXT PRIMARY KEY, canvas_id TEXT NOT NULL, model_id TEXT NOT NULL, account_hash TEXT NOT NULL,
        resource_id TEXT NOT NULL, update_id TEXT NOT NULL, submit_id TEXT NOT NULL, node_id TEXT NOT NULL,
        phase TEXT NOT NULL DEFAULT 'new', work_asset TEXT NOT NULL DEFAULT '', product TEXT NOT NULL DEFAULT '{}',
        quote INTEGER, quote_id TEXT NOT NULL DEFAULT '', draft_version TEXT NOT NULL DEFAULT '', quote_subject TEXT NOT NULL DEFAULT '',
        subject_label TEXT NOT NULL DEFAULT '', approved INTEGER, output_id TEXT NOT NULL DEFAULT '',
        next_check INTEGER NOT NULL DEFAULT 0, poll_since INTEGER NOT NULL DEFAULT 0, canvas_url TEXT NOT NULL DEFAULT '')""")


def bind(connection, job_id, settings, verified):
    stable = identities()
    connection.execute("""INSERT INTO jimeng_jobs (job_id, canvas_id, model_id, account_hash, resource_id,
        update_id, submit_id, node_id, canvas_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (job_id, settings["canvas_id"], settings["model_id"], verified["account_hash"],
         *(stable[key] for key in ("resource_id", "update_id", "submit_id", "node_id")), verified["canvas_url"]))
