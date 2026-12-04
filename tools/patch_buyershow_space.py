"""买家秀 · 图片空间上传（执行端 RPA）。

一次把 4 张图上传到「我的图片/视频」：文件名统一 `种草<订单尾号>-1..4.jpg`，
上传后按关键词回查，确认 4 张都在（这正是发布页要按关键词搜选的依据）。

- 图片 URL 由后台代取（base64），页面里组成 4 个 File 一次性塞进 file input；
- 上传入口沿用素材库那套（点「上传文件」→ 拦截/接管 file input）；
- 回查：页面里搜关键词，数到 4 张才算成功。
"""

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


impl = '''/** 买家秀 · 把 4 张图传进图片空间（文件名 种草<尾号>-N.jpg），并按关键词回查数量。 */
async function runBuyershowSpaceUpload(item, config, payload) {
  const url = "https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu";
  const keyword = String(payload.keyword || "").trim();
  const urls = (payload.urls || []).map((value) => String(value)).filter(Boolean);
  const names = (payload.names || []).map((value) => String(value)).filter(Boolean);
  const steps = [];
  const record = (name, ok, detail) => steps.push({
    name, ok: Boolean(ok), detail: String(detail || "").slice(0, 200)});
  const progress = (name, ok, detail) => {
    record(name, ok, detail);
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps}),
    }).catch(() => {});
  };
  let tabId = 0;
  try {
    if (!keyword || !urls.length) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_space_bad_args",
        message: "缺少 keyword 或 urls（需要 4 张图与 种草<尾号> 关键词）",
      });
      return;
    }
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开图片空间", true, url);
    // 切到「图片」tab（素材库默认可能停在视频）
    const switched = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("li, [role='tab'], span, a")]
          .filter(visible).filter((item2) => textOf(item2) === "图片")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!node) return false;
        node.click();
        return true;
      },
    }).then((rows) => (rows || [])[0]?.result).catch(() => false);
    record("切到图片素材", switched, switched ? "已点「图片」tab" : "没找到「图片」tab");
    await new Promise((resolve) => setTimeout(resolve, 2000));
    // 点「上传文件」，把 4 张图一次性塞进 file input
    const injected = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      args: [urls, names],
      func: (imageUrls, fileNames) => new Promise((resolve) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const trigger = [...document.querySelectorAll("button, div, span, a")]
          .filter(visible).filter((node) => textOf(node) === "上传文件")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (trigger && typeof trigger.click === "function") trigger.click();
        const pick = () => [...document.querySelectorAll('input[type="file"]')]
          .filter((node) => !/video|mp4/i.test(node.getAttribute("accept") || ""))[0]
          || document.querySelector('input[type="file"]');
        const attempt = (left) => {
          const input = pick();
          if (!input) {
            if (left <= 0) {
              resolve({ok: false, why: "页面里没有 file input"});
              return;
            }
            setTimeout(() => attempt(left - 1), 700);
            return;
          }
          let done = 0;
          const files = [];
          const errors = [];
          imageUrls.forEach((url, index) => {
            chrome.runtime.sendMessage({type: "dsh:read-file", url}, (reply) => {
              const error = chrome.runtime.lastError;
              if (error || !reply?.base64) {
                errors.push(`${index + 1}:${error?.message || reply?.error || "空"}`);
              } else {
                try {
                  const binary = atob(reply.base64);
                  const bytes = new Uint8Array(binary.length);
                  for (let cursor = 0; cursor < binary.length; cursor += 1) {
                    bytes[cursor] = binary.charCodeAt(cursor);
                  }
                  files.push(new File([bytes], fileNames[index] || `image-${index + 1}.jpg`,
                    {type: "image/jpeg"}));
                } catch (err2) {
                  errors.push(`${index + 1}:${String(err2.message || err2).slice(0, 40)}`);
                }
              }
              done += 1;
              if (done < imageUrls.length) return;
              if (!files.length) {
                resolve({ok: false, why: `4 张都没取到：${errors.join(" / ").slice(0, 120)}`});
                return;
              }
              try {
                const transfer = new DataTransfer();
                files.forEach((file) => transfer.items.add(file));
                input.files = transfer.files;
                input.dispatchEvent(new Event("input", {bubbles: true}));
                input.dispatchEvent(new Event("change", {bubbles: true}));
                resolve({ok: true, count: files.length, names: files.map((file) => file.name),
                  errors, at: location.href.slice(0, 60)});
              } catch (err3) {
                resolve({ok: false, why: String(err3.message || err3).slice(0, 90)});
              }
            });
          });
        };
        attempt(6);
      }),
    }).catch((error) => [{result: {ok: false, why: String(error.message || error)}}]);
    const rows = (injected || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    const hit = rows.find((row) => row.ok) || rows[0] || {ok: false, why: "没有返回"};
    progress("塞入 4 张图", hit.ok, hit.ok
      ? `已塞入 ${hit.count} 张：${(hit.names || []).join(", ")}`
      : String(hit.why || "失败"));
    await new Promise((resolve) => setTimeout(resolve, 4000));
    // 上传面板底部「确定」
    const confirmed = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("button, [role='button']")]
          .filter(visible).filter((item2) => /^(确定|确认|开始上传|完成)$/.test(textOf(item2)))
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return b.bottom - a.bottom;
          })[0];
        if (!node) return false;
        node.click();
        return true;
      },
    }).then((rows2) => (rows2 || []).some((row) => row.result === true)).catch(() => false);
    record("确认上传", confirmed, confirmed ? "已点「确定」" : "没找到「确定」按钮");
    // 等上传完成：页面出现「N 个文件上传成功」或列表里出现关键词
    let state2 = {};
    for (let tick = 0; tick < 20; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 3000));
      state2 = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        args: [keyword],
        func: (word) => {
          const body = (document.body.innerText || "").replace(/\\s+/g, " ");
          const match = body.match(/(\\d+)\\s*个文件上传成功/);
          return {uploaded: match ? Number(match[1]) : 0, uploading: /上传中|正在上传|\\d+%/.test(body),
            mentioned: word ? body.includes(word) : false, sample: body.slice(0, 120)};
        },
      }).then((rows3) => (rows3 || []).map((row) => row.result || {})
        .sort((left, right) => (right.uploaded || 0) - (left.uploaded || 0))[0] || {})
        .catch(() => ({}));
      if ((state2.uploaded || 0) >= urls.length) break;
      if (!state2.uploading && tick > 4 && state2.uploaded) break;
    }
    progress("等待上传完成", (state2.uploaded || 0) >= urls.length,
      `已上传 ${state2.uploaded || 0}/${urls.length} 张｜${String(state2.sample || "").slice(0, 80)}`);
    // 回查：按关键词搜索，确认 4 张都在
    const verified = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      args: [keyword],
      func: (word) => {
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const inputs = [...document.querySelectorAll("input")].filter(visible)
          .filter((node) => /搜索|名称|关键词|文件/i.test(String(node.getAttribute("placeholder") || "")));
        const input = inputs[0];
        if (!input) return {searched: false, why: "没有搜索框"};
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
        setter.call(input, word);
        input.dispatchEvent(new Event("input", {bubbles: true}));
        input.dispatchEvent(new Event("change", {bubbles: true}));
        for (const type of ["keydown", "keypress", "keyup"]) {
          input.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
            keyCode: 13, which: 13, bubbles: true, cancelable: true}));
        }
        return {searched: true, value: String(input.value || "")};
      },
    }).then((rows4) => (rows4 || []).map((row) => row.result || {}).find((row) => row.searched)
      || {searched: false}).catch(() => ({searched: false}));
    await new Promise((resolve) => setTimeout(resolve, 4000));
    const found = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      args: [keyword],
      func: (word) => {
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const cards = [...document.querySelectorAll(
          "[class*='ImageItem'], [class*='imageItem'], [class*='card'], [class*='item']")]
          .filter(visible)
          .filter((node) => (node.innerText || "").includes(word))
          .map((node) => (node.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 40));
        return {count: cards.length, texts: [...new Set(cards)].slice(0, 8)};
      },
    }).then((rows5) => (rows5 || []).map((row) => row.result || {})
      .sort((left, right) => (right.count || 0) - (left.count || 0))[0] || {count: 0})
      .catch(() => ({count: 0}));
    const ok = (found.count || 0) >= urls.length;
    progress("按关键词回查", ok, `搜「${keyword}」命中 ${found.count || 0} 张`);
    await report(config, item.rpa_id, {
      state: ok ? "ok" : "needs_review",
      error_type: ok ? "" : "buyershow_space_unverified",
      message: ok
        ? `已把 ${urls.length} 张图传进图片空间（关键词 ${keyword}）`
        : `上传后按关键词只查到 ${found.count || 0} 张（应 ${urls.length} 张），需要人工核对`,
      facts: {keyword, urls, names, injected: hit, uploaded: state2, verify: found,
        keyword_search: verified, steps},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_space_failed",
        message: `图片空间上传失败：${String(error.message || error).slice(0, 160)}`,
        facts: {keyword, urls, steps},
      });
    } catch { /* 已回执 */ }
  }
}

'''

patch("product-page-extension/background.js", [
    ("""/** 买家秀：读平台 token（ps_token cookie）并回传中台，后续生图由中台直连后端。""",
     impl + """/** 买家秀：读平台 token（ps_token cookie）并回传中台，后续生图由中台直连后端。""",
     "实现"),
    ("""  if (item.action === "buyershow_token") {""",
     """  if (item.action === "buyershow_space_upload") {
    await runBuyershowSpaceUpload(item, config, payload);
    return;
  }
  if (item.action === "buyershow_token") {""", "分发"),
])

patch("contentops/engine.py", [
    ("""def enqueue_buyershow_token(connection, shop_id, origin=""):""",
     '''def enqueue_buyershow_space_upload(connection, shop_id, keyword, urls, names):
    """买家秀：让执行端把 4 张图传进图片空间（文件名 种草<尾号>-N.jpg）。"""
    payload = {"module": "content", "shop_id": shop_id, "keyword": str(keyword),
               "urls": [str(value) for value in urls], "names": [str(value) for value in names]}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_space_upload', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 图片空间上传", "排队",
           detail=f"{len(payload['urls'])} 张｜关键词 {keyword}")
    return rpa_id


def finish_buyershow_space_upload(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 图片空间上传",
           {"ok": "成功", "needs_review": "待核对"}.get(state, "失败"),
           error_type=str((result or {}).get("error_type") or ""),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def enqueue_buyershow_token(connection, shop_id, origin=""):''', "enqueue/finish"),
    ("""    if row["action"] == "buyershow_token":""",
     """    if row["action"] == "buyershow_space_upload":
        return finish_buyershow_space_upload(connection, dict(row), result)
    if row["action"] == "buyershow_token":""", "分发"),
])
print("done")
