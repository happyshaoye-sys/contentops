"""补丁：① 开跑前关掉其它素材中心标签页，避免屏幕上有多个「视频选择」弹层（人工会点在旧的上面）；
② 「视频上传」菜单点击加重试（偶发不弹）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# ① 关掉其它素材中心标签页
old = """    await closeStaleEditorTabs().catch(() => {});
    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;"""
new = """    await closeStaleEditorTabs().catch(() => {});
    // 屏幕上多个「视频选择」弹层会让人工点错地方：先关掉旧的素材中心标签页
    const stale = await chrome.tabs.query({}).catch(() => []);
    for (const item of stale || []) {
      if (item.id && /material-management|mine-material/.test(String(item.url || ""))) {
        await chrome.tabs.remove(item.id).catch(() => {});
      }
    }
    const tab = await chrome.tabs.create({url, active: true});
    tabId = tab.id;"""
if old in text:
    text = text.replace(old, new, 1)

# ② 菜单点击重试
old2 = """    const [menu] = await chrome.scripting.executeScript({
      target: {tabId}, args: ["视频上传"],"""
new2 = """    let menu = null;
    for (let tryIndex = 0; tryIndex < 3; tryIndex += 1) {
      if (tryIndex > 0) {
        // 菜单没弹就再点一次「视频」格里的图标
        await chrome.scripting.executeScript({
          target: {tabId}, args: [productId],
          func: (pid) => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const rows = [...document.querySelectorAll(".next-table-row, tr")].filter(visible);
            const head = rows.find((row) => /卖点介绍/.test(textOf(row)) && /视频/.test(textOf(row)));
            if (!head) return false;
            const column = [...head.querySelectorAll(".next-table-cell, td, th")]
              .findIndex((item) => textOf(item).startsWith("视频"));
            const row = rows.find((item) => item !== head && textOf(item).includes(pid));
            if (!row) return false;
            const cell = [...row.querySelectorAll(".next-table-cell, td, th")][column];
            const icon = cell && (cell.querySelector("i, svg, img") || cell);
            if (!icon) return false;
            icon.click();
            return true;
          },
        }).catch(() => {});
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    const [attempt] = await chrome.scripting.executeScript({
      target: {tabId}, args: ["视频上传"],"""
if old2 in text:
    text = text.replace(old2, new2, 1)

text = text.replace("""    }).catch(() => [{result: {clicked: false}}]);
    progress("点开视频上传菜单", Boolean(((menu || {}).result || {}).clicked), "视频上传");""",
"""    }).catch(() => [{result: {clicked: false}}]);
    menu = attempt;
    if (((menu || {}).result || {}).clicked) break;
    await new Promise((resolve) => setTimeout(resolve, 1200));
    }
    progress("点开视频上传菜单", Boolean(((menu || {}).result || {}).clicked), "视频上传");""")

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| retry:", "tryIndex" in text)
