"""内容运营中台 · 本机服务入口。

运行：python server.py --open
地址：http://127.0.0.1:18765/
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager
from datetime import timedelta

from flask import Flask, g, jsonify, redirect, request, send_from_directory
from werkzeug.exceptions import HTTPException

import workflow as flow
from contentops import api, auth, bootstrap, db, engine

WEB = flow.ROOT / "web"
EXTENSION_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")
# 未登录也放行的路径：登录页、静态资源、健康检查、登录/登出接口
PUBLIC_PATHS = ("/login", "/api/login", "/api/logout", "/api/health", "/favicon.ico")
# 扩展通道：这些前缀允许 chrome-extension:// 直接调用（本机部署，扩展在同一台机器上）
EXTENSION_PREFIXES = ("/api/rpa/", "/api/materials/browser", "/api/buyershow/image",
                      "/api/media/", "/api/tasks/", "/api/health")


def _secret_key():
    """会话密钥：优先环境变量，其次 data/secret.key，首次自动生成（不进版本库）。"""
    value = str(os.environ.get("CONTENTOPS_SECRET_KEY") or "").strip()
    if value:
        return value
    path = db.DATA / "secret.key"
    try:
        if path.is_file():
            existing = path.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        db.DATA.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(32)
        path.write_text(generated, encoding="utf-8")
        return generated
    except OSError:
        return secrets.token_hex(32)


def _api_key():
    """本机脚本用的 API key（data/api.key），首次启动自动生成，不进版本库。"""
    path = db.DATA / "api.key"
    try:
        if path.is_file():
            existing = path.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        db.DATA.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(24)
        path.write_text(generated, encoding="utf-8")
        return generated
    except OSError:
        return ""


def create_app():
    app = Flask(__name__, static_folder=None)
    hosts = [item.strip() for item in
             str(os.environ.get("CONTENTOPS_HOSTS") or "").split(",") if item.strip()]
    api_key = _api_key()
    app.config.update(# 2026-12-29：商机读取回执 pageSize 50→100 后变大（60 商机 × 最多 ~300 件），
                      # 4MB 的 result 回传被 413 拒收 → 任务 forever claimed（16:48 的 25a0db92…）。
                      # 本地接口放宽到 32MB；正常结果约几 MB。
                      MAX_CONTENT_LENGTH=32 * 1024 * 1024,
                      TRUSTED_HOSTS=hosts or ["127.0.0.1", "localhost"],
                      SECRET_KEY=_secret_key(),
                      SESSION_COOKIE_NAME="contentops_session",
                      SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=str(os.environ.get("CONTENTOPS_HTTPS") or "") == "1",
                      PERMANENT_SESSION_LIFETIME=timedelta(days=7))
    app.register_blueprint(api.bp)

    @app.before_request
    def gate():
        """登录闸门：除了登录页/静态资源/扩展通道/本机脚本 key，其余一律要求已登录。"""
        g._started_at = time.monotonic()
        path = request.path or "/"
        if request.method == "OPTIONS":
            return None
        if path.startswith("/assets/"):
            return None
        if path in PUBLIC_PATHS:
            return None
        # 本机脚本（tools/*.py 用 data/api.key 直连）：网页 UI 不走这条路，仍然要登录
        if api_key and request.headers.get("X-Contentops-Key") == api_key:
            return None
        origin = request.headers.get("Origin") or ""
        if path.startswith(EXTENSION_PREFIXES):
            if EXTENSION_ORIGIN.match(origin):
                return None        # 扩展 fetch（带 Origin）
            # 扩展的 GET（例如 /api/rpa/next 领任务）浏览器不带 Origin，
            # 这类"自动执行通道"只在本机回环放行；经反代进来的（带 X-Forwarded-For）不放行。
            remote = request.remote_addr or ""
            if remote in ("127.0.0.1", "::1") and not request.headers.get("X-Forwarded-For"):
                return None
        if auth.current_user():
            return None
        if path.startswith("/api/"):
            return jsonify(error="需要先登录（会话已过期或未登录）。", login_required=True), 401
        return redirect("/login")

    @app.get("/")
    def index():
        return send_from_directory(WEB, "index.html")

    @app.get("/login")
    def login_page():
        return send_from_directory(WEB, "login.html")

    @app.get("/assets/<path:path>")
    def assets(path):
        return send_from_directory(WEB, path)

    @app.errorhandler(HTTPException)
    def api_error(error):
        if not request.path.startswith("/api/"):
            return error
        response = error.get_response()
        messages = {
            400: "请求内容不正确，请检查输入后重试。",
            403: "请从中台页面或已加载的浏览器扩展发起该操作。",
            404: "找不到所请求的接口或记录。",
            405: "该接口不支持此请求方式。",
            409: "当前状态不允许该操作，请刷新后重试。",
            413: "请求内容过大。",
            415: "请求格式不正确，请刷新后重试。",
        }
        response.set_data(app.json.dumps({"error": messages.get(error.code, "本机服务处理失败，请稍后重试。")}))
        response.mimetype = "application/json"
        return response

    @app.after_request
    def headers(response):
        # 慢请求记账（2026-12-23 用户反馈「图文飞轮加载时间有些长」）：
        # 光看推测没用，超过 0.8 秒的接口一律追加一行到 data/slow.log，
        # 下次页面发卡直接看这个文件就知道是哪条接口慢。
        try:
            started = g.get("_started_at")
            if started is not None:
                spent = time.monotonic() - started
                if spent > 0.8:
                    path = request.full_path if request.query_string else request.path
                    with (db.DATA / "slow.log").open("a", encoding="utf-8") as handle:
                        handle.write(f"{db.now()}  {spent:6.2f}s  {request.method} {path}\n")
        except OSError:
            pass
        origin = request.headers.get("Origin") or ""
        response.headers["X-Content-Type-Options"] = "nosniff"
        if origin.startswith("chrome-extension://"):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, OPTIONS"
            response.headers["Vary"] = "Origin"
        if request.path.startswith("/api/"):
            # 2026-12-25：以前这里一刀切写 no-store，把图片接口自己在 response 上设的
            # 「private, max-age=…」冲掉了 → 缩略图每次重绘都重新请求。生图中心 700+ 篇 ×4 张，
            # 3 分钟打了 3468 次 /api/buyershow/image（每次 ~0.9s），把线程/GIL 占满，
            # 连 /api/materials、/api/overview 都被拖到 30+ 秒。这几种图片接口的缓存头要保留。
            if not response.headers.get("Cache-Control"):
                response.headers["Cache-Control"] = "no-store"
        else:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    @app.route("/api/<path:_any>", methods=["OPTIONS"])
    def cors_preflight(_any):
        return ("", 204)

    return app


@contextmanager
def claim_data_directory():
    db.DATA.mkdir(parents=True, exist_ok=True)
    with (db.DATA / "server.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise SystemExit("数据目录已被另一个中台进程占用（data/server.lock）。") from error
        yield


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    port = int(os.getenv("CONTENT_PORT", "18765"))
    with claim_data_directory():
        bootstrap.bootstrap()
        with db.connect() as connection:
            username, initial, created = auth.ensure_admin(connection)
        if created:
            logging.getLogger("contentops").warning(
                "已创建管理员账号 %s，初始密码见 data/首次登录.txt（登录后请立刻修改）", username)
        with db.connect() as connection:
            engine.recover(connection)
        app = create_app()
        worker = threading.Thread(target=engine.worker, daemon=True, name="contentops-worker")
        worker.start()
        if "--open" in sys.argv:
            threading.Timer(1.2, webbrowser.open, args=(f"http://127.0.0.1:{port}/",)).start()
        app.run(host="127.0.0.1", port=port, use_reloader=False, threaded=True)


if __name__ == "__main__":
    main()
