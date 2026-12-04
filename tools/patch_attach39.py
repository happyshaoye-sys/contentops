"""提交前先等「优化页」渲染完，再按文字点「无需优化，直接上传」；顺便把弹层里的按钮全 dump 出来。

3.67.6 是点太早了：选中那一刻弹层还没切到优化页，所以「无需优化，直接上传」根本没出现在 DOM 里，
确认上传(N) 也只是个没接上状态的空壳。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("    const skipOptimize = await clickByText(")
end = text.index("    progress(\"提交（无需优化，直接上传）\"", start)
old = text[start:end]

new = '''    /** 弹层快照：优化页的按钮文案 / 确认上传(N) 的状态 */
    const readSubmitPanel = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const body = textOf(document.body);
        if (!/视频选择/.test(body)) return {dialog: false, at: location.href.slice(0, 60)};
        const leaves = [...document.querySelectorAll("button, a, span, div, [class*='btn']")].filter(visible);
        return {dialog: true,
          skip: leaves.map((node) => textOf(node)).filter((item) => item && item.length <= 24
            && /无需优化|直接上传/.test(item)).slice(0, 6),
          confirm: leaves.filter((node) => /确认上传/.test(textOf(node)) && textOf(node).length <= 18)
            .map((node) => ({text: textOf(node).slice(0, 20),
              cls: String(node.className || "").slice(0, 40),
              disabled: /disabled/i.test(String(node.className || "")) || node.disabled === true}))
            .slice(0, 4),
          buttons: [...document.querySelectorAll("button")].filter(visible)
            .map((node) => textOf(node).slice(0, 20)).filter(Boolean).slice(0, 12),
          has_optimize: /视频检测|视频擦除|一键过审|一键擦除/.test(body),
          at: location.href.slice(0, 60)};
      },
    }).then((rows) => (rows || []).map((row) => row.result || {}).filter((row) => row.dialog)[0]
      || (rows || []).map((row) => row.result || {})[0] || {dialog: false}).catch(() => ({dialog: false}));
    // 选中之后弹层会切到「视频检测 / 视频擦除」优化页，等它渲染出来再动手（最多 21 秒）
    let panel = null;
    for (let beat = 0; beat < 14; beat += 1) {
      panel = await readSubmitPanel();
      if (!panel.dialog) break;
      if ((panel.skip || []).length || (panel.confirm || []).some((row) => !row.disabled)) break;
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
    progress("等优化页", Boolean(panel && ((panel.skip || []).length || panel.has_optimize)),
      `弹层${panel?.dialog ? "在" : "已关"}｜优化页 ${panel?.has_optimize ? "有" : "无"}`
      + `｜跳过按钮 ${JSON.stringify((panel?.skip || []).slice(0, 3))}`
      + `｜确认上传 ${JSON.stringify((panel?.confirm || []).slice(0, 2))}`
      + `｜按钮 ${JSON.stringify((panel?.buttons || []).slice(0, 6))}`.slice(0, 400));
    const skipOptimize = await clickByText(["无需优化，直接上传", "无需优化,直接上传", "无需优化，直接上传 ", "直接上传"]);
    await new Promise((resolve) => setTimeout(resolve, 2500));
    let stillOpen = await dialogOpen();
    const confirmClick = stillOpen
      ? await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, args: [ready.text || ""],
        func: (label) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          // 优先真正的按钮本体（<button> 或带 btn 类），别点进里面的 span
          const candidates = [...document.querySelectorAll("button, [class*='btn'], [class*='Btn']")]
            .filter(visible).filter((node) => /确认上传/.test(textOf(node)));
          const button = candidates.sort((left, right) => textOf(left).length - textOf(right).length)[0];
          if (!button) return {clicked: false};
          const before = textOf(button);
          const disabled = /disabled/i.test(String(button.className || "")) || button.disabled === true;
          const box = button.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            button.dispatchEvent(new EventType(type, base));
          }
          if (typeof button.click === "function") button.click();
          return {clicked: true, before, disabled, tag: button.tagName.toLowerCase(),
            cls: String(button.className || "").slice(0, 40)};
        },
      }).then((rows) => (rows || []).map((row) => row.result || {}).find((row) => row.clicked)
        || (rows || [])[0]?.result || {clicked: false}).catch(() => ({clicked: false}))
      : {clicked: false, skipped: true, why: "「无需优化，直接上传」点完弹层就关了"};
'''
PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("chars:", len(old), "->", len(new))
