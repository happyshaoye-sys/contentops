"""弹层相关的读写一律只认 URL 带 video-selector 的那个 iframe。

3.67.7 的「等优化页」读到的是素材中心主帧（主帧正文里也有「视频选择」这几个字），
于是优化页一直是「无」，跳过按钮和确认上传也都读成了主帧的按钮。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")


def replace_block(source, start_marker, end_marker, new):
    start = source.index(start_marker)
    end = source.index(end_marker, start)
    return source[:start] + new + source[end:]


# ① clickByText：只点弹层 iframe 里的元素
new_click = '''    const clickByText = async (labels) => {
      const rows = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true}, args: [labels],
        func: (wanted) => {
          if (!/video-selector/.test(location.href)) return {clicked: false, skip: true};
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hits = [...document.querySelectorAll("button, a, span, div, [class*='btn']")]
            .filter(visible)
            .filter((node) => wanted.some((label) => textOf(node) === label))
            .sort((left, right) => textOf(left).length - textOf(right).length);
          const plain = hits[0];
          // 命中的常是按钮里的 span，往上找真正的按钮本体再点，事件才会走到 onClick
          const node = plain ? (plain.closest("button") || plain.closest("[class*='btn']") || plain) : null;
          if (!node) return {clicked: false};
          const box = node.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
          return {clicked: true, text: textOf(plain).slice(0, 30),
            tag: node.tagName.toLowerCase(), cls: String(node.className || "").slice(0, 40)};
        },
      }).catch(() => []);
      return (rows || []).map((row) => row.result || {}).find((row) => row.clicked) || {clicked: false};
    };
'''

text = replace_block(text, "    const clickByText = async (labels) => {",
                     "    const dialogOpen = async () =>", new_click)

# ② dialogOpen：弹层 iframe 里还有确认上传/无需优化 才算开着
new_open = '''    const dialogOpen = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => /video-selector/.test(location.href)
        && /确认上传|无需优化|重选视频/.test((document.body.innerText || "").replace(/\\s+/g, " ")),
    }).then((rows) => (rows || []).some((row) => row.result === true)).catch(() => false);
'''
text = replace_block(text, "    const dialogOpen = async () =>", "    /** 弹层快照：优化页的按钮文案", new_open)

# ③ readSubmitPanel：只读弹层 iframe
new_panel = '''    /** 弹层快照：优化页的按钮文案 / 确认上传(N) 的状态（只认 video-selector 这个 iframe） */
    const readSubmitPanel = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/video-selector/.test(location.href)) return {dialog: false, skip: true};
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const body = textOf(document.body);
        const leaves = [...document.querySelectorAll("button, a, span, div, [class*='btn']")].filter(visible);
        return {dialog: true, body: body.slice(0, 200),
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
          at: location.href.slice(0, 70)};
      },
    }).then((rows) => (rows || []).map((row) => row.result || {}).filter((row) => row.dialog)[0]
      || {dialog: false}).catch(() => ({dialog: false}));
'''
text = replace_block(text, "    /** 弹层快照：优化页的按钮文案", "    // 选中之后弹层会切到「视频检测", new_panel)

PATH.write_text(text, encoding="utf-8")
print("ok")
