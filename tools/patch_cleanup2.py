"""修两个会误删的地方：

1. 卡片标题被截断（`1068905091417-f8b648`，20 字、没有扩展名），拿完整文件名去 includes 永远不匹配，
   于是「保留项」会被当成可删项 —— 差点把商品位正在用的那条删掉。
   统一用 short()（去扩展名取前 20 字）双向比对。
2. 悬停后找删除控件要更宽（aria-label/title/class 都认），找不到就把卡片里的类名 dump 出来，
   绝不瞎点。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

# ① listCards：返回值加 short 形式，并用 short 过滤
old_cards = """    const listCards = async () => chrome.scripting.executeScript({
      target: {tabId}, args: [prefix, keep],
      func: (pre, keepList) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);"""
new_cards = """    const listCards = async () => chrome.scripting.executeScript({
      target: {tabId}, args: [prefix, keep],
      func: (pre, keepList) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        // 卡片标题是截断的（20 字、无扩展名），保留名单也得按同样口径裁一刀再比
        const short = (name) => String(name || "").replace(/\\.[A-Za-z0-9]{1,5}$/, "").slice(0, 20);
        const keepShorts = (keepList || []).map(short).filter(Boolean);"""
assert old_cards in text
text = text.replace(old_cards, new_cards, 1)

old_match = """        return {cards, matched: cards.filter((row) => !keepList.some((name) => row.text.includes(name))).length,
          keep_list: keepList};"""
new_match = """        return {cards, keep_list: keepList, keep_shorts: keepShorts,
          matched: cards.filter((row) => !keepShorts.some((name) => row.text.includes(name))).length};"""
assert old_match in text
text = text.replace(old_match, new_match, 1)

# ② 删除循环里的 keep 判断：改成 short 口径
old_target = """      const target = (snapshot.cards || []).find((row) => !keep.some((name) => row.text.includes(name)));"""
new_target = """      const keepShorts = (snapshot.keep_shorts || keep.map((name) => String(name)
        .replace(/\\.[A-Za-z0-9]{1,5}$/, "").slice(0, 20))).filter(Boolean);
      const target = (snapshot.cards || []).find((row) => !keepShorts.some((name) => row.text.includes(name)));"""
assert old_target in text
text = text.replace(old_target, new_target, 1)

# ③ hover 阶段的 keep 判断
old_hover = """        target: {tabId}, args: [target.x, target.y, keep],
        func: (x, y, keepList) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hit = document.elementFromPoint(x, y);
          const card = hit ? hit.closest("[class*='card'], [class*='Card'], [class*='item'], [class*='Item']") : null;
          if (!card) return {ok: false, why: "坐标上没有卡片"};
          const text = textOf(card).slice(0, 60);
          if (keepList.some((name) => text.includes(name))) return {ok: false, why: `命中了保留项：${text}`};"""
new_hover = """        target: {tabId}, args: [target.x, target.y, keepShorts],
        func: (x, y, keepShortsArg) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hit = document.elementFromPoint(x, y);
          const card = hit ? hit.closest("[class*='card'], [class*='Card'], [class*='item'], [class*='Item']") : null;
          if (!card) return {ok: false, why: "坐标上没有卡片"};
          const text = textOf(card).slice(0, 60);
          const keepList = keepShortsArg || [];
          if (keepList.some((name) => text.includes(name))) return {ok: false, why: `命中了保留项：${text}`};"""
assert old_hover in text
text = text.replace(old_hover, new_hover, 1)

# ④ 点击阶段：删除控件识别更宽 + 失败时 dump 类名
old_click = """          const controls = [...card.querySelectorAll("i, span, button, div")]
            .filter(visible)
            .filter((child) => /delete|Delete|del\\b|remove/i.test(String(child.className || ""))
              || /删除/.test(String(child.getAttribute("aria-label") || ""))
              || /删除/.test(String(child.getAttribute("title") || "")));
          const node = controls[0];
          if (!node) return {ok: false, why: "卡片里找不到删除控件",
            seen: [...card.querySelectorAll("[class]")].map((child) => String(child.className || "").slice(0, 30)).filter(Boolean).slice(0, 14)};"""
new_click = """          const controls = [...card.querySelectorAll("i, span, button, div, [class*='icon']")]
            .filter(visible)
            .filter((child) => /delete|Delete|del\\b|remove|trash/i.test(String(child.className || ""))
              || /删除/.test(String(child.getAttribute("aria-label") || ""))
              || /删除/.test(String(child.getAttribute("title") || ""))
              || /删除/.test(String(child.innerText || "")));
          const node = controls[0];
          if (!node) return {ok: false, why: "卡片里找不到删除控件",
            seen: [...card.querySelectorAll("[class]")].map((child) => String(child.className || "").slice(0, 40))
              .filter(Boolean).slice(0, 24)};"""
assert old_click in text
text = text.replace(old_click, new_click, 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
