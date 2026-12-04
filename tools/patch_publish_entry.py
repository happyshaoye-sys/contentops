"""发布页入口改走人类路径：深链接卡「加载中」时，退回千牛首页 → 点左侧「内容创作」→ 等表单。

深链接 https://qn.taobao.com/home.htm/content-center/unifiedPublishContent 实测永远停在加载中
（截图取证 data/_shots/buyershow-publish-not-ready-*.png），说明 SPA 必须从工作台内部路由进来。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """      // 深链接经常卡在「加载中」：中途强制 reload 一次，让 SPA 重新握手
      if (tick === 6) {
        record('深链接卡加载，重载页面', true, 'reload once');
        await chrome.tabs.reload(tabId).catch(() => {});
      }"""

new = """      // 深链接会一直停在「加载中」：退到工作台首页，按左侧菜单点进去
      if (tick === 6) {
        record("深链接卡加载，改走菜单入口", true, "回首页点「内容创作」");
        await chrome.tabs.update(tabId, {url: "https://qn.taobao.com/home.htm"}).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 6000));
        const entered = await chrome.scripting.executeScript({
          target: {tabId},
          func: () => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const labels = ["内容创作", "统一图文发布", "图文发布", "内容中心"];
            const hits = [];
            for (const label of labels) {
              const node = [...document.querySelectorAll("div, span, a, li")]
                .filter(visible).filter((item2) => textOf(item2) === label)
                .sort((left, right) => {
                  const a = left.getBoundingClientRect();
                  const b = right.getBoundingClientRect();
                  return a.width * a.height - b.width * b.height;
                })[0];
              if (!node) continue;
              const box = node.getBoundingClientRect();
              const base = {bubbles: true, cancelable: true, composed: true,
                clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
              for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown",
                "pointerup", "mouseup", "click"]) {
                const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
                node.dispatchEvent(new EventType(type, base));
              }
              if (typeof node.click === "function") node.click();
              hits.push(label);
            }
            return {clicked: hits};
          },
        }).then((rows) => (rows || [])[0]?.result || {}).catch(() => ({}));
        record("点菜单入口", Boolean(entered.clicked), JSON.stringify(entered.clicked || []));
        await new Promise((resolve) => setTimeout(resolve, 6000));
      }"""

assert old in text, "锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
