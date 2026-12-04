"""补丁：选片前先点左侧「全部」分组强制加载列表，并把候选卡片数量回报出来。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old_head = """      if ([8, 20, 32].includes(waited) && pickTries < 3) {
        pickTries += 1;"""
new_head = """      if ([6, 14, 22, 30, 38].includes(waited) && pickTries < 4) {
        pickTries += 1;
        // 先点左侧「全部」分组：弹层刚打开时列表可能是空的，点一下才拉数据
        await chrome.scripting.executeScript({
          target: {tabId, allFrames: true},
          func: () => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const group = [...document.querySelectorAll("[class*='VideoGroupList--menu-item'], li")]
              .filter(visible).filter((node) => textOf(node) === "全部")[0];
            if (!group) return {clicked: false, cards: document.querySelectorAll("[class*='videoItem']").length};
            group.click();
            return {clicked: true, cards: document.querySelectorAll("[class*='videoItem']").length,
              at: location.href.slice(0, 40)};
          },
        }).catch(() => []);"""
if old_head in text:
    text = text.replace(old_head, new_head)

# 把「没有卡片」时的候选数量带进回执
text = text.replace(
    '''              return {clicked: false, why: `没有名字含「${label}」的卡片`, at: location.href.slice(0, 50),''',
    '''              return {clicked: false, why: `没有名字含「${label}」的卡片`, at: location.href.slice(0, 50),
                cards: document.querySelectorAll("[class*='videoItem']").length,''')

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| cards refs:", text.count("cards:"))
