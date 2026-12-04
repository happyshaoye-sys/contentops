"""补丁：点完「确认上传」后不要只查一次，轮询视频格最多 90 秒（平台要转码/审核后才写进格子）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """    await new Promise((resolve) => setTimeout(resolve, 6000));

    // 8. 回查：视频格里出现素材"""
new = """    // 8. 回查：视频格里出现素材（转码/审核要时间，轮询最多 90 秒）
    let checked = {ok: false};
    for (let waited = 0; waited < 18 && !checked.ok; waited += 1) {
      await new Promise((resolve) => setTimeout(resolve, 5000));
      const [probe] = await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const rows = [...document.querySelectorAll(".next-table-row, tr")].filter(visible);
          const head = rows.find((row) => /卖点介绍/.test(textOf(row)) && /视频/.test(textOf(row)));
          if (!head) return {ok: false, why: "表头丢了"};
          const column = [...head.querySelectorAll(".next-table-cell, td, th")]
            .findIndex((item) => textOf(item).startsWith("视频"));
          const row = rows.find((item) => item !== head && textOf(item).includes(pid));
          if (!row) return {ok: false, why: "行丢了"};
          const cell = [...row.querySelectorAll(".next-table-cell, td, th")][column];
          const text = textOf(cell);
          const hasThumb = Boolean(cell && (cell.querySelector("img, video") || /\\d+/.test(text)));
          return {ok: hasThumb, cell_text: text.slice(0, 40)};
        },
      }).catch(() => [{result: {ok: false, why: "回查失败"}}]);
      checked = (probe || {}).result || {ok: false};
      progress("回查商品视频位", checked.ok, `${waited + 1} 次：${checked.cell_text || checked.why || ""}`);
    }
    const verifyTmp = [{}];"""
if old in text:
    text = text.replace(old, new, 1)

# 让后面原有的那一次回查复用轮询结果（避免重复代码/变量冲突）
old2 = """    const [verify] = await chrome.scripting.executeScript({
      target: {tabId}, args: [productId],
      func: (pid) => {"""
new2 = """    const [verify] = checked.ok ? [{result: checked}] : await chrome.scripting.executeScript({
      target: {tabId}, args: [productId],
      func: (pid) => {"""
if old2 in text:
    text = text.replace(old2, new2, 1)

text = text.replace("    const checked = (verify || {}).result || {};",
                    "    const checkedFinal = (verify || {}).result || checked;")
text = text.replace("      state: checked.ok ? \"ok\" : \"needs_review\",",
                    "      state: checkedFinal.ok ? \"ok\" : \"needs_review\",")
text = text.replace("      error_type: checked.ok ? \"\" : \"attach_unverified\",",
                    "      error_type: checkedFinal.ok ? \"\" : \"attach_unverified\",")
text = text.replace("      message: checked.ok\n", "      message: checkedFinal.ok\n")
text = text.replace('      message: checked.ok', '      message: checkedFinal.ok')

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| poll verify:", "回查商品视频位" in text)
