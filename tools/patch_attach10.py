"""补丁：选片结果聚合修正——优先取 iframe 里的结果（主帧永远报「没有卡片」，会盖掉真结果）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """        cardPick = (picked || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
          .find((row) => row.clicked)
          || (picked || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}))
            .find((row) => row.why)
          || {clicked: false, frames: (picked || []).length};"""
new = """        const pickRows = (picked || []).map((row) => ({frameId: row.frameId, ...(row.result || {})}));
        const best = pickRows.find((row) => row.clicked)
          || pickRows.filter((row) => typeof row.cards === "number")
            .sort((left, right) => (right.cards || 0) - (left.cards || 0))[0]
          || pickRows[0] || {clicked: false};
        cardPick = {...best, picks: pickRows};"""
if old in text:
    text = text.replace(old, new, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| picks:", "picks: pickRows" in text)
