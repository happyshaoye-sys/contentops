"""买家秀视图加「生图通道」切换（原后端 / 即梦），并把选择存进 settings。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def patch(path, pairs):
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    for old, new, label in pairs:
        assert old in text, f"{path} 锚点没找到：{label}"
        text = text.replace(old, new, 1)
        print(f"  ✓ {path} {label}")
    file.write_text(text, encoding="utf-8")


# 后端：读写 provider 的小接口
patch("contentops/api.py", [
    ('''@bp.get("/api/buyershow/image")''',
     '''@bp.get("/api/buyershow/provider")
def buyershow_provider_get():
    with db.connect() as connection:
        provider = buyershow.provider_of(connection)
    return jsonify(ok=True, provider=provider)


@bp.post("/api/buyershow/provider")
def buyershow_provider_set():
    payload = json_payload()
    provider = str(payload.get("provider") or "").strip().lower()
    if provider not in ("platform", "jimeng"):
        return jsonify(error="provider 只能是 platform 或 jimeng。"), 400
    with db.connect() as connection:
        db.set_setting(connection, "buyershow_provider", provider)
    return jsonify(ok=True, provider=provider)


@bp.get("/api/buyershow/image")''', "provider 路由"),
])

patch("web/js/api.js", [
    ('  buyershowTodo: () => api.get("/api/buyershow/todo"),',
     '  buyershowTodo: () => api.get("/api/buyershow/todo"),\n'
     '  buyershowProvider: () => api.get("/api/buyershow/provider"),\n'
     '  buyershowSetProvider: (provider) => api.post("/api/buyershow/provider", { provider }),',
     "provider 接口"),
])

patch("web/js/views/buyershow.js", [
    ('''  const list = view.runId ? null : await ws.buyershowList();''',
     '''  const providerInfo = await ws.buyershowProvider().catch(() => ({ provider: "platform" }));
  const provider = providerInfo.provider || "platform";
  const list = view.runId ? null : await ws.buyershowList();''', "读 provider"),
    ('''          <label class="field"><span>风格</span>''',
     '''          <label class="field"><span>生图通道</span>
            <select id="bs-provider">
              <option value="platform"${provider === "platform" ? " selected" : ""}>原后端（4 点/篇）</option>
              <option value="jimeng"${provider === "jimeng" ? " selected" : ""}>即梦图生图（走积分）</option>
            </select>
          </label>
          <label class="field"><span>风格</span>''', "通道选择器"),
    ('''        view.busy = true;
        const started = await ws.buyershowStart({''',
     '''        view.busy = true;
        const providerChoice = root.querySelector("#bs-provider");
        if (providerChoice && providerChoice.value !== provider) {
          await ws.buyershowSetProvider(providerChoice.value);
        }
        const started = await ws.buyershowStart({''', "保存通道"),
])
print("done")
