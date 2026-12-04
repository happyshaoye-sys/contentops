"""修买家秀图片空间回查判据：数「不同文件名」而不是「卡片个数」；并支持 verify_only 只读回查。

实测：4 张都传上去了（页面报「4 个文件上传成功」），但列表一个卡片文本里含多个文件名，
按卡片数只数到 2，被误判失败。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")


# ① 只读回查模式：跳过上传，直接按关键词搜并数文件名
sub("""    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开图片空间", true, url);""",
    """    const verifyOnly = Boolean(payload.verify_only);
    const tab = await ensureTab(url);
    tabId = tab.id;
    await waitForTab(tabId, 40000).catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 3500));
    record("打开图片空间", true, url);
    if (verifyOnly) {
      steps.push({name: "只读回查", ok: true, detail: "跳过上传，仅按关键词回查"});
    } else {""",
    "verify_only 开头")

sub("""    const ok = (found.count || 0) >= urls.length;
    progress("按关键词回查", ok, `搜「${keyword}」命中 ${found.count || 0} 张`);""",
    """    const ok = (found.names || []).length >= urls.length;
    progress("按关键词回查", ok,
      `搜「${keyword}」命中 ${(found.names || []).length} 个文件名：`
      + `${(found.names || []).join(", ")}`);""",
    "判据改用文件名")

# ② 回查实现：收集不同文件名
sub("""      func: (word) => {
        const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
        const cards = [...document.querySelectorAll(
          "[class*='ImageItem'], [class*='imageItem'], [class*='card'], [class*='item']")]
          .filter(visible)
          .filter((node) => (node.innerText || "").includes(word))
          .map((node) => (node.innerText || "").replace(/\\s+/g, " ").trim().slice(0, 40));
        return {count: cards.length, texts: [...new Set(cards)].slice(0, 8)};
      },
    }).then((rows5) => (rows5 || []).map((row) => row.result || {})
      .sort((left, right) => (right.count || 0) - (left.count || 0))[0] || {count: 0})
      .catch(() => ({count: 0}));""",
    """      func: (word) => {
        // 数「不同文件名」：列表卡片会把多个文件渲染在一块，按卡片数会少算
        const body = (document.body.innerText || "").replace(/\\s+/g, " ");
        const pattern = new RegExp(word.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&")
          + "-\\\\d+(?:\\\\.(?:jpg|jpeg|png|webp))?", "gi");
        const names = [...new Set((body.match(pattern) || []).map((hit) => hit.toLowerCase()))];
        return {names, count: names.length, sample: body.slice(0, 100)};
      },
    }).then((rows5) => (rows5 || []).map((row) => row.result || {})
      .sort((left, right) => (right.count || 0) - (left.count || 0))[0] || {count: 0, names: []})
      .catch(() => ({count: 0, names: []}));""",
    "回查实现")

# ③ verify_only 收尾：跳过上传步骤后直接回查
sub("""    // 等上传完成：页面出现「N 个文件上传成功」或列表里出现关键词
    let state2 = {};
    for (let tick = 0; tick < 20; tick += 1) {""",
    """    // 等上传完成：页面出现「N 个文件上传成功」或列表里出现关键词
    let state2 = {};
    for (let tick = 0; tick < (verifyOnly ? 0 : 20); tick += 1) {""",
    "verify_only 跳过等待")

PATH.write_text(text, encoding="utf-8")
print("done")
