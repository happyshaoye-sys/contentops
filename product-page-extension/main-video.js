export const MAIN_VIDEO_CAPACITY = 5;

// 这三个探针分别在千牛页面或弹层内执行，不能引用扩展后台的变量。
export function readMainVideoSlot(productId) {
  const text = node => (node?.innerText || "").replace(/\s+/g, " ").trim();
  const rows = [...document.querySelectorAll(".next-table-row, tr")]
    .filter(node => node.getBoundingClientRect().width > 2);
  const header = rows.find(row => /卖点介绍/.test(text(row)) && /视频/.test(text(row)));
  if (!header) return {count: null, why: "没找到素材表表头"};
  const cells = ".next-table-cell, td, th";
  const column = [...header.querySelectorAll(cells)].findIndex(cell => text(cell).startsWith("视频"));
  const row = rows.find(item => item !== header && text(item).includes(productId));
  if (!row) return {count: null, why: "没找到该商品", need_search: true};
  const cell = row.querySelectorAll(cells)[column];
  if (!cell) return {count: null, why: "没找到商品视频格"};
  const cellText = text(cell);
  const media = [...cell.querySelectorAll("img, video, [class*='ImageItem_image__'][style]")]
    .filter(node => {
      const rect = node.getBoundingClientRect();
      return rect.width >= 24 && rect.height >= 24 && !node.closest("[class*='placeholder-src']")
        && (node.tagName === "VIDEO" || node.getAttribute("src") || node.style.backgroundImage);
    });
  // 多条时格子展示角标总数，单条时只有缩略图而没有数字。
  // 注意：素材在审核中时格子文本可能是「审核中 5」或只有「审核中」，
  // 不能只认纯数字，否则明明已经挂上了却被判成"读不到坑位"（2026-12-12 实测踩过）。
  const digits = cellText.match(/\d+/);
  const count = /^\d+$/.test(cellText) ? Number(cellText)
    : digits ? Number(digits[0])
      : media.length ? media.length
        : (cellText ? 0 : 0);
  return {count, cell_text: cellText.slice(0, 60), has_video: count > 0 || media.length > 0};
}

export function finishMainVideoFileUpload() {
  const text = node => (node?.innerText || "").replace(/\s+/g, " ").trim();
  const uploaded = /[1-9]\d*\s*个文件\s*(?:已上传|上传成功)/;
  const buttons = [...document.querySelectorAll("button, [role='button']")]
    .filter(node => text(node) === "完成" && node.getClientRects().length > 0);
  for (const button of buttons) {
    let panel = button.parentElement;
    while (panel && panel !== document.body && !uploaded.test(text(panel))) panel = panel.parentElement;
    if (!panel || !uploaded.test(text(panel))) continue;
    const covers = [...panel.querySelectorAll("img[src]")]
      .map(img => img.getAttribute("src") || "");
    if (button.disabled || button.getAttribute("aria-disabled") === "true") {
      return {uploaded: true, clicked: false, covers};
    }
    button.click();
    return {uploaded: true, clicked: true, covers};
  }
  return {uploaded: false, clicked: false};
}

export function selectUploadedMainVideo(filename, evidence = {}) {
  if (!/video-selector/.test(location.href)) return null;
  const text = node => (node?.innerText || "").replace(/\s+/g, " ").trim();
  const stem = name => String(name || "").normalize("NFC").replace(/\s+/g, " ").trim()
    .replace(/\.[A-Za-z0-9]{2,5}$/, "").toLowerCase();
  const targetName = stem(filename);
  const platformTitle = stem(evidence.uploadTitle);
  const buttons = [...document.querySelectorAll("button, [role='button']")];
  const confirm = buttons.find(node => node.getClientRects().length &&
    /^确认上传\s*[（(]\s*\d+\s*[）)]$/.test(text(node)));
  const count = confirm ? Number(text(confirm).match(/\d+/)[0]) : 0;
  if (confirm) {
    const hideUnavailable = [...document.querySelectorAll("label")].find(node =>
      node.getClientRects().length && text(node) === "隐藏不可用")?.querySelector('input[type="checkbox"]');
    if (hideUnavailable?.checked && !hideUnavailable.disabled) {
      hideUnavailable.click();
      return {found: true, loading: true};
    }
  }
  const coverKey = src => {
    const match = String(src || "").match(/\/([^/?#]+?\.(?:jpg|jpeg|png|webp))(?=$|[_?#])/i);
    return match ? match[1] : "";
  };
  const uploadCovers = (evidence.covers || []).map(coverKey).filter(Boolean);
  const cards = [...document.querySelectorAll("[class*='VideoList--videoItem']")]
    .filter(node => node.getClientRects().length)
    .map(node => {
      const title = node.querySelector("[class*='card-title'], [class*='cardTitle']");
      const names = [title?.getAttribute("title"), node.getAttribute("title"), text(title),
        ...[...node.querySelectorAll("[title]")].map(child => child.getAttribute("title"))].filter(Boolean);
      const labels = names.map(stem);
      const key = coverKey(node.querySelector("img")?.getAttribute("src"));
      return {node, names, labels, key};
    }).filter(({labels, key}) => (key && (key === evidence.cardKey || uploadCovers.includes(key)))
      || labels.some(label => targetName === label || (platformTitle && label === platformTitle)
        || (label.length >= 16 && targetName.startsWith(label.replace(/…$|\.{3}$/, "")))));
  const byCover = cards.filter(({key}) => key && uploadCovers.includes(key));
  const byName = cards.filter(({labels}) => labels.includes(targetName));
  const byUploadTitle = platformTitle ? cards.filter(({labels}) => labels.includes(platformTitle)) : [];
  // 同前缀的旧素材需排除。已经通过选择器核对过封面的，沿用该封面识别审核中的素材。
  const newCards = Array.isArray(evidence.previousCovers)
    ? cards.filter(({key}) => key && !evidence.previousCovers.includes(key)) : [];
  const newByName = newCards.filter(({labels}) => labels.includes(targetName));
  const matches = evidence.cardKey ? cards.filter(({key}) => key === evidence.cardKey)
    : byCover.length ? byCover
    : evidence.freshUpload ? (newByName.length ? newByName : newCards)
    : byName.length ? byName : byUploadTitle.length ? byUploadTitle : newCards;
  const matched = matches.length === 1 ? matches[0] : null;
  const card = matched?.node;
  const checkbox = card?.querySelector('input[type="checkbox"]');
  const cardText = text(card);
  const rejected = /审核(?:未通过|不通过|失败)|审核[:：]\s*(?:未通过|不通过|失败)/.test(cardText);
  const reviewing = /审核中|待审核|审核待定|转码中|处理中/.test(cardText);
  const selectable = Boolean(checkbox && !checkbox.disabled && !reviewing && !rejected
    && checkbox.getAttribute("aria-disabled") !== "true");
  const selected = Boolean(confirm && count === 1 && selectable && checkbox.checked && !confirm.disabled
    && confirm.getAttribute("aria-disabled") !== "true");
  if (evidence.pick && confirm && count === 0 && selectable && !checkbox.checked) {
    checkbox.click();
  }
  const loading = /数据加载中|加载中/.test(text(document.body));
  return {found: Boolean(confirm), has_target: Boolean(card), collisions: matches.length || cards.length,
    ambiguous: matches.length > 1, reviewing, rejected, selectable, count, selected, text: text(confirm), loading,
    key: matched?.key || "", title: matched?.names[0] || "",
    newly_visible_exact: Boolean(matched?.labels.includes(targetName) && newCards.includes(matched)),
    keys: cards.map(({key}) => key).filter(Boolean)};
}
