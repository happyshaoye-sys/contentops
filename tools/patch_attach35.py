"""按「分步试选片」改造：删掉老的 20 轮合成点击循环，改成一次调用 pickCardStaged()。

用法：python tools/patch_attach35.py
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("      const listReady = Boolean(ready && ready.has_target);")
end = text.index("      if (!ready.found && waited > 12) break;")
old = text[start:end]

new = """      // 选片：分步试（input.click → CDP 真鼠标 → label → 合成覆盖层 → React props），
      // 一次运行就能看出哪种点法真的让「确认上传(N)」变成 1。
      const listReady = Boolean(ready && ready.has_target);
      if (listReady && !cardClickedOnce) {
        cardClickedOnce = true;
        const staged = await pickCardStaged();
        cardPick = {...(cardPick || {}), staged};
        progress("分步试选片", staged.ok,
          staged.ok ? `成功：${staged.winner}` : String(staged.why || "") + "｜"
            + (staged.attempts || []).map((row) => `${row.step}=${row.count}`).join(" / "));
      }
"""

PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("replaced chars:", len(old), "->", len(new))
