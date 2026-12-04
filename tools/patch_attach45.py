"""提交前先分清两种场景，再决定走哪条路：

· 无需优化场景：弹层里只有「确认上传(N)」→ 直接点它提交；
· 需要优化场景：弹层自己提示「待优化 / 优化后即可上传 / N 个问题」→ 点「确认上传(N)」后
  会切到视频优化页（microapp/video-embed/smart-cut），真正的提交口是「无需优化，直接上传」。

以前回执里只有一句「按无需优化，直接上传」，看不出这次到底是哪种场景，补上判断与取证。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

anchor = """    let confirmClick = {clicked: false};
    let skipOptimize = {clicked: false};"""
assert anchor in text

new = """    // 场景判断：弹层自己给的提示里带「待优化 / 优化后即可上传 / N 个问题」就是需要优化那种
    const scenario = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/video-selector/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const body = textOf(document.body);
        if (!/确认上传/.test(body)) return null;
        const needOptimize = /待优化|优化后即可上传|封面主体不完整|画质清晰度|\\d+\\s*个问题/.test(body);
        const hint = (body.match(/[^ ]{0,26}(待优化|优化后即可上传|封面主体不完整|画质清晰度|\\d+\\s*个问题)[^ ]{0,26}/)
          || [""])[0].slice(0, 90);
        return {needs_optimize: needOptimize, hint,
          confirm_text: (body.match(/确认上传\\s*\\(\\s*\\d+\\s*\\)/) || [""])[0]};
      },
    }).then((rows) => (rows || []).map((row) => row.result).find(Boolean)
      || {needs_optimize: false, hint: ""}).catch(() => ({needs_optimize: false, hint: ""}));
    progress("判断视频场景", true, scenario.needs_optimize
      ? `需要优化场景（${scenario.hint || "检测到质量问题"}）→ 提交后要走「无需优化，直接上传」`
      : "无需优化场景 → 直接点「确认上传(N)」即可");
    let confirmClick = {clicked: false};
    let skipOptimize = {clicked: false};"""

text = text.replace(anchor, new, 1)

# 提交循环：把场景也写进每拍 trace 的首行，并在报告里带上
text = text.replace(
    """      submitTrace.push({beat, frames: frames.map((row) => ({frame: row.frameId, url: row.url,
        items: (row.items || []).slice(0, 6).map((item) => item.text)}))});""",
    """      submitTrace.push({beat, scenario: scenario.needs_optimize ? "need_optimize" : "direct",
        frames: frames.map((row) => ({frame: row.frameId, url: row.url,
          items: (row.items || []).slice(0, 6).map((item) => item.text)}))});""", 1)

text = text.replace(
    """    progress("提交到商品视频位", submitDone,
      `按「${skipOptimize.clicked ? `无需优化，直接上传(${skipOptimize.tag})`
        : confirmClick.clicked ? `确认上传(${confirmClick.tag})` : "没点到"}"`""",
    """    progress("提交到商品视频位", submitDone,
      `${scenario.needs_optimize ? "需要优化场景" : "无需优化场景"}｜按「${skipOptimize.clicked
        ? `无需优化，直接上传(${skipOptimize.tag})`
        : confirmClick.clicked ? `确认上传(${confirmClick.tag})` : "没点到"}"`""", 1)

text = text.replace(
    """        skip_optimize: skipOptimize, submit_trace: submitTrace,""",
    """        skip_optimize: skipOptimize, submit_trace: submitTrace, scenario,""", 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
