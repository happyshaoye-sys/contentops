"""发布页就绪检查改成「轮询 30s + 逐帧诊断」，失败时把每帧 URL 和关键元素打出来。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """    const ready = await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const body = textOf(document.body);
      const hasTitle = Boolean(document.querySelector('input[placeholder*="标题"]'));
      return {ok: hasTitle || /上传图片|图文描述/.test(body),
        detail: hasTitle ? "标题输入框已就绪" : "页面文本就绪",
        at: location.href.slice(0, 80), sample: body.slice(0, 120)};
    }, [], "表单就绪");
    if (!ready.ok) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_not_ready",
        message: `种草发布页 15s 内没就绪：${ready.sample || ready.why || ""}`,
        facts: {url, steps},
      });
      return;
    }"""

new = """    // 就绪检查：轮询 30 秒，逐帧看有没有标题输入框 / 上传图片图位
    let ready = {ok: false};
    let framesInfo = [];
    for (let tick = 0; tick < 12 && !ready.ok; tick += 1) {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const body = textOf(document.body);
          const title = document.querySelector('input[placeholder*="标题"]');
          const tile = /上传图片|图文描述|点击上传图片/.test(body);
          return {ok: Boolean(title) || tile, title: Boolean(title), tile,
            at: location.href.slice(0, 90), sample: body.slice(0, 160),
            textareas: document.querySelectorAll("textarea").length,
            inputs: document.querySelectorAll("input").length};
        },
      }).catch(() => []);
      framesInfo = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
      ready = framesInfo.find((row) => row.ok) || {ok: false};
      if (ready.ok) break;
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
    progress("表单就绪", ready.ok, ready.ok
      ? `在帧 ${ready.frameId}（${String(ready.at || "").slice(0, 60)}）`
      : `30s 未就绪｜帧 ${framesInfo.length} 个`);
    if (!ready.ok) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_not_ready",
        message: `种草发布页 30s 内没就绪：${(framesInfo[0] || {}).sample || ""}`.slice(0, 400),
        facts: {url, tab_url: "", frames: framesInfo.slice(0, 6), steps},
      });
      return;
    }"""

assert old in text, "就绪检查锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
