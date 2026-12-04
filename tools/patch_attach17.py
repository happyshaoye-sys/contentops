"""补丁：弹层有两个同名 iframe（一大一小），取「最大的那个」当可见弹层，避免坐标算到隐藏帧上。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """        const frame = [...document.querySelectorAll("iframe")]
          .find((node) => /video-selector/.test(node.src || ""));
        if (!frame) return null;
        const rect = frame.getBoundingClientRect();"""
new = """        const frames = [...document.querySelectorAll("iframe")]
          .filter((node) => /video-selector/.test(node.src || ""));
        if (!frames.length) return null;
        // 取面积最大的那个：弹层只有一个可见，另一个是隐藏副本，坐标算错就会点到空处
        frames.sort((left, right) => {
          const a = left.getBoundingClientRect();
          const b = right.getBoundingClientRect();
          return b.width * b.height - a.width * a.height;
        });
        const frame = frames[0];
        const rect = frame.getBoundingClientRect();"""
if old in text:
    text = text.replace(old, new, 1)

# 诊断：把 iframe 个数与尺寸带出去
old2 = """          return {x: Math.round(rect.left), y: Math.round(rect.top),
            scale: Number((rect.width / innerWidth).toFixed(3)) || 1};"""
new2 = """          return {x: Math.round(rect.left), y: Math.round(rect.top),
            scale: Number((rect.width / innerWidth).toFixed(3)) || 1,
            w: Math.round(rect.width), h: Math.round(rect.height), count: frames.length};"""
if old2 in text:
    text = text.replace(old2, new2, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| frames sort:", "面积最大的那个" in text)
