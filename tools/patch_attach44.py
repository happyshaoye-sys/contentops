"""提交段改成「全帧 dump + 按文字点到为止」的循环，兼容两种视频：

· 能直接传的：弹层里只有「确认上传(N)」→ 点它；
· 被检测出要优化的：选中后弹层切到「视频检测/视频擦除」页，多出「无需优化，直接上传」→ 点它。

每拍把所有帧里相关按钮都 dump 进回执，下一轮不用再猜 DOM 长什么样。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("    const warnPanel = await readOptimizePanel();")
stop_marker = '    // 8. 回查：先关弹层 + 刷新页面，再按商品 ID 找回那一行读「视频」格'
end = text.index(stop_marker, start)

new = '''    /** 所有帧里和「提交」相关的可点文字（按钮/链接/文本层都收） */
    const dumpSubmitTargets = async () => chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        if (!/^https?:/.test(location.href)) return null;
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const items = [...document.querySelectorAll("button, a, [role='button'], span, div")]
          .filter(visible)
          .map((node) => ({text: textOf(node), tag: node.tagName.toLowerCase(),
            cls: String(node.className || "").slice(0, 34)}))
          .filter((row) => row.text && row.text.length <= 26
            && /无需优化|直接上传|确认上传|一键过审|重选视频|手动优化/.test(row.text))
          .slice(0, 10);
        return {url: location.href.slice(0, 90), items};
      },
    }).then((rows) => (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
      .filter((row) => row && (row.items || []).length)).catch(() => []);
    /** 按文字点（span/div/a/button 都试，取文字最短那层，再往上找可点容器） */
    const clickText = async (patterns) => chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: [patterns],
      func: (wanted) => {
        if (!/^https?:/.test(location.href)) return {clicked: false};
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const hits = [];
        for (const node of document.querySelectorAll("button, a, [role='button'], span, div")) {
          if (!visible(node)) continue;
          const text = textOf(node);
          if (!text || text.length > 26) continue;
          if (!wanted.some((pattern) => new RegExp(pattern).test(text))) continue;
          hits.push({node, text});
        }
        hits.sort((left, right) => left.text.length - right.text.length);
        const hit = hits[0];
        if (!hit) return {clicked: false, why: `没有文字匹配 ${wanted.join("/")} 的元素`};
        const clickable = hit.node.closest("button, [role='button'], a") || hit.node;
        clickable.click();
        return {clicked: true, text: hit.text.slice(0, 26), tag: clickable.tagName.toLowerCase(),
          cls: String(clickable.className || "").slice(0, 50), at: location.href.slice(0, 60)};
      },
    }).then((rows) => (rows || []).map((row) => row.result || {}).find((row) => row.clicked)
      || {clicked: false}).catch(() => ({clicked: false}));
    const dialogStillOpen = async () => {
      const frames = await dumpSubmitTargets();
      return frames.some((row) => (row.items || []).some((item) => /确认上传|无需优化|重选视频/.test(item.text)));
    };
    let confirmClick = {clicked: false};
    let skipOptimize = {clicked: false};
    let submitTrace = [];
    let submitDone = false;
    for (let beat = 0; beat < 14 && !submitDone; beat += 1) {
      const frames = await dumpSubmitTargets();
      submitTrace.push({beat, frames: frames.map((row) => ({frame: row.frameId, url: row.url,
        items: (row.items || []).slice(0, 6).map((item) => item.text)}))});
      const hasSkip = frames.some((row) => (row.items || []).some((item) => /无需优化|直接上传/.test(item.text)));
      const hasConfirm = frames.some((row) => (row.items || []).some((item) => /确认上传/.test(item.text)));
      if (hasSkip && !skipOptimize.clicked) {
        // 被检测出要优化：这一页的真正提交口是「无需优化，直接上传」
        skipOptimize = await clickText(["无需优化，直接上传", "无需优化,直接上传", "无需优化", "直接上传"]);
      } else if (hasConfirm && !confirmClick.closed) {
        confirmClick = await clickText(["确认上传"]);
      } else if (!hasConfirm && !hasSkip) {
        submitDone = true;
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 2600));
      submitDone = !(await dialogStillOpen());
    }
    const afterConfirm = {frames: (submitTrace[submitTrace.length - 1] || {}).frames || [],
      dialog_closed: submitDone};
    progress("提交到商品视频位", submitDone,
      `按「${skipOptimize.clicked ? `无需优化，直接上传(${skipOptimize.tag})`
        : confirmClick.clicked ? `确认上传(${confirmClick.tag})` : "没点到"}"`
      + `｜弹层${submitDone ? "已关" : "还开着"}`.slice(0, 200));

'''
PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("ok")
