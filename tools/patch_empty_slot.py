"""视频格里已有视频时不会弹「视频上传」菜单 → 改走右侧「商品视频」的空坑位（⊕）。

商品有 5 个视频坑位，已有 1 条时其余 4 个是空的；点空坑位同样会打开「视频选择」弹层。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """    progress("点开视频上传菜单", Boolean(((menu || {}).result || {}).clicked), "视频上传");
    if (!((menu || {}).result || {}).clicked) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "attach_no_menu",
        message: `商品 ${productId} 的视频格没弹出「视频上传」菜单`,
        facts: {product_id: productId},
      });
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 5000));"""

new = """    let menuOpened = Boolean(((menu || {}).result || {}).clicked);
    progress("点开视频上传菜单", menuOpened, "视频上传");
    // 视频格里已经有视频时这一格不弹菜单（老坑）：改点右侧「商品视频」里的空坑位（⊕）
    let slotOpen = null;
    if (!menuOpened) {
      const slotClick = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const inRight = (node) => {
            const box = node.getBoundingClientRect();
            return box.left > window.innerWidth * 0.5 && box.width >= 30 && box.height >= 30;
          };
          const pool = [...document.querySelectorAll(
            "[class*='multiMedia'] *, [class*='MultiMedia'] *, [class*='ImageItem'] *, [class*='imageItem'] *,"
            + " [class*='add'], [class*='Add'], [class*='plus'], [class*='upload'] *, [class*='empty']")]
            .filter(visible).filter(inRight);
          // 空坑位的特征是「没有 img/背景图，但有加号图标」，取面积最小的那一层当点击目标
          const empties = pool
            .filter((node) => !node.querySelector("img") && !node.querySelector("video"))
            .filter((node) => /add|Add|plus|upload|empty|multiMedia|ImageItem/i.test(String(node.className || "")))
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .filter((row) => row.box.width >= 30 && row.box.width <= 200 && row.box.height >= 30)
            .sort((left, right) => left.box.width * left.box.height - right.box.width * right.box.height);
          if (!empties.length) {
            return {clicked: false, why: "右侧没找到空视频坑位",
              seen: [...document.querySelectorAll("[class*='multiMedia'], [class*='ImageItem']")]
                .filter(visible).map((node) => ({
                  cls: String(node.className || "").slice(0, 46),
                  text: textOf(node).slice(0, 16),
                  w: Math.round(node.getBoundingClientRect().width)})).slice(0, 8)};
          }
          const node = empties[0].node;
          const box = empties[0].box;
          const base = {bubbles: true, cancelable: true, composed: true,
            clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
          for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            node.dispatchEvent(new EventType(type, base));
          }
          if (typeof node.click === "function") node.click();
          return {clicked: true, cls: String(node.className || "").slice(0, 46),
            x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2)};
        },
      }).then((rows) => (rows || [])[0]?.result || {clicked: false}).catch(() => ({clicked: false}));
      slotOpen = slotClick;
      progress("点空视频坑位", Boolean(slotClick.clicked),
        slotClick.clicked ? `已点空坑位（${slotClick.cls}）` : `没点到：${slotClick.why || "未知"}`);
      if (slotClick.clicked) {
        // 空坑位点开同样是「视频选择」弹层，等它出现
        for (let beat = 0; beat < 8 && !menuOpened; beat += 1) {
          await new Promise((resolve) => setTimeout(resolve, 1500));
          const [ready] = await chrome.scripting.executeScript({
            target: {tabId},
            func: () => [...document.querySelectorAll("iframe")].some((node) => /video-selector/.test(node.src || "")),
          }).catch(() => []);
          menuOpened = Boolean((ready || {}).result);
        }
        progress("空坑位弹层", menuOpened, menuOpened ? "「视频选择」弹层已出现" : "等不到弹层");
      }
    }
    if (!menuOpened) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "attach_no_menu",
        message: `商品 ${productId} 的视频格没弹出「视频上传」菜单，空坑位也没打开弹层`,
        facts: {product_id: productId, slot_open: slotOpen, slot: slotInfo},
      });
      return;
    }
    await new Promise((resolve) => setTimeout(resolve, 5000));"""

assert old in text, "菜单失败锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
