"""按商品ID找行做稳：填完校验 value，失败重搜 3 次（间隔 5s），并把每次的搜索回执写进 facts。

原来只搜一次、等 4.2s，遇到表格还在加载就判「没找到」，这一轮就白跑了。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """      await new Promise((resolve) => setTimeout(resolve, 4200));
      cellInfo = await findRow();
    }
    progress("定位商品行", cellInfo.found,
      cellInfo.found ? `视频列下标 ${cellInfo.column}` : cellInfo.why);
    if (!cellInfo.found) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "attach_no_row",
        message: `素材中心里没找到商品 ${productId}：${cellInfo.why || "未知"}`
          + (searched ? "（已按 ID 搜索）" : ""),
        facts: {product_id: productId, cell_info: cellInfo},
      });
      return;
    }"""

new = """      await new Promise((resolve) => setTimeout(resolve, 4200));
      cellInfo = await findRow();
    }
    // 还没找到就重搜：表格有时还在加载，第一次注入的搜索会被顶掉（偶发，不能一次就判死）
    const searchLogTable = [];
    for (let attempt = 0; !cellInfo.found && attempt < 3; attempt += 1) {
      const injectedSearch = await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const box = [...document.querySelectorAll("input")]
            .find((node) => /商品|ID|名称/i.test(node.getAttribute("placeholder") || ""));
          if (!box) {
            return {searched: false, why: "没有搜索框",
              placeholders: [...document.querySelectorAll("input")]
                .map((node) => String(node.getAttribute("placeholder") || "")).slice(0, 8)};
          }
          box.focus();
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
          setter.call(box, "");
          box.dispatchEvent(new Event("input", {bubbles: true}));
          setter.call(box, pid);
          box.dispatchEvent(new Event("input", {bubbles: true}));
          box.dispatchEvent(new Event("change", {bubbles: true}));
          for (const type of ["keydown", "keypress", "keyup"]) {
            box.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
              keyCode: 13, which: 13, bubbles: true, cancelable: true}));
          }
          box.blur();
          return {searched: true, value: String(box.value || ""),
            placeholder: String(box.getAttribute("placeholder") || "")};
        },
      }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
      await new Promise((resolve) => setTimeout(resolve, 5000));
      cellInfo = await findRow();
      searchLogTable.push({attempt: attempt + 1, injected: injectedSearch,
        found: Boolean(cellInfo.found), why: cellInfo.why || ""});
      if (cellInfo.found) break;
    }
    progress("定位商品行", cellInfo.found,
      cellInfo.found ? `视频列下标 ${cellInfo.column}`
        + (searchLogTable.length ? `（重搜 ${searchLogTable.length} 次后找到）` : "")
        : `${cellInfo.why || "未知"}｜重搜 ${searchLogTable.length} 次仍未出现`);
    if (!cellInfo.found) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "attach_no_row",
        message: `素材中心里没找到商品 ${productId}：${cellInfo.why || "未知"}`
          + (searched ? "（已按 ID 搜索）" : ""),
        facts: {product_id: productId, cell_info: cellInfo, table_search: searchLogTable},
      });
      return;
    }"""

assert old in text, "findRow 重试锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
