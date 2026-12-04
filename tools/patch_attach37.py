"""7/8 段重写：确认上传后再「关弹层 → 刷新页面 → 重新定位行 → 读视频格」。

3.66 的回查是在弹层还开着、表格还是旧的情况下读格子，格子当然一直是空的
（11-27 11:49 那次就是「已点确认上传，但视频格回查没读到素材」）。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("    // 7. 点确认上传（同样要按帧注入）")
end = text.index("  } catch (error) {\n    await report(config, item.rpa_id, {\n      state: \"failed\", error_type: \"attach_basic_video_failed\",")
old = text[start:end]

new = '''    // 7. 点确认上传（按钮在弹层 iframe 里，按文字定位后按帧注入）
    const confirmClick = await chrome.scripting.executeScript({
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
      || (rows || [])[0]?.result || {clicked: false}).catch(() => ({clicked: false}));
    await new Promise((resolve) => setTimeout(resolve, 3000));
    // 点完先看看弹层是不是还开着、有没有提示（有的商品会弹二次确认/质量提示）
    const afterConfirm = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const body = textOf(document.body);
        return {dialog_open: /视频选择/.test(body),
          confirm_left: [...document.querySelectorAll("button, [class*='btn']")].filter(visible)
            .map((node) => textOf(node).slice(0, 18)).filter(Boolean).slice(0, 8),
          toast: (body.match(/[^ ]{0,20}(成功|失败|请稍后|已提交|已保存)[^ ]{0,20}/) || [""])[0].slice(0, 60),
          at: location.href.slice(0, 70)};
      },
    }).then((rows) => (rows || []).map((row) => row.result || {}).filter((row) => row.dialog_open)[0]
      || (rows || []).map((row) => row.result || {})[0] || {}).catch(() => ({}));
    progress("点确认上传", Boolean(confirmClick.clicked),
      `按钮「${String(confirmClick.before || "").slice(0, 20)}」${confirmClick.clicked ? "已点" : "没找到"}`
      + `｜3 秒后弹层${afterConfirm.dialog_open ? "还开着" : "已关"}`
      + `${afterConfirm.toast ? `｜提示：${afterConfirm.toast}` : ""}`);

    // 8. 回查：先关弹层 + 刷新页面，再按商品 ID 找回那一行读「视频」格
    const closeDialog = async () => {
      await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const node = [...document.querySelectorAll("[class*='close'], [class*='Close'], i, span, button")]
            .filter(visible)
            .filter((item) => /close/i.test(String(item.className || ""))
              || textOf(item) === "×" || textOf(item) === "✕")[0];
          if (!node) return false;
          const box = node.getBoundingClientRect();
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
          return true;
        },
      }).catch(() => []);
    };
    /** 只读：按商品 ID 找行 → 读「视频」格里的素材（不点任何东西）。 */
    const readSlot = async () => {
      const rows = await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const list = [...document.querySelectorAll(".next-table-row, tr")].filter(visible);
          const head = list.find((row) => /卖点介绍/.test(textOf(row)) && /视频/.test(textOf(row)));
          if (!head) return {ok: false, why: "表头丢了", need_search: false};
          const column = [...head.querySelectorAll(".next-table-cell, td, th")]
            .findIndex((cell) => textOf(cell).startsWith("视频"));
          const row = list.find((item) => item !== head && textOf(item).includes(pid));
          if (!row) return {ok: false, why: `表格里没有商品 ${pid}`, need_search: true};
          const cell = [...row.querySelectorAll(".next-table-cell, td, th")][column];
          if (!cell) return {ok: false, why: "这一行没有视频格"};
          const media = [...cell.querySelectorAll("img, video")].filter((node) => {
            const box = node.getBoundingClientRect();
            return box.width >= 24 && box.height >= 24;
          }).map((node) => ({tag: node.tagName.toLowerCase(),
            src: String(node.getAttribute("src") || "").slice(0, 80)}));
          return {ok: media.length > 0, media, cell_text: textOf(cell).slice(0, 60),
            cell_html: String(cell.innerHTML || "").replace(/\\s+/g, " ").slice(0, 260)};
        },
      }).catch(() => []);
      return (rows || [])[0]?.result || {ok: false, why: "回查执行失败"};
    };
    const searchTable = async () => {
      await chrome.scripting.executeScript({
        target: {tabId}, args: [productId],
        func: (pid) => {
          const box = [...document.querySelectorAll("input")]
            .find((node) => /商品|ID|名称/i.test(node.getAttribute("placeholder") || ""));
          if (!box) return false;
          const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
          setter.call(box, pid);
          box.dispatchEvent(new Event("input", {bubbles: true}));
          box.dispatchEvent(new Event("change", {bubbles: true}));
          box.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter",
            keyCode: 13, which: 13, bubbles: true}));
          box.blur();
          return true;
        },
      }).catch(() => []);
      await new Promise((resolve) => setTimeout(resolve, 4200));
    };
    let checked = {ok: false};
    for (let attempt = 0; attempt < 8 && !checked.ok; attempt += 1) {
      await new Promise((resolve) => setTimeout(resolve, attempt === 0 ? 3000 : 5000));
      if (attempt === 1) {
        // 弹层还开着时素材中心那张表是旧的，先关掉再刷新页面（刷新最稳，SPA 不会自己重排）
        await closeDialog();
        await new Promise((resolve) => setTimeout(resolve, 1200));
        await chrome.tabs.reload(tabId).catch(() => {});
        await waitForTab(tabId, 45000).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 3600));
      }
      checked = await readSlot();
      if (!checked.ok && checked.need_search) {
        await searchTable();
        checked = await readSlot();
      }
      progress("回查商品视频位", checked.ok,
        `${attempt + 1} 次：${checked.ok ? (checked.cell_text || "有素材") : (checked.why || "格子还是空的")}`.slice(0, 160));
    }
    let verify = checked;
    if (checked.ok) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      verify = await readSlot();
    }
    const checkedFinal = verify.ok ? verify : checked;
    await report(config, item.rpa_id, {
      state: checkedFinal.ok ? "ok" : "needs_review",
      error_type: checkedFinal.ok ? "" : "attach_unverified",
      message: checkedFinal.ok
        ? `商品 ${productId} 的主图视频已提交（视频格：${verify.cell_text || "有素材"}）`
        : `已点确认上传，但视频格回查没读到素材（${verify.why || verify.cell_text || "未知"}）`,
      facts: {product_id: productId, video_path: videoPath, verify: verify, confirm_click: confirmClick,
        after_confirm: afterConfirm, confirm_text: ready.text, upload_count: ready.count,
        pick: (cardPick || {}).staged ? {winner: cardPick.staged.winner, attempts: cardPick.staged.attempts} : cardPick,
        slot: slotInfo, steps: stepLog},
    });
'''
PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("chars:", len(old), "->", len(new))
