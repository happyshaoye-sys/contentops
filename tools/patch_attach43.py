"""确认上传之后要等「优化页」渲染出来（有时要好几秒），再点「无需优化，直接上传」。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """    await new Promise((resolve) => setTimeout(resolve, 2500));
    let skipOptimize = {clicked: false, why: "没进优化页"};
    let panelAfterConfirm = await readOptimizePanel();
"""
new = """    // 「确认上传(N)」点完，弹层会切到「视频检测 / 视频擦除」优化页；等它真渲染出来（最多 12 秒）
    let panelAfterConfirm = null;
    for (let beat = 0; beat < 8; beat += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      panelAfterConfirm = await readOptimizePanel();
      if (!panelAfterConfirm) break;
      if (panelAfterConfirm.has_optimize || (panelAfterConfirm.skip_text || []).length) break;
    }
    let skipOptimize = {clicked: false, why: "没进优化页"};
"""
assert old in text, "锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
