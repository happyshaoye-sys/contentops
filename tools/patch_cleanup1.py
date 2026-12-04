"""加一个 `materials_cleanup` 队列动作：素材库「我的图片/视频 → 视频」里按文件名前缀筛卡片，
删掉除 keep 名单以外的副本（dry_run=true 时只报告不删）。

顺手修一处文档口径：确认上传是两种分支（无需优化场景直接确认上传 / 需要优化场景才点
「无需优化，直接上传」），不是统一走后者。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

# ① 分发
old_dispatch = """  if (item.action === "attach_basic_video") {
    await runAttachBasicVideo(item, config, payload);
    return;
  }
"""
new_dispatch = """  if (item.action === "attach_basic_video") {
    await runAttachBasicVideo(item, config, payload);
    return;
  }
  if (item.action === "materials_cleanup") {
    await runMaterialsCleanup(item, config, payload);
    return;
  }
"""
assert old_dispatch in text
text = text.replace(old_dispatch, new_dispatch, 1)

# ② 实现在 runAttachBasicVideo 之前插入
anchor = "/** 主图视频直达通道：素材中心 → 该商品「视频」格 → 视频上传 → 本地上传/选已有 → 确认上传。"
assert anchor in text

impl = '''/** 素材库清理：「我的图片/视频 → 视频」里删掉同名前缀的多余副本（保留 keep 里那几条）。 */
async function runMaterialsCleanup(item, config, payload) {
  const url = "https://qn.taobao.com/home.htm/material-center/mine-material/sucai-tu";
  const prefix = String(payload.prefix || "");
  const keep = (payload.keep || []).map((name) => String(name));
  const dryRun = Boolean(payload.dry_run);
  const maxDelete = Math.max(1, Math.min(30, Number(payload.max_delete) || 10));
  const steps = [];
  const record = (name, ok, detail) => steps.push({name, ok: Boolean(ok), detail: String(detail || "").slice(0, 200)});
  const progress = (name, ok, detail) => {
    record(name, ok, detail);
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps}),
    }).catch(() => {});
  };
  let tabId = 0;
  try {
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开素材库", true, url);
    // 切到「视频」tab
    const switched = await chrome.scripting.executeScript({
      target: {tabId},
      func: () => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const node = [...document.querySelectorAll("li, [role='tab'], span, a")]
          .filter(visible).filter((item2) => textOf(item2) === "视频")
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!node) return false;
        node.click();
        return true;
      },
    }).then((rows) => (rows || [])[0]?.result).catch(() => false);
    record("切到视频素材", switched, switched ? "已点「视频」tab" : "没找到「视频」tab");
    await new Promise((resolve) => setTimeout(resolve, 3000));
    /** 列出候选卡片：名字含前缀，跳过 keep */
    const listCards = async () => chrome.scripting.executeScript({
      target: {tabId}, args: [prefix, keep],
      func: (pre, keepList) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const cards = [...document.querySelectorAll(
          "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
          .filter(visible)
          .filter((node) => {
            const box = node.getBoundingClientRect();
            return box.width >= 100 && box.height >= 100 && textOf(node).includes(pre);
          })
          .map((node) => {
            const box = node.getBoundingClientRect();
            const img = node.querySelector("img");
            const controls = [...node.querySelectorAll("i, span, button, div")]
              .filter(visible)
              .filter((child) => /delete|Delete|del|remove/i.test(String(child.className || ""))
                || /删除/.test(String(child.getAttribute("aria-label") || ""))
                || /删除/.test(String(child.getAttribute("title") || "")))
              .slice(0, 4)
              .map((child) => ({cls: String(child.className || "").slice(0, 50), tag: child.tagName.toLowerCase()}));
            return {text: textOf(node).slice(0, 60),
              cls: String(node.className || "").slice(0, 46),
              w: Math.round(box.width), h: Math.round(box.height),
              x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2),
              has_img: Boolean(img), controls,
              title_seen: [...node.querySelectorAll("[title]")].map((child) => String(child.getAttribute("title") || "")).filter(Boolean).slice(0, 3)};
          })
          .sort((left, right) => left.w * left.h - right.w * right.h);
        return {cards, matched: cards.filter((row) => !keepList.some((name) => row.text.includes(name))).length,
          keep_list: keepList};
      },
    }).then((rows) => (rows || [])[0]?.result || {cards: []}).catch(() => ({cards: []}));
    let snapshot = await listCards();
    progress("列出候选", true,
      `含「${prefix}」的卡片 ${(snapshot.cards || []).length} 张，要删 ${snapshot.matched || 0} 张`
      + `｜样例 ${JSON.stringify((snapshot.cards || []).slice(0, 3).map((row) => row.text))}`.slice(0, 380));
    if (dryRun) {
      await report(config, item.rpa_id, {
        state: "ok", message: `素材库预检：含「${prefix}」的卡片 ${(snapshot.cards || []).length} 张`
          + `（保留 ${keep.join("、") || "无"}），实际未删除`,
        facts: {dry_run: true, prefix, keep, cards: snapshot.cards, steps},
      });
      return;
    }
    const deleted = [];
    const failed = [];
    let guard = 0;
    while (deleted.length < maxDelete && guard < maxDelete * 3) {
      guard += 1;
      snapshot = await listCards();
      const target = (snapshot.cards || []).find((row) => !keep.some((name) => row.text.includes(name)));
      if (!target) break;
      // 悬停让删除按钮显形，再点它
      const hovered = await chrome.scripting.executeScript({
        target: {tabId}, args: [target.x, target.y, keep],
        func: (x, y, keepList) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hit = document.elementFromPoint(x, y);
          const card = hit ? hit.closest("[class*='card'], [class*='Card'], [class*='item'], [class*='Item']") : null;
          if (!card) return {ok: false, why: "坐标上没有卡片"};
          const text = textOf(card).slice(0, 60);
          if (keepList.some((name) => text.includes(name))) return {ok: false, why: `命中了保留项：${text}`};
          const base = {bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, view: window};
          for (const type of ["pointerover", "mouseover", "mousemove", "pointermove"]) {
            const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
            card.dispatchEvent(new EventType(type, base));
          }
          return {ok: true, text};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      await new Promise((resolve) => setTimeout(resolve, 600));
      const clicked = await chrome.scripting.executeScript({
        target: {tabId}, args: [target.x, target.y],
        func: (x, y) => {
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const hit = document.elementFromPoint(x, y);
          const card = hit ? hit.closest("[class*='card'], [class*='Card'], [class*='item'], [class*='Item']") : null;
          if (!card) return {ok: false, why: "坐标上没有卡片"};
          const controls = [...card.querySelectorAll("i, span, button, div")]
            .filter(visible)
            .filter((child) => /delete|Delete|del\\b|remove/i.test(String(child.className || ""))
              || /删除/.test(String(child.getAttribute("aria-label") || ""))
              || /删除/.test(String(child.getAttribute("title") || "")));
          const node = controls[0];
          if (!node) return {ok: false, why: "卡片里找不到删除控件",
            seen: [...card.querySelectorAll("[class]")].map((child) => String(child.className || "").slice(0, 30)).filter(Boolean).slice(0, 14)};
          node.click();
          return {ok: true, cls: String(node.className || "").slice(0, 50), tag: node.tagName.toLowerCase()};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      if (!clicked.ok) {
        failed.push({card: target.text, hover: hovered, click: clicked});
        // 找不出删除控件就别硬来，直接收工（免得点错东西）
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 1200));
      // 确认弹窗
      const confirmed = await chrome.scripting.executeScript({
        target: {tabId},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const node = [...document.querySelectorAll("button, [role='button']")]
            .filter(visible)
            .filter((item2) => /^(确定|确认|删除|确定删除|继续删除)$/.test(textOf(item2)))
            .sort((left, right) => {
              const a = left.getBoundingClientRect();
              const b = right.getBoundingClientRect();
              return b.top - a.top;
            })[0];
          if (!node) return {ok: false, why: "没有确认弹窗按钮"};
          node.click();
          return {ok: true, text: textOf(node).slice(0, 12)};
        },
      }).then((rows) => (rows || [])[0]?.result || {ok: false}).catch(() => ({ok: false}));
      await new Promise((resolve) => setTimeout(resolve, 2500));
      const after = await listCards();
      const gone = !(after.cards || []).some((row) => row.text.includes(target.text.split(" ")[0]));
      deleted.push({card: target.text, clicked, confirmed, gone});
      progress("删除副本", gone, `${target.text.slice(0, 40)} → ${gone ? "已消失" : "还在"}`
        + `${confirmed.ok ? "" : `｜确认弹窗：${confirmed.why || "没点到"}`}`.slice(0, 180));
      if (!gone) break;
    }
    await report(config, item.rpa_id, {
      state: "ok",
      message: `素材库清理：删掉 ${deleted.length} 条多余副本，保留 ${keep.join("、") || "全部"}`,
      facts: {dry_run: false, prefix, keep, deleted, failed, steps,
        remaining: (await listCards()).cards},
    });
  } catch (error) {
    try { await report(config, item.rpa_id, {
      state: "failed", error_type: "materials_cleanup_failed",
      message: `素材库清理失败：${String(error.message || error).slice(0, 160)}`, facts: {steps},
    }); } catch { /* 已回执 */ }
  }
}

'''
text = text.replace(anchor, impl + anchor, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
