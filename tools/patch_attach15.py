"""补丁：点卡片时对「该坐标上最深的那个元素」派发完整指针事件（React 是事件委托，需要冒泡到根）。

用户实测：勾选框是「选中之后才出现」的，所以点卡片本体（缩略图）才是选中动作。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """            const box = node.getBoundingClientRect();
            const fire = (target, x, y) => {"""
new = """            const box = node.getBoundingClientRect();
            // 点缩略图中心偏上（避开底部分辨率文字），并对该点最深的元素派发事件
            const px = box.left + box.width / 2;
            const py = box.top + Math.min(box.height * 0.4, box.height - 10);
            const atPoint = document.elementFromPoint(px, py) || node;
            const fire = (target, x, y) => {"""
if old in text:
    text = text.replace(old, new, 1)

# 用 atPoint 作为点击目标（原来点的是爬到的那层容器）
old2 = """            const input = node.querySelector('input[type="checkbox"]');
            const labelNode = node.querySelector('label[class*="checkbox"]');
            const target = input || labelNode;
            const before = input ? input.checked : null;
            if (target) {
              const targetRect = target.getBoundingClientRect();
              fire(target, targetRect.left + targetRect.width / 2, targetRect.top + targetRect.height / 2);
              if (typeof target.click === "function") target.click();
              if (input && !input.checked && labelNode) labelNode.click();
            } else {
              fire(node, box.left + box.width / 2, box.top + box.height / 2);
              if (typeof node.click === "function") node.click();
            }
            const after = input ? input.checked : null;
            return {clicked: true, text: textOf(node).slice(0, 40), before, after,
              has_checkbox: Boolean(target), at: location.href.slice(0, 50)};"""
new2 = """            fire(atPoint, px, py);
            if (typeof atPoint.click === "function") atPoint.click();
            // 有些实现是把点击挂在卡片容器上，再补一次容器上的点击
            if (atPoint !== node) {
              fire(node, px, py);
              if (typeof node.click === "function") node.click();
            }
            return {clicked: true, text: textOf(node).slice(0, 40),
              at_point: String(atPoint.className || atPoint.tagName || "").slice(0, 50),
              point: {x: Math.round(px), y: Math.round(py)},
              at: location.href.slice(0, 50)};"""
if old2 in text:
    text = text.replace(old2, new2, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| atPoint:", "atPoint" in text)
