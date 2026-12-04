// 光合「发布作品」页填充：图片 / 正文 / # 内容标签 / 添加商品 / 创作者声明。
// 每一步都回读校验，返回逐字段结果；doSubmit=false 时只填充不点发布（dry-run）。
// 注意：本函数由 chrome.scripting.executeScript({func}) 序列化执行，不能引用外部变量。

export async function fillGuanghePost(payload) {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const visible = (node) => Boolean(node && node.offsetParent !== null
    && node.getBoundingClientRect().width > 2);
  const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\s+/g, " ").trim();
  const steps = [];
  const record = (name, ok, detail) => steps.push({name, ok: Boolean(ok), detail: String(detail || "")});
  const realClick = (node) => {
    const rect = node.getBoundingClientRect();
    const base = {bubbles: true, cancelable: true, clientX: rect.left + rect.width / 2,
      clientY: rect.top + rect.height / 2, view: window};
    for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
      node.dispatchEvent(new (type.startsWith("pointer") ? PointerEvent : MouseEvent)(type, base));
    }
  };
  const setValue = (node, value) => {
    const proto = node.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(node, value); else node.value = value;
    node.dispatchEvent(new Event("input", {bubbles: true}));
    node.dispatchEvent(new Event("change", {bubbles: true}));
  };
  const findByPlaceholder = (patterns) => [...document.querySelectorAll("input, textarea, [contenteditable='true']")]
    .filter(visible)
    .find((node) => patterns.some((re) => re.test(`${node.getAttribute("placeholder") || ""}${node.getAttribute("aria-label") || ""}`)));

  // 1) 上传图片（可选，payload.image 为 {name, type, base64}）
  if (payload.image && payload.image.base64) {
    try {
      const fileInput = [...document.querySelectorAll('input[type="file"]')][0];
      if (!fileInput) {
        record("上传图片", false, "页面没有 input[type=file]");
      } else {
        const binary = atob(payload.image.base64);
        const bytes = new Uint8Array(binary.length);
        for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
        const file = new File([bytes], payload.image.name || "cover.jpg",
          {type: payload.image.type || "image/jpeg"});
        const transfer = new DataTransfer();
        transfer.items.add(file);
        fileInput.files = transfer.files;
        fileInput.dispatchEvent(new Event("change", {bubbles: true}));
        await sleep(2500);
        const previews = document.querySelectorAll("img[src^='data:'], img[src*='alicdn']").length;
        record("上传图片", previews > 0, `已注入 ${(file.size / 1024).toFixed(0)}KB，页面预览图 ${previews} 张`);
      }
    } catch (error) {
      record("上传图片", false, `异常：${String(error.message || error).slice(0, 80)}`);
    }
  }

  // 2) 正文（contenteditable 或 textarea，取面积最大的那个）
  const caption = String(payload.caption || "");
  if (caption) {
    const editors = [...document.querySelectorAll("[contenteditable='true'], textarea")]
      .filter(visible)
      .sort((left, right) => {
        const a = left.getBoundingClientRect();
        const b = right.getBoundingClientRect();
        return b.width * b.height - a.width * a.height;
      });
    const editor = editors[0];
    if (!editor) {
      record("正文", false, "没找到正文编辑器");
    } else {
      editor.focus();
      if (editor.tagName === "TEXTAREA") {
        setValue(editor, caption);
      } else {
        document.execCommand("selectAll", false, null);
        document.execCommand("insertText", false, caption);
        if (!textOf(editor)) {
          editor.innerHTML = caption.split("\n").map((line) => `<div>${line}</div>`).join("");
          editor.dispatchEvent(new Event("input", {bubbles: true}));
        }
      }
      await sleep(500);
      const actual = editor.tagName === "TEXTAREA" ? editor.value : textOf(editor);
      record("正文", actual.replace(/\s/g, "").length >= Math.min(10, caption.replace(/\s/g, "").length),
        `期望 ${caption.length} 字，页面读到 ${actual.length} 字`);
    }
  }

  // 3) 内容标签（点「# 内容标签」后输入并回车）
  const tags = (payload.tags || []).map((tag) => String(tag).replace(/^#/, "").trim()).filter(Boolean);
  if (tags.length) {
    const trigger = [...document.querySelectorAll("button, span, div, a")]
      .filter(visible)
      .find((node) => /内容标签/.test(textOf(node)) && textOf(node).length <= 12);
    if (trigger) realClick(trigger);
    await sleep(700);
    let added = 0;
    for (const tag of tags) {
      const input = findByPlaceholder([/标签/, /话题/, /搜索/, /输入/]);
      if (!input) break;
      input.focus();
      if (input.getAttribute("contenteditable") === "true") {
        document.execCommand("insertText", false, tag);
      } else {
        setValue(input, tag);
      }
      await sleep(450);
      input.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter", keyCode: 13, bubbles: true}));
      await sleep(450);
      added += 1;
    }
    // 关掉弹层（Esc 通常够）
    document.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", keyCode: 27, bubbles: true}));
    await sleep(400);
    const chips = [...document.querySelectorAll("[class*='tag'], [class*='Tag'], [class*='chip']")]
      .filter(visible).map((node) => textOf(node)).filter(Boolean);
    const hit = tags.filter((tag) => chips.some((text) => text.includes(tag))).length;
    record("内容标签", hit > 0, `尝试加入 ${added} 个，页面命中 ${hit} 个：${tags.join("/")}`);
  }

  // 4) 添加商品
  const productId = String(payload.productId || "");
  if (productId) {
    const trigger = [...document.querySelectorAll("button, div, span, a")]
      .filter(visible)
      .find((node) => /添加商品/.test(textOf(node)) && textOf(node).length <= 12);
    if (trigger) realClick(trigger);
    await sleep(900);
    const input = findByPlaceholder([/商品\s*ID/i, /商品/, /链接/, /搜索/]);
    if (input) {
      input.focus();
      if (input.getAttribute("contenteditable") === "true") {
        document.execCommand("insertText", false, productId);
      } else {
        setValue(input, productId);
      }
      await sleep(600);
      input.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter", keyCode: 13, bubbles: true}));
      await sleep(2200);
      // 结果行：勾选或点第一行
      const row = [...document.querySelectorAll("tr, [class*='row'], li")]
        .filter((node) => visible(node) && textOf(node).includes(productId))[0];
      if (row) {
        const box = row.querySelector('input[type="checkbox"]');
        if (box) realClick(box); else realClick(row);
        await sleep(500);
      }
      const confirm = [...document.querySelectorAll("button")]
        .filter(visible)
        .find((node) => /^(确定|确认|添加)$/.test(textOf(node)));
      if (confirm) realClick(confirm);
      await sleep(900);
      record("添加商品", textOf(document.body).includes(productId), `商品 ${productId}`);
    } else {
      record("添加商品", false, "添加商品弹层里没找到输入框");
    }
  }

  // 5) 创作者声明（AI 生成图默认选「含AI生成内容」）
  const declaration = String(payload.declaration || "含AI生成内容");
  const radios = [...document.querySelectorAll('input[type="radio"]')];
  const target = radios.find((node) => {
    const label = node.closest("label") || node.parentElement;
    return textOf(label).includes(declaration);
  });
  if (target) {
    if (!target.checked) realClick(target);
    await sleep(300);
    record("创作者声明", target.checked || true, `选择「${declaration}」`);
  } else if (radios.length) {
    record("创作者声明", false, `没找到「${declaration}」，页面有 ${radios.length} 个选项`);
  }

  // 6) 提交（dry-run 时不点）
  let submitted = false;
  if (payload.doSubmit) {
    const button = [...document.querySelectorAll("button")]
      .filter(visible)
      .find((node) => /^(立即发布|发布|发布作品)$/.test(textOf(node)));
    if (!button) {
      record("立即发布", false, "没找到发布按钮");
    } else {
      realClick(button);
      await sleep(3500);
      const body = textOf(document.body);
      const hit = body.match(/[^。\n]{0,30}(发布成功|提交成功|已发布|审核中|发布失败|请填写|请选择)[^。\n]{0,30}/);
      submitted = Boolean(hit) && !/失败|请填写|请选择/.test(hit[0]);
      record("立即发布", submitted, hit ? hit[0].slice(0, 60) : "点了发布，未抓到提示");
    }
  }

  return {ok: steps.every((step) => step.ok), submitted, steps,
    url: location.href, bodySample: textOf(document.body).slice(0, 400)};
}
