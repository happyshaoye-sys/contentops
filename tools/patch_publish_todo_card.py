"""发布中心加「买家秀待办」卡片：直接在发布流里处理（复制文案 / 重新核对 / 标记已发布）。"""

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
    ('  buyershowMark: (body) => api.post("/api/buyershow/mark", body),',
     '  buyershowMark: (body) => api.post("/api/buyershow/mark", body),\n'
     '  buyershowTodo: () => api.get("/api/buyershow/todo"),\n'
     '  buyershowReverify: (body) => api.post("/api/buyershow/reverify", body),', "todo/reverify 接口"),
])

patch("web/js/views/publish.js", [
    ('''  const payload = await ws.publishes();''',
     '''  const payload = await ws.publishes();
  const todo = await ws.buyershowTodo().catch(() => ({posts: []}));
  const buyershowTodo = Array.isArray(todo.posts) ? todo.posts : [];''', "拉取待办"),
    ('''    <div class="card">
      <div class="card-head">
        <div><h3>发布记录</h3>''',
     '''    <div class="card">
      <div class="card-head">
        <div><h3>买家秀待办</h3>
          <p>图已在图片空间、等人工到平台发布；发完点「标记已发布」回写</p></div>
        <span class="chip plain">${fmt.n(buyershowTodo.length)} 篇</span>
      </div>
      ${table([
        {
          label: "商品 / 篇",
          render: (row) => `<span class="strong mono">${esc(row.product_id)}</span>
            <div class="hint">第 ${fmt.n(row.idx)} 篇 · ${esc(row.publish === "space_ready" ? "图已就绪" : "上传待核对")}</div>`,
        },
        {
          label: "图片空间关键词",
          render: (row) => `<span class="mono">${esc(row.space_keyword || "—")}</span>
            <div class="hint">4 张，搜这个关键词就能选到</div>`,
        },
        {
          label: "标题",
          render: (row) => `<span class="dim" title="${esc(row.text || "")}">${esc(String(row.title || "—").slice(0, 26))}</span>`,
        },
        {
          label: "操作",
          render: (row) => `<div class="toolbar">
            <button class="btn btn-sm" data-act="bs-todo-copy" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">复制文案</button>
            ${row.publish === "space_ready" ? "" : `<button class="btn btn-sm" data-act="bs-todo-verify"
              data-kw="${esc(row.space_keyword || "")}">重新核对</button>`}
            <button class="btn btn-primary btn-sm" data-act="bs-todo-mark" data-id="${esc(row.run_id)}"
              data-pid="${esc(row.product_id)}" data-idx="${fmt.n(row.idx)}">标记已发布</button>
          </div>`,
        },
      ], buyershowTodo, { onEmpty: "没有待发布的买家秀：在「买家秀」页开跑并提交审核后，图会自动传到图片空间并出现在这里。" })}
    </div>

    <div class="card">
      <div class="card-head">
        <div><h3>发布记录</h3>''', "待办卡片"),
    ('''      } else if (action === "refresh-queue") {''',
     '''      } else if (action === "bs-todo-copy") {
        const row = buyershowTodo.find((item) => String(item.run_id) === data.id
          && String(item.product_id) === data.pid && String(item.idx) === String(data.idx));
        if (!row) return;
        try {
          await navigator.clipboard.writeText(row.text || "");
          toast("文案已复制", "ok");
        } catch {
          toast("剪贴板不可用，请到「买家秀」页查看文案", "err");
        }
      } else if (action === "bs-todo-verify") {
        await ws.buyershowReverify({ keyword: data.kw, expect: 4 });
        toast("已排队重新核对（只读，不扣点），约 1 分钟后刷新", "ok");
      } else if (action === "bs-todo-mark") {
        const ok = await confirmAction(`确认第 ${data.idx} 篇已在平台发布成功？`, { okText: "标记已发布" });
        if (!ok) return;
        await ws.buyershowMark({ run_id: data.id, product_id: data.pid, idx: Number(data.idx),
          note: "发布中心确认已发布" });
        toast("已标记已发布", "ok");
        await ctx.reload();
      } else if (action === "refresh-queue") {''', "待办动作"),
])
print("done")
