"""前端放宽：商品行可以只填商品 ID（主图自动从素材库取）。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("web/js/views/buyershow.js")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")


sub("""        const missing = products.filter((row) => !row.image).map((row) => row.product_id);
        if (missing.length) {
          toast(`这些商品没给主图：${missing.join("、")}`, "err");
          return;
        }
""", "", "去掉「必须给主图」的硬拦截")

sub("""            <span>商品 ID（每行一个，可带主图：<code>商品ID 主图地址</code>）</span>""",
    """            <span>商品 ID（每行一个；主图可留空，会自动从已采集的素材库里取）
              格式：<code>商品ID</code> 或 <code>商品ID 主图地址</code></span>""",
    "提示文案")

sub("""        const products = parseProducts(root.querySelector("#bs-products").value);
        if (!products.length) {
          toast("请填商品 ID（可带主图地址）", "err");
          return;
        }""",
    """        const products = parseProducts(root.querySelector("#bs-products").value);
        if (!products.length) {
          toast("请填商品 ID（主图可留空）", "err");
          return;
        }""", "校验文案")

PATH.write_text(text, encoding="utf-8")
print("done")
