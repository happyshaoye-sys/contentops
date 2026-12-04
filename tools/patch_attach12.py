"""补丁：用和「确认上传」轮询同一套选择器（[class*=card|item|Card|Item]）按文字找卡片。

实测该类名组合能抓到卡片文字（轮询里的 grid 样本就是它抓到的），
而 [class*='videoItem'] 在当前 DOM 里为 0。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

CARD_SELECTOR = '''[class*='card'], [class*='Card'], [class*='item'], [class*='Item']'''

# DOM 选片：按文字找卡片（取面积最小且宽度 >= 100 的那层，避免选中整页容器）
old_dom = '''            // 卡片上的 <img title="完整文件名"> 是最稳的抓手：类名会变，title/alt 不会
            const img = [...document.querySelectorAll("img")].filter(visible).find((node) =>
              `${node.getAttribute("title") || ""} ${node.getAttribute("alt") || ""}`.includes(label));
            if (!img) {
              const titles = [...document.querySelectorAll("img[title], img[alt]")]
                .slice(0, 6).map((node) => String(node.getAttribute("title") || node.getAttribute("alt") || "").slice(0, 30));
              return {clicked: false, why: `没有名字含「${label}」的卡片`, at: location.href.slice(0, 50),
                cards: document.querySelectorAll("[class*='videoItem']").length, titles};
            }
            let node = img;
            while (node && node !== document.body && node.getBoundingClientRect().width < 120) {
              node = node.parentElement;
            }
            if (!node || node === document.body) node = img.parentElement || img;'''
new_dom = '''            // 按卡片文字定位（类名会变，文字不会），取宽度 >=120 的最小一层当卡片本体
            const holders = [...document.querySelectorAll("''' + CARD_SELECTOR + '''")]
              .filter(visible)
              .filter((node) => textOf(node).includes(label))
              .map((node) => ({node, box: node.getBoundingClientRect()}))
              .filter((row) => row.box.width >= 120)
              .sort((left, right) => left.box.width * left.box.height - right.box.width * right.box.height);
            if (!holders.length) {
              return {clicked: false, why: `没有名字含「${label}」的卡片`, at: location.href.slice(0, 50),
                cards: document.querySelectorAll("[class*='videoItem']").length,
                texts: [...document.querySelectorAll("''' + CARD_SELECTOR + '''")].filter(visible)
                  .map((node) => textOf(node).slice(0, 26)).filter(Boolean).slice(0, 6)};
            }
            const node = holders[0].node;'''
if old_dom in text:
    text = text.replace(old_dom, new_dom, 1)

# 真鼠标选片：同样按文字找卡片
old_pt = '''            const img = [...document.querySelectorAll("img")].filter(visible).find((node) =>
              `${node.getAttribute("title") || ""} ${node.getAttribute("alt") || ""}`.includes(label));
            if (!img) return null;
            let card = img;
            while (card && card !== document.body && card.getBoundingClientRect().width < 120) {
              card = card.parentElement;
            }
            if (!card || card === document.body) card = img.parentElement || img;
            const target = checkbox
              ? (card.querySelector('input[type="checkbox"]') || card.querySelector('label[class*="checkbox"]') || card)
              : (img.closest("[class*='itemCover']") || img);'''
new_pt = '''            const holders = [...document.querySelectorAll("''' + CARD_SELECTOR + '''")]
              .filter(visible)
              .filter((node) => textOf(node).includes(label))
              .map((node) => ({node, box: node.getBoundingClientRect()}))
              .filter((row) => row.box.width >= 120)
              .sort((left, right) => left.box.width * left.box.height - right.box.width * right.box.height);
            if (!holders.length) return null;
            const card = holders[0].node;
            const target = checkbox
              ? (card.querySelector('input[type="checkbox"]') || card.querySelector('label[class*="checkbox"]') || card)
              : card;'''
if old_pt in text:
    text = text.replace(old_pt, new_pt, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| dom:", "holders.length" in text)
