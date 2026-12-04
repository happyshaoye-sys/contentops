"""补丁：用 img[title]/img[alt] 里的完整文件名定位卡片（类名会变，图片的 title 不会）。

之前用 [class*='videoItem'] 找卡片，实际 DOM 里已经找不到该类名，导致永远「没有卡片」。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) DOM 选片：改成按 img title/alt 定位
old_dom = '''            // 卡片本体是 div.VideoList--videoItem--xxxx，里面还有 div.VideoList--itemCover--xxxx（缩略图）
            const title = [...document.querySelectorAll(
              "[class*='videoItem'], [class*='VideoList--videoItem'], [class*='itemCover']")]
              .filter(visible)
              .filter((node) => !/title/i.test(String(node.className || "")))
              .filter((node) => textOf(node).includes(label))[0];
            if (!title) {
              return {clicked: false, why: `没有名字含「${label}」的卡片`, at: location.href.slice(0, 50),
                cards: document.querySelectorAll("[class*='videoItem']").length,
                classes: [...document.querySelectorAll("[class*='videoItem']")].slice(0, 6)
                  .map((node) => String(node.className || "").slice(0, 40))};
            }
            let node = title;
            let holder = node;
            while (holder && holder !== document.body
              && holder.getBoundingClientRect().width < 80) {
              holder = holder.parentElement;
            }
            if (holder && holder !== document.body) node = holder;'''
new_dom = '''            // 卡片上的 <img title="完整文件名"> 是最稳的抓手：类名会变，title/alt 不会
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
if old_dom in text:
    text = text.replace(old_dom, new_dom, 1)

# 2) 真鼠标选片：同样按 img title/alt 定位
old_pt = '''            const card = [...document.querySelectorAll("[class*='videoItem']")].filter(visible)
              .filter((node) => textOf(node).includes(label))[0];
            if (!card) return null;
            const target = checkbox
              ? (card.querySelector('input[type="checkbox"]') || card.querySelector('label[class*="checkbox"]') || card)
              : (card.querySelector("[class*='itemCover']") || card);'''
new_pt = '''            const img = [...document.querySelectorAll("img")].filter(visible).find((node) =>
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
if old_pt in text:
    text = text.replace(old_pt, new_pt, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| dom:", "img[title], img[alt]" in text, "| point:", 'includes(label));\n            if (!img) return null;' in text)
