"""买家秀 · 种草发布页填表（执行端 RPA）。

页面：https://qn.taobao.com/home.htm/content-center/unifiedPublishContent
流程：等表单就绪 → 选图（按关键词在弹层里搜选）→ 填标题/正文 → 添加商品 → 内容无需标注
      → 发布内容 → 二次确认 → 等成功信号。
payload.dry_run=true 时只填表不点发布（用来验证选择器）。

选择器依据 sucai-filler v5.4.238 的 seed_pic_helper.js（线上验证过的）：
  titleInput 'input[placeholder*="标题"]'、bodyArea 'textarea'、addGoodsText '添加商品'、
  goodsSearchPh /商品关键词|商品ID/、publishText '发布内容'、confirmTexts ['确认','确定','确认发布']、
  declText '内容无需标注'、readyTexts ['上传图片','图文描述']、uploadTileText '点击上传图片'
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def patch(path, pairs):
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    for old, new, label in pairs:
        assert old in text, f"{path} 锚点没找到：{label}"
        text = text.replace(old, new, 1)
        print(f"  ✓ {path} {label}")
    file.write_text(text, encoding="utf-8")


impl = '''/** 买家秀 · 种草发布页填表。dry_run=true 只填表不发布。 */
async function runBuyershowPublish(item, config, payload) {
  const url = "https://qn.taobao.com/home.htm/content-center/unifiedPublishContent";
  const productId = String(payload.product_id || "");
  const keyword = String(payload.keyword || "");
  const wantCount = Math.max(1, Math.min(9, Number(payload.count) || 4));
  const title = String(payload.title || "").slice(0, 30);
  const body = String(payload.body || "").slice(0, 1000);
  const dryRun = Boolean(payload.dry_run);
  const steps = [];
  const record = (name, ok, detail) => steps.push({
    name, ok: Boolean(ok), detail: String(detail || "").slice(0, 240)});
  const progress = (name, ok, detail) => {
    record(name, ok, detail);
    request(config, "/api/content/progress", {
      method: "POST",
      body: JSON.stringify({rpa_id: item.rpa_id, steps}),
    }).catch(() => {});
  };
  const run = async (func, args, label) => {
    const rows = await chrome.scripting.executeScript({
      target: {tabId, allFrames: true}, args: args || [], func,
    }).catch((error) => [{result: {ok: false, why: String(error.message || error)}}]);
    const list = (rows || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
    const hit = list.find((row) => row.ok) || list[0] || {ok: false, why: "没有返回"};
    const row = Array.isArray(hit) ? hit[0] : hit;
    record(label, row.ok, row.ok ? (row.detail || row.note || "") : (row.why || "失败"));
    return row;
  };
  let tabId = 0;
  try {
    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;
    await waitForTab(tabId, 45000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 4000));
    const ready = await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const body = textOf(document.body);
      const hasTitle = Boolean(document.querySelector('input[placeholder*="标题"]'));
      return {ok: hasTitle || /上传图片|图文描述/.test(body),
        detail: hasTitle ? "标题输入框已就绪" : "页面文本就绪",
        at: location.href.slice(0, 80), sample: body.slice(0, 120)};
    }, [], "表单就绪");
    if (!ready.ok) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_not_ready",
        message: `种草发布页 15s 内没就绪：${ready.sample || ready.why || ""}`,
        facts: {url, steps},
      });
      return;
    }
    // ① 选图：点开图片位的弹层，在弹层里按关键词搜选
    const opened = await run((word) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const tile = [...document.querySelectorAll("div, span, a, button")]
        .filter(visible).filter((node) => /点击上传图片|上传图片/.test(textOf(node)))
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!tile) return {ok: false, why: "没找到「上传图片」图位"};
      tile.click();
      return {ok: true, detail: `已点图位（${textOf(tile).slice(0, 12)}）`, keyword: word};
    }, [keyword], "点开图片位");
    await new Promise((resolve) => setTimeout(resolve, 3500));
    // 弹层里按关键词搜索
    const searched = await run((word) => {
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const inputs = [...document.querySelectorAll("input")].filter(visible)
        .filter((node) => /搜索|关键词|名称/.test(String(node.getAttribute("placeholder") || "")));
      const input = inputs[0];
      if (!input) {
        return {ok: false, why: "弹层里没有搜索框",
          frames: location.href.slice(0, 80)};
      }
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      setter.call(input, word);
      input.dispatchEvent(new Event("input", {bubbles: true}));
      input.dispatchEvent(new Event("change", {bubbles: true}));
      for (const type of ["keydown", "keypress", "keyup"]) {
        input.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
          keyCode: 13, which: 13, bubbles: true, cancelable: true}));
      }
      return {ok: true, detail: `已搜「${word}」`, at: location.href.slice(0, 70)};
    }, [keyword], "弹层搜索");
    await new Promise((resolve) => setTimeout(resolve, 4000));
    // 勾选图卡：按关键词匹配，点它的 checkbox / 缩略图
    const picked = await run((word, count) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const cards = [...document.querySelectorAll(
        "[class*='item'], [class*='Item'], [class*='card'], [class*='Card']")]
        .filter(visible)
        .filter((node) => {
          const box = node.getBoundingClientRect();
          return box.width >= 80 && box.height >= 80;
        })
        .filter((node) => textOf(node).includes(word)
          || [...node.querySelectorAll("img")].some((img) => String(img.getAttribute("alt") || img.getAttribute("title") || "").includes(word)));
      const chosen = [];
      for (const card of cards.slice(0, count)) {
        const input = card.querySelector('input[type="checkbox"]');
        const label = input ? input.closest("label") : card.querySelector("label[class*='checkbox']");
        const img = card.querySelector("img") || card;
        const target = label || input || img;
        if (!target) continue;
        const box = target.getBoundingClientRect();
        const base = {bubbles: true, cancelable: true, composed: true,
          clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, view: window};
        for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
          const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
          target.dispatchEvent(new EventType(type, base));
        }
        if (typeof target.click === "function") target.click();
        chosen.push(textOf(card).slice(0, 24));
      }
      return {ok: chosen.length > 0, picked: chosen.length, texts: chosen,
        why: chosen.length ? "" : "没匹配到关键词图片卡"};
    }, [keyword, wantCount], "选图");
    await new Promise((resolve) => setTimeout(resolve, 1500));
    // 弹层「确定/确认」
    const confirmed = await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const button = [...document.querySelectorAll("button, [role='button'], div, span")]
        .filter(visible).filter((node) => /^(确定|确认|完成|使用)$/.test(textOf(node)))
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return b.bottom - a.bottom;
        })[0];
      if (!button) return {ok: false, why: "弹层里没有确定按钮"};
      button.click();
      return {ok: true, detail: `已点「${textOf(button).slice(0, 8)}」`};
    }, [], "确认选图");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    // ② 填标题与正文
    await run((value) => {
      const input = document.querySelector('input[placeholder*="标题"]');
      if (!input) return {ok: false, why: "没有标题输入框"};
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
      input.focus();
      setter.call(input, value);
      input.dispatchEvent(new Event("input", {bubbles: true}));
      input.dispatchEvent(new Event("change", {bubbles: true}));
      return {ok: true, detail: `标题 ${value.length} 字`};
    }, [title], "填标题");
    await run((value) => {
      const area = document.querySelector("textarea");
      if (!area) return {ok: false, why: "没有正文输入框"};
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
      area.focus();
      setter.call(area, value);
      area.dispatchEvent(new Event("input", {bubbles: true}));
      area.dispatchEvent(new Event("change", {bubbles: true}));
      return {ok: true, detail: `正文 ${value.length} 字`};
    }, [body], "填正文");
    // ③ 挂商品
    const goods = await run((pid) => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const trigger = [...document.querySelectorAll("div, span, a, button")]
        .filter(visible).filter((node) => textOf(node) === "添加商品")
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!trigger) return {ok: false, why: "没找到「添加商品」"};
      trigger.click();
      return {ok: true, detail: "已点「添加商品」", pid};
    }, [productId], "添加商品入口");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    if (goods.ok) {
      await run((pid) => {
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const input = [...document.querySelectorAll("input")].filter(visible)
          .find((node) => /商品关键词|商品ID|商品/.test(String(node.getAttribute("placeholder") || "")));
        if (!input) return {ok: false, why: "商品搜索框没出现"};
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
        setter.call(input, pid);
        input.dispatchEvent(new Event("input", {bubbles: true}));
        input.dispatchEvent(new Event("change", {bubbles: true}));
        for (const type of ["keydown", "keypress", "keyup"]) {
          input.dispatchEvent(new KeyboardEvent(type, {key: "Enter", code: "Enter",
            keyCode: 13, which: 13, bubbles: true, cancelable: true}));
        }
        return {ok: true, detail: `已搜商品 ${pid}`};
      }, [productId], "搜商品");
      await new Promise((resolve) => setTimeout(resolve, 3500));
      await run((pid) => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const result = [...document.querySelectorAll("div, li, span")]
          .filter(visible).filter((node) => textOf(node).includes(pid))
          .sort((left, right) => {
            const a = left.getBoundingClientRect();
            const b = right.getBoundingClientRect();
            return a.width * a.height - b.width * b.height;
          })[0];
        if (!result) return {ok: false, why: `搜索结果里没有 ${pid}`};
        result.click();
        return {ok: true, detail: "已选商品结果"};
      }, [productId], "选商品");
      await new Promise((resolve) => setTimeout(resolve, 1500));
      await run(() => {
        const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const button = [...document.querySelectorAll("button, [role='button']")]
          .filter(visible).filter((node) => /^(确定|确认|添加)$/.test(textOf(node)))[0];
        if (!button) return {ok: false, why: "商品弹窗没有确定按钮"};
        button.click();
        return {ok: true, detail: "已确认商品"};
      }, [], "确认商品");
    }
    // ④ 内容无需标注
    await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const option = [...document.querySelectorAll("div, span, label")]
        .filter(visible).filter((node) => textOf(node) === "内容无需标注")[0];
      if (!option) return {ok: false, why: "没有「内容无需标注」选项（可能已默认）"};
      option.click();
      return {ok: true, detail: "已选「内容无需标注」"};
    }, [], "创作者声明");
    await new Promise((resolve) => setTimeout(resolve, 1200));
    if (dryRun) {
      await report(config, item.rpa_id, {
        state: "ok", message: "dry-run：表单已填完，未点发布",
        facts: {url, product_id: productId, keyword, title, body_len: body.length,
          dry_run: true, steps},
      });
      return;
    }
    // ⑤ 发布 + 二次确认
    const published = await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const button = [...document.querySelectorAll("button, [role='button'], div, span")]
        .filter(visible).filter((node) => textOf(node) === "发布内容")
        .sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return a.width * a.height - b.width * b.height;
        })[0];
      if (!button) return {ok: false, why: "没找到「发布内容」"};
      button.click();
      return {ok: true, detail: "已点「发布内容」"};
    }, [], "点发布");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    await run(() => {
      const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
      const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
      const button = [...document.querySelectorAll("button, [role='button']")]
        .filter(visible).filter((node) => /^(确认|确定|确认发布)$/.test(textOf(node)))[0];
      if (!button) return {ok: false, why: "没有二次确认按钮（可能直接发布了）"};
      button.click();
      return {ok: true, detail: `已点「${textOf(button).slice(0, 6)}」`};
    }, [], "二次确认");
    // ⑥ 等成功信号
    let done = {ok: false};
    for (let tick = 0; tick < 12 && !done.ok; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 3000));
      done = await run(() => {
        const body = (document.body.innerText || "").replace(/\\s+/g, " ");
        const hit = /发布成功|已发布|提交成功|审核中/.test(body);
        return {ok: hit, detail: hit ? "页面出现成功信号" : "",
          why: hit ? "" : `未出现成功信号（${location.href.slice(-40)}）`};
      }, [], "等发布结果");
      if (done.ok) break;
    }
    await report(config, item.rpa_id, {
      state: done.ok ? "ok" : "needs_review",
      error_type: done.ok ? "" : "buyershow_publish_unconfirmed",
      message: done.ok
        ? `买家秀已发布：商品 ${productId}｜标题「${title}」`
        : `点了发布但没读到成功信号，请人工确认（结果未确认，不会自动重发）`,
      facts: {url, product_id: productId, keyword, title, body_len: body.length,
        picked: picked.picked || 0, published: published.ok, steps},
    });
  } catch (error) {
    try {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_publish_failed",
        message: `种草发布失败：${String(error.message || error).slice(0, 160)}`,
        facts: {url, product_id: productId, steps},
      });
    } catch { /* 已回执 */ }
  }
}

'''

patch("product-page-extension/background.js", [
    ("""/** 买家秀 · 把 4 张图传进图片空间（文件名 种草<尾号>-N.jpg），并按关键词回查数量。 */""",
     impl + """/** 买家秀 · 把 4 张图传进图片空间（文件名 种草<尾号>-N.jpg），并按关键词回查数量。 */""",
     "实现"),
    ("""  if (item.action === "buyershow_space_upload") {""",
     """  if (item.action === "buyershow_publish") {
    await runBuyershowPublish(item, config, payload);
    return;
  }
  if (item.action === "buyershow_space_upload") {""", "分发"),
])

patch("contentops/engine.py", [
    ("""def enqueue_buyershow_space_upload(connection, shop_id, keyword, urls, names):""",
     '''def enqueue_buyershow_publish(connection, shop_id, product_id, keyword, title, body,
                             topics=(), count=4, dry_run=False):
    """买家秀：种草发布页填表（dry_run 只填不发）。"""
    payload = {"module": "content", "shop_id": shop_id, "product_id": str(product_id),
               "keyword": str(keyword), "title": str(title)[:30], "body": str(body)[:1000],
               "topics": [str(value) for value in (topics or [])][:10],
               "count": int(count), "dry_run": bool(dry_run)}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_publish', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 种草发布", "排队",
           detail=f"商品 {product_id}｜关键词 {keyword}{'（只填不发）' if dry_run else ''}")
    return rpa_id


def finish_buyershow_publish(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 种草发布",
           {"ok": "已发布", "needs_review": "待确认"}.get(state, "失败"),
           error_type=str((result or {}).get("error_type") or ""),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def enqueue_buyershow_space_upload(connection, shop_id, keyword, urls, names):''', "enqueue/finish"),
    ("""    if row["action"] == "buyershow_space_upload":""",
     """    if row["action"] == "buyershow_publish":
        return finish_buyershow_publish(connection, dict(row), result)
    if row["action"] == "buyershow_space_upload":""", "分发"),
])
print("done")
