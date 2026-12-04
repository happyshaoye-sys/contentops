"""前端：每篇显示 图片空间关键词 + 复制文案 + 标记已发布（review 模式闭环）。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def patch(path, pairs):
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    for old, new, label in pairs:
        assert old in text, f"{path} 锚点没找到：{label}"
        text = text.replace(old, new, 1)
        print(f"  ✓ {path} {label}")
    file.write_text(text, encoding="utf-8")


patch("web/js/api.js", [
    ('  buyershowReview: (body) => api.post("/api/buyershow/review", body),',
     '  buyershowReview: (body) => api.post("/api/buyershow/review", body),\n'
     '  buyershowMark: (body) => api.post("/api/buyershow/mark", body),', "mark 接口"),
])

patch("web/js/views/buyershow.js", [
    # 列表增列：关键词 + 操作
    ('''        { label: "标题", render: (row) => `<span class="dim">${esc(String(row.title || "—").slice(0, 24))}</span>` },
        { label: "发布", render: (row) => `<span class="dim">${esc(row.publish)}</span>` },''',
     '''        { label: "标题", render: (row) => `<span class="dim">${esc(String(row.title || "—").slice(0, 24))}</span>` },
        { label: "关键词", render: (row) => `<span class="mono">${esc(row.space_keyword || "—")}</span>` },
        { label: "发布", render: (row) => `<span class="dim">${esc(row.publish)}</span>` },
        {
          label: "操作",
          render: (row) => (row.status === "generated" ? `<div class="toolbar">
            <button class="btn btn-sm" data-act="bs-copy" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">复制文案</button>
            <button class="btn btn-primary btn-sm" data-act="bs-mark" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">标记已发布</button>
          </div>` : '<span class="dim">—</span>'),
        },''', "列表操作列"),
    # 复制文案 / 标记已发布 处理
    ('''      if (action === "bs-discard") {''',
     '''      if (action === "bs-copy") {
        const detail = await ws.buyershowState(data.id);
        const post = (detail.posts || []).find((row) => String(row.product_id) === data.pid
          && String(row.idx) === String(data.idx));
        if (!post) {
          toast("找不到这一篇", "err");
          return;
        }
        const topics = (post.topics || []).join(" ");
        const text = `${post.title || ""}\\n${post.body || ""}\\n${topics}`.trim();
        try {
          await navigator.clipboard.writeText(text);
          toast("文案已复制（标题+正文+话题）", "ok");
        } catch {
          toast("剪贴板不可用，请手动从下方正文复制", "err");
        }
        return;
      }
      if (action === "bs-mark") {
        const ok = await confirmAction(
          `确认第 ${data.idx} 篇已经在平台发布成功？会记回执并把这篇标成已发布。`, { okText: "已发布" });
        if (!ok) return;
        view.busy = true;
        const result = await ws.buyershowMark({
          run_id: data.id, product_id: data.pid, idx: Number(data.idx), note: "人工确认已发布",
        });
        view.busy = false;
        toast(`已标记（还剩 ${result.remaining ?? 0} 篇未发）`, "ok");
        await ctx.reload();
        return;
      }
      if (action === "bs-discard") {''', "动作处理"),
])
print("done")
