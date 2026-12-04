"""7 段前置：选中成片后弹层会进「视频检测/视频擦除」优化页，
真正提交要先点「无需优化，直接上传」（或「一键过审」过检测），光点「确认上传(N)」不落地。

顺序：先点「无需优化，直接上传」→ 看弹层有没有关 → 还开着再点「确认上传(N)」。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

anchor = "    // 7. 点确认上传（按钮在弹层 iframe 里，按文字定位后按帧注入）"
start = text.index(anchor)
end = text.index("    await new Promise((resolve) => setTimeout(resolve, 3000));\n", start) + len(
    "    await new Promise((resolve) => setTimeout(resolve, 3000));\n")
old = text[start:end]

new = '''    // 7. 提交：弹层在选中成片后会切到「视频检测 / 视频擦除」优化页，
    //    直接点「确认上传(N)」不落地，要先点「无需优化，直接上传」。
    const clickByText = async (labels) => {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, args: [labels],
        func: (wanted) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hits = [...document.querySelectorAll("button, a, span, div, [class*='btn']")]
            .filter(visible)
            .filter((node) => wanted.some((label) => textOf(node) === label))
            .sort((left, right) => textOf(left).length - textOf(right).length);
          const node = hits[0];
          if (!node) return {clicked: false};
          const box = node.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
          return {clicked: true, text: textOf(node).slice(0, 30),
            tag: node.tagName.toLowerCase(), cls: String(node.className || "").slice(0, 40)};
        },
      }).catch(() => []);
      return (rows || []).map((row) => row.result || {}).find((row) => row.clicked) || {clicked: false};
    };
    const dialogOpen = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => /视频选择/.test((document.body.innerText || "").replace(/\\s+/g, " ")),
    }).then((rows) => (rows || []).some((row) => row.result === true)).catch(() => false);
    const skipOptimize = await clickByText(["无需优化，直接上传", "无需优化,直接上传", "无需优化", "直接上传"]);
    await new Promise((resolve) => setTimeout(resolve, 2500));
    let stillOpen = await dialogOpen();
    const confirmClick = stillOpen
      ? await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, args: [ready.text || ""],
        func: (label) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const button = [...document.querySelectorAll("button, div, [class*='btn']")]
            .filter(visible)
            .filter((node) => /确认上传/.test(textOf(node)) && textOf(node).length <= 14)
            .sort((left, right) => textOf(left).length - textOf(right).length)[0];
          if (!button) return {clicked: false};
          const before = textOf(button);
          button.click();
          return {clicked: true, before, disabled: /disabled/i.test(String(button.className || ""))
            || button.disabled === true};
        },
      }).then((rows) => (rows || []).map((row) => row.result || {}).find((row) => row.clicked)
        || (rows || [])[0]?.result || {clicked: false}).catch(() => ({clicked: false}))
      : {clicked: false, skipped: true, why: "「无需优化，直接上传」点完弹层就关了"};
    progress("提交（无需优化，直接上传）", Boolean(skipOptimize.clicked),
      `${skipOptimize.clicked ? `已点「${skipOptimize.text}」` : "没找到「无需优化，直接上传」"}`
      + `｜弹层${stillOpen ? "还开着 → 再点确认上传" : "已关"}`);
    await new Promise((resolve) => setTimeout(resolve, 3000));
'''
PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("chars:", len(old), "->", len(new))
