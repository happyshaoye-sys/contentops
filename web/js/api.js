// 本机中台 API 客户端：所有请求同源，错误统一抛出可读信息。
const JSON_HEADERS = { "Content-Type": "application/json" };
const RETRY_DELAYS = [400, 900];   // 网络层失败（服务重启/瞬时断连）时自动重试

async function handle(response) {
  const text = await response.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = null; }
  }
  if (!response.ok) {
    // 会话过期/未登录：统一跳登录页（登录接口本身除外，否则会把错误提示掩盖掉）
    if (response.status === 401 && (data?.login_required)
        && !String(response.url || "").includes("/api/login")) {
      const next = encodeURIComponent(location.hash || "#overview");
      location.href = `/login?next=${next}`;
    }
    const message = (data && (data.error || data.message)) || `请求失败（HTTP ${response.status}）`;
    const error = new Error(message);
    error.status = response.status;
    error.payload = data;
    throw error;
  }
  return data ?? {};
}

async function request(path, options) {
  let lastError = null;
  for (let attempt = 0; attempt <= RETRY_DELAYS.length; attempt += 1) {
    try {
      return await handle(await fetch(path, options));
    } catch (error) {
      // 只有网络层失败（TypeError/Failed to fetch）才重试；业务错误直接抛出
      if (error.status) throw error;
      lastError = error;
      if (attempt < RETRY_DELAYS.length) {
        await new Promise((resolve) => setTimeout(resolve, RETRY_DELAYS[attempt]));
      }
    }
  }
  const error = new Error("与本机中台断开：服务可能正在重启，请稍后重试（运行窗口是否已关闭？）");
  error.cause = lastError;
  error.offline = true;
  throw error;
}

export const api = {
  get(path) { return request(path, { headers: { Accept: "application/json" } }); },
  post(path, body) {
    return request(path, { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(body || {}) });
  },
  patch(path, body) {
    return request(path, { method: "PATCH", headers: JSON_HEADERS, body: JSON.stringify(body || {}) });
  },
};

// 启动和手动刷新时侧栏与看板共用同一次请求，完成后立即失效。
let overviewPending;
export const ws = {
  overview: () => overviewPending ??= api.get("/api/overview").finally(() => { overviewPending = null; }),
  soutuiOverview: (date = "") => api.get("/api/overview/soutui" +
    (date ? `?date=${encodeURIComponent(date)}` : "")),
  tasks: (query = "") => api.get("/api/tasks" + query),
  task: (id) => api.get(`/api/tasks/${id}`),
  createTasks: (body) => api.post("/api/tasks", body),
  updateTask: (id, body) => api.patch(`/api/tasks/${id}`, body),
  taskCopy: (id, body) => api.post(`/api/tasks/${id}/copy`, body || {}),
  taskContentPublish: (id, body) => api.post(`/api/tasks/${id}/content-publish`, body || {}),
  contentBatch: (body) => api.post("/api/content/batch", body || {}),
  taskCollect: (id) => api.post(`/api/tasks/${id}/collect`, {}),
  reviewTask: (id, body) => api.post(`/api/tasks/${id}/review`, body),
  retryTask: (id) => api.post(`/api/tasks/${id}/retry`, {}),
  cancelTask: (id) => api.post(`/api/tasks/${id}/cancel`, {}),
  publishTask: (id, body) => api.post(`/api/tasks/${id}/publish`, body || {}),
  materials: () => api.get("/api/materials"),
  // 本地文件夹扫描（只读）：返回图片/视频清单，缩略图走 /api/materials/local/thumb
  materialsScan: (body) => api.post("/api/materials/local/scan", body),
  outputs: () => api.get("/api/outputs"),
  publishes: () => api.get("/api/publishes"),
  channels: () => api.get("/api/channels"),
  channelAction: (shop, channel, body) => api.post(`/api/channels/${shop}/${channel}`, body),
  modules: () => api.get("/api/modules"),
  submissions: (module, shop) => api.get(`/api/submissions?module=${module}&shop=${shop}&lite=1`),
  submissionsDiscover: (body) => api.post("/api/submissions/discover", body),
  submissionsApiDiscover: (body) => api.post("/api/submissions/api-discover", body),
  submissionsProbe: (body) => api.post("/api/submissions/probe", body),
  submissionsRecord: (body) => api.post("/api/submissions/record", body),
  submissionsSyncStatus: (body) => api.post("/api/submissions/sync-status", body),
  submissionsAnalyze: (body) => api.post("/api/submissions/analyze", body),
  submissionsSubmit: (body) => api.post("/api/submissions/submit", body),
  submissionsReview: (id, body) => api.post(`/api/submissions/${id}/review`, body),
  submissionsCancel: (id) => api.post(`/api/submissions/${id}/cancel`, {}),
  submissionsRetry: (id) => api.post(`/api/submissions/${id}/retry`, {}),
  submissionsLogs: (module, shop) => api.get(`/api/submissions/logs?module=${module}&shop=${shop}`),
  submissionsSimulate: (body) => api.post("/api/submissions/simulate", body),
  specs: () => api.get("/api/specs"),
  updateSpec: (id, body) => api.patch(`/api/specs/${id}`, body),
  resetSpec: (id) => api.post(`/api/specs/${id}/reset`, {}),
  resetSpecsAll: () => api.post("/api/specs/reset-all", {}),
  readiness: (module, shop) => api.get(`/api/readiness?module=${module}&shop=${shop}`),
  saveReadiness: (body) => api.post("/api/readiness", body),
  readinessProbe: (body) => api.post("/api/readiness/probe", body),
  readinessProbeStatus: (id) => api.get(`/api/readiness/probe/${id}`),
  insights: () => api.get("/api/insights"),
  saveMetrics: (body) => api.post("/api/metrics", body),
  settings: () => api.get("/api/settings"),
  saveSettings: (body) => api.post("/api/settings", body),
  shops: () => api.get("/api/shops"),
  addShop: (body) => api.post("/api/shops", body),
  importMappings: (shop, csv) => api.post(`/api/shops/${shop}/mappings`, { csv }),
  probe: (shop, productId) => api.post("/api/p0/probe", { shop, product_id: productId }),
  jimeng: () => api.get("/api/jimeng"),
  jimengSave: (body) => api.post("/api/jimeng/settings", body),
  jimengVerify: () => api.post("/api/jimeng/verify", {}),
  jimengDiscover: () => api.post("/api/jimeng/discover", {}),
  jimengApprove: (id, body) => api.post(`/api/tasks/${id}/jimeng/approve`, body),
  jimengRecheck: (id) => api.post(`/api/tasks/${id}/jimeng/recheck`, {}),
  seedanceSave: (body) => api.post("/api/seedance/settings", body),
  publisherSave: (body) => api.post("/api/publishers/settings", body),
  alerts: () => api.get("/api/alerts"),
  ackAll: () => api.post("/api/alerts/ack-all", {}),
  buyershowList: () => api.get("/api/buyershow/state"),
  buyershowState: (runId) => api.get(`/api/buyershow/state?run_id=${encodeURIComponent(runId)}`),
  buyershowStart: (body) => api.post("/api/buyershow/start", body),
  buyershowReview: (body) => api.post("/api/buyershow/review", body),
  buyershowGuanghe: (body) => api.post("/api/buyershow/guanghe", body),
  buyershowSoutuiImage: (body) => api.post("/api/buyershow/soutui-image", body),
  buyershowSoutuiDelete: (body) => api.post("/api/buyershow/soutui-delete", body),
  buyershowSoutuiMerge: (body) => api.post("/api/buyershow/soutui-merge", body),
  buyershowRetry: (body) => api.post("/api/buyershow/retry", body),
  buyershowStop: (body) => api.post("/api/buyershow/stop", body),
  buyershowResume: (body) => api.post("/api/buyershow/resume", body),
  buyershowRegenerate: (body) => api.post("/api/buyershow/regenerate", body),
  rpaCancel: (body) => api.post("/api/rpa/cancel", body),
  buyershowVideo: (body) => api.post("/api/buyershow/video", body),
  buyershowVideoPublish: (body) => api.post("/api/buyershow/video-publish", body),
  videos: (batchId = "") => api.get("/api/videos"
    + (batchId ? `?batch_id=${encodeURIComponent(batchId)}` : "")),
  videosPublish: (body) => api.post("/api/videos/publish", body),
  // 按商品标题重写「文案和商品不符」被拦下的视频文案（2026-12-24）
  videosRewriteCopy: (body) => api.post("/api/videos/rewrite-copy", body),
  // 待核对（填充完成但发布未确认）的坑位：运营核实没发出去后，退回可重试
  videosResetTarget: (body) => api.post("/api/videos/targets/reset", body),
  videosSyncGuanghe: (body) => api.post("/api/videos/sync-guanghe", body || {}),
  videosSyncGuangheState: (rpaId, videoIds) => api.get(`/api/videos/sync-guanghe/state?rpa_id=${encodeURIComponent(rpaId)}&video_ids=${encodeURIComponent((videoIds || []).join(","))}`),
  videosDeleteRejected: (body) => api.post("/api/videos/guanghe/delete-rejected", body || {}),
  videosDeleteRejectedState: (rpaId) => api.get(`/api/videos/guanghe/delete-rejected/state?rpa_id=${encodeURIComponent(rpaId)}`),
  // 把本地一批视频登记进视频仓库（product_id 由前端从文件名解析后传入）
  videosImport: (body) => api.post("/api/videos/local/import", body),
  // 按文件名里的款号匹配商品 ID（读 style_mappings；一对多时只给候选，不自动填）
  videosLocalMatch: (body) => api.post("/api/videos/local/match", body),
  buyershowGen: () => api.get("/api/buyershow/gen"),
  buyershowSetGen: (body) => api.post("/api/buyershow/gen", body),
  buyershowMark: (body) => api.post("/api/buyershow/mark", body),
  buyershowRewriteCopy: (body) => api.post("/api/buyershow/rewrite-copy", body),
  buyershowFind: (opts = {}) => api.get(`/api/buyershow/find?${new URLSearchParams({
    kind: opts.kind || "soutui_failed", q: opts.q || "", days: String(opts.days || 0) })}`),
  // 跨批次找篇 →「标记为不再处理（归档）」/「恢复处理」：{rows:[{run_id,product_id,idx}], archive}
  buyershowFindArchive: (body) => api.post("/api/buyershow/find/archive", body),
  buyershowTodo: () => api.get("/api/buyershow/todo"),
  buyershowProvider: () => api.get("/api/buyershow/provider"),
  buyershowSetProvider: (provider) => api.post("/api/buyershow/provider", { provider }),
  buyershowReverify: (body) => api.post("/api/buyershow/reverify", body),
  buyershowToken: () => api.post("/api/buyershow/token", {}),
  // 生图实验台（新「买家秀」模块：只试参考图策略，不碰生图中心的生产链）
  imageLabRefs: (productId, shop = "") =>
    api.get(`/api/image-lab/refs?product_id=${encodeURIComponent(productId)}&shop=${encodeURIComponent(shop)}`),
  imageLabStart: (body) => api.post("/api/image-lab/start", body),
  imageLabRuns: (limit = 20) => api.get(`/api/image-lab/runs?limit=${limit}`),
  imageLabRun: (runId) => api.get(`/api/image-lab/run/${encodeURIComponent(runId)}`),
  imageLabStop: (body) => api.post("/api/image-lab/stop", body),
  // 登录 / 会话
  me: () => api.get("/api/me"),
  login: (body) => api.post("/api/login", body),
  logout: () => api.post("/api/logout", {}),
  changePassword: (body) => api.post("/api/password", body),
  // 光合话题活动（发布时挂的官方话题）
  guangheTopic: () => api.get("/api/guanghe/topic"),
  setGuangheTopic: (body) => api.post("/api/guanghe/topic", body),
};
