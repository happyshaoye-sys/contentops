"""提交段重写：找真正的 <button>（别再点在 span.next-btn-helper 上），用 CDP 真鼠标点，
然后按「优化页 → 无需优化，直接上传」的顺序推进，最后确认弹层是否关掉。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("    const clickByText = async (labels) => {")
marker = "    // 8. 回查：先关弹层 + 刷新页面，再按商品 ID 找回那一行读「视频」格"
end = text.index(marker, start)

new = '''    // 弹层 iframe 在主帧里的位置（CDP 真鼠标的坐标基准）
    const selectorFrame = async () => chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const frame = [...document.querySelectorAll("iframe")]
          .filter((node) => /video-selector/.test(node.src || ""))
          .sort((left, right) => right.getBoundingClientRect().width - left.getBoundingClientRect().width)[0];
        if (!frame) return null;
        const rect = frame.getBoundingClientRect();
        return {left: Math.round(rect.left), top: Math.round(rect.top),
          scale: Number((rect.width / (frame.offsetWidth || rect.width || 1)).toFixed(3)) || 1};
      },
    }).then((rows) => (rows || [])[0]?.result || null).catch(() => null);
    /** 在弹层 iframe 里按文字找真正的按钮元素（<button>/[role=button]/<a>），返回中心坐标 */
    const findDialogButton = async (pattern) => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [String(pattern)],
      func: (want) => {
        if (!/video-selector/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const re = new RegExp(want);
        const button = [...document.querySelectorAll("button, [role='button'], a")]
          .filter(visible).filter((node) => re.test(textOf(node)))
          .sort((left, right) => textOf(left).length - textOf(right).length)[0];
        if (!button) return null;
        const box = button.getBoundingClientRect();
        return {text: textOf(button).slice(0, 26), tag: button.tagName.toLowerCase(),
          cls: String(button.className || "").slice(0, 60),
          disabled: /disabled/i.test(String(button.className || "")) || button.disabled === true,
          x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
          w: Math.round(box.width), h: Math.round(box.height)};
      },
    }).then((rows) => (rows || []).map((row) => row.result).find(Boolean) || null).catch(() => null);
    const clickDialogJs = async (pattern) => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [String(pattern)],
      func: (want) => {
        if (!/video-selector/.test(location.href)) return {clicked: false};
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const re = new RegExp(want);
        const button = [...document.querySelectorAll("button, [role='button'], a")]
          .filter(visible).filter((node) => re.test(textOf(node)))
          .sort((left, right) => textOf(left).length - textOf(right).length)[0];
        if (!button) return {clicked: false, why: `没有文字匹配 ${want} 的按钮`};
        button.click();
        return {clicked: true, js: true, text: textOf(button).slice(0, 26)};
      },
    }).then((rows) => (rows || []).map((row) => row.result || {}).find((row) => row.clicked)
      || {clicked: false}).catch(() => ({clicked: false}));
    /** 先真鼠标点，点不到（坐标/调试器不行）再退回 JS click */
    const clickDialogButton = async (pattern) => {
      const found = await findDialogButton(pattern);
      if (!found) return {clicked: false, why: `弹层里没有文字匹配 ${pattern} 的按钮`};
      const frame = await selectorFrame();
      let trusted = null;
      if (frame) {
        try {
          await chrome.debugger.attach({tabId}, "1.3");
          const base = {button: "left", clickCount: 1, buttons: 1};
          const x = Math.round(frame.left + found.x * frame.scale);
          const y = Math.round(frame.top + found.y * frame.scale);
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", {type: "mouseMoved", x, y, buttons: 0});
          await new Promise((resolve) => setTimeout(resolve, 120));
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", {type: "mousePressed", x, y, ...base});
          await new Promise((resolve) => setTimeout(resolve, 90));
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            {type: "mouseReleased", x, y, ...base, buttons: 0});
          trusted = {clicked: true, x, y};
        } catch (error) {
          trusted = {clicked: false, why: String(error.message || error).slice(0, 80)};
        } finally {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        }
      }
      if (trusted && trusted.clicked) return {...found, ...trusted, via: "cdp"};
      const fallback = await clickDialogJs(pattern);
      return {...found, ...fallback, via: "js", cdp: trusted};
    };
    /** 提交推进：① 确认上传(N) → ② 优化页出现就点「无需优化，直接上传」→ ③ 还开着再确认一次 */
    const dialogOpen = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => /video-selector/.test(location.href)
        && /确认上传|无需优化|重选视频/.test((document.body.innerText || "").replace(/\\s+/g, " ")),
    }).then((rows) => (rows || []).some((row) => row.result === true)).catch(() => false);
    const readOptimizePanel = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/video-selector/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const body = textOf(document.body);
        return {has_optimize: /视频检测|视频擦除|一键过审|一键擦除|无需优化/.test(body),
          skip_text: [...document.querySelectorAll("button, a, span, div")].filter(visible)
            .map((node) => textOf(node))
            .filter((item) => item && item.length <= 26 && /无需优化|直接上传/.test(item)).slice(0, 4),
          buttons: [...document.querySelectorAll("button")].filter(visible)
            .map((node) => textOf(node).slice(0, 22)).filter(Boolean).slice(0, 10),
          body: body.slice(0, 160)};
      },
    }).then((rows) => (rows || []).map((row) => row.result).find(Boolean) || null).catch(() => null);
    const warnPanel = await readOptimizePanel();
    const confirmClick = await clickDialogButton("确认上传");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    let skipOptimize = {clicked: false, why: "没进优化页"};
    let panelAfterConfirm = await readOptimizePanel();
    if ((panelAfterConfirm && (panelAfterConfirm.has_optimize
        || (panelAfterConfirm.skip_text || []).length)) || !(await dialogOpen())) {
      skipOptimize = await clickDialogButton("无需优化|直接上传");
      skipOptimize.attempted = true;
      await new Promise((resolve) => setTimeout(resolve, 2500));
      panelAfterConfirm = await readOptimizePanel();
    }
    let secondConfirm = null;
    if (await dialogOpen()) {
      secondConfirm = await clickDialogButton("确认上传");
      await new Promise((resolve) => setTimeout(resolve, 2500));
    }
    const afterConfirm = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/video-selector/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const body = textOf(document.body);
        return {dialog_open: /确认上传|无需优化|重选视频/.test(body),
          buttons: [...document.querySelectorAll("button")].filter((node) => node.getBoundingClientRect().width > 2)
            .map((node) => textOf(node).slice(0, 22)).filter(Boolean).slice(0, 8),
          toast: (body.match(/[^ ]{0,20}(成功|失败|请稍后|已提交|已保存|不可用)[^ ]{0,20}/) || [""])[0].slice(0, 60)};
      },
    }).then((rows) => (rows || []).map((row) => row.result).find(Boolean) || {dialog_open: false}).catch(() => ({}));
    const submitClosed = !(await dialogOpen());
    progress("提交到商品视频位", submitClosed,
      `确认上传：${confirmClick.clicked ? `${confirmClick.via}点「${confirmClick.text}」` : (confirmClick.why || "没点到")}`
      + `｜优化页：${warnPanel && warnPanel.has_optimize ? "有" : "无"}`
      + `｜跳过优化：${skipOptimize.clicked ? `${skipOptimize.via}点「${skipOptimize.text}」` : (skipOptimize.why || "没点")}`
      + `${secondConfirm ? `｜二次确认：${secondConfirm.clicked ? "已点" : "没点到"}` : ""}`
      + `｜弹层${submitClosed ? "已关" : "还开着"}`
      + `${afterConfirm && afterConfirm.toast ? `｜提示：${afterConfirm.toast}` : ""}`.slice(0, 380));

'''
PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("chars:", len(old := text[start:].split(marker)[0]), "->", len(new))
