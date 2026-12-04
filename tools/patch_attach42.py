"""点击弹层按钮：先对真正的 <button> 做 JS click（React 的 onClick 照常触发），
不行再用 CDP 真鼠标，并且按「落在视口里的那个 iframe」算坐标（3.67.9 算到 x=2094，越界了）。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("    // 弹层 iframe 在主帧里的位置（CDP 真鼠标的坐标基准）")
end = text.index("    /** 提交推进：① 确认上传(N)", start)

new = '''    // 弹层 iframe 在主帧里的位置（CDP 真鼠标的坐标基准）
    const selectorFrames = async () => chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const viewport = {w: window.innerWidth, h: window.innerHeight};
        const frames = [...document.querySelectorAll("iframe")]
          .filter((node) => /video-selector/.test(node.src || ""))
          .map((node) => {
            const rect = node.getBoundingClientRect();
            return {left: Math.round(rect.left), top: Math.round(rect.top),
              width: Math.round(rect.width), height: Math.round(rect.height),
              scale: Number((rect.width / (node.offsetWidth || rect.width || 1)).toFixed(3)) || 1};
          })
          // 只看真正露在窗口里的那个：屏幕上可能叠着好几个 video-selector iframe
          .filter((row) => row.width > 40 && row.height > 40)
          .sort((left, right) => right.width * right.height - left.width * left.height);
        return {viewport, frames};
      },
    }).then((rows) => (rows || [])[0]?.result || {frames: [], viewport: {w: 0, h: 0}})
      .catch(() => ({frames: [], viewport: {w: 0, h: 0}}));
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
          w: Math.round(box.width), h: Math.round(box.height), frame_w: window.innerWidth};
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
    /** 先 JS 点真正的按钮（React 的 onClick 不认 isTrusted，够用），不行再用 CDP 真鼠标 */
    const clickDialogButton = async (pattern) => {
      const found = await findDialogButton(pattern);
      if (!found) return {clicked: false, why: `弹层里没有文字匹配 ${pattern} 的按钮`};
      const first = await clickDialogJs(pattern);
      await new Promise((resolve) => setTimeout(resolve, 2000));
      if (!(await dialogOpen())) return {...found, ...first, clicked: true, via: "js", closed: true};
      const {frames, viewport} = await selectorFrames();
      const tried = [];
      for (const frame of frames) {
        const x = Math.round(frame.left + found.x * frame.scale);
        const y = Math.round(frame.top + found.y * frame.scale);
        if (x < 0 || y < 0 || x > viewport.w || y > viewport.h) {
          tried.push({x, y, skip: "越界"});
          continue;
        }
        try {
          await chrome.debugger.attach({tabId}, "1.3");
          const base = {button: "left", clickCount: 1, buttons: 1};
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", {type: "mouseMoved", x, y, buttons: 0});
          await new Promise((resolve) => setTimeout(resolve, 120));
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", {type: "mousePressed", x, y, ...base});
          await new Promise((resolve) => setTimeout(resolve, 90));
          await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
            {type: "mouseReleased", x, y, ...base, buttons: 0});
          tried.push({x, y, sent: true});
        } catch (error) {
          tried.push({x, y, error: String(error.message || error).slice(0, 60)});
        } finally {
          try { await chrome.debugger.detach({tabId}); } catch { /* 已断开 */ }
        }
        await new Promise((resolve) => setTimeout(resolve, 2000));
        if (!(await dialogOpen())) return {...found, clicked: true, via: "cdp", x, y, closed: true, tried};
      }
      return {...found, ...first, clicked: false, via: "none", tried,
        why: "JS 和真鼠标都点了，弹层没关"};
    };

'''
PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("ok")
