import { ws } from "../api.js";
import { esc, fmt, table } from "../ui.js";

const WINDOWS = [1, 7, 30];
const SLOT_COLUMNS = [
  ["总坑位", "total_slots"],
  ["满坑 SPU 数", "full_products"],
  ["坑位总需求", "slot_demand"],
];
const TRAFFIC_COLUMNS = [
  ["猜你喜欢曝光人数", "recommend_exposure"],
  ["搜索曝光人数", "search_exposure"],
  ["搜索商品访客数", "search_visitors"],
  ["推荐商品访客数", "recommend_visitors"],
  ["推荐访问率", "recommend_rate", true],
  ["搜索访问率", "search_rate", true],
];

function formatMetric(value, percent) {
  if (value == null) return "—";
  return percent ? fmt.pct(value, 2) : fmt.n(value);
}

function groupLabel(group) {
  const label = `<span class="strong">${esc(group.label)}</span>`;
  if (group.status === "ok") return label;
  const message = group.message || (group.status === "missing" ? "暂无报表" : "读取失败");
  return `${label}<div class="dim">${esc(message)}</div>`;
}

export function createSoutuiOverview() {
  const section = document.createElement("section");
  section.className = "card soutui-overview";
  section.setAttribute("aria-labelledby", "soutui-overview-title");
  section.innerHTML = `
    <div class="card-head">
      <div><h3 id="soutui-overview-title">搜推数据看板</h3><p data-report-date>集团店</p></div>
      <div class="toolbar">
        <div class="segmented" role="group" aria-label="曝光和访客统计周期">
          ${WINDOWS.map((days) => `<button data-days="${days}" type="button">近 ${days} 天</button>`).join("")}
        </div>
        <select data-date aria-label="报表日期"><option value="">最新报表</option></select>
        <button data-refresh class="btn btn-sm" type="button">刷新报表</button>
      </div>
    </div>
    <div data-results></div>
    <div class="card-foot">
      坑位总需求取 D 列斜杠前的已发布篇数。四类报表独立统计，商品可能重叠。
      点击率按访问率口径展示。推荐访客数除以猜你喜欢曝光人数，搜索访客数除以搜索曝光人数。
    </div>`;

  const dateSelect = section.querySelector("[data-date]");
  const refreshButton = section.querySelector("[data-refresh]");
  const dateLabel = section.querySelector("[data-report-date]");
  const results = section.querySelector("[data-results]");
  const windows = section.querySelectorAll("[data-days]");
  let report = null;
  let days = 1;

  function paintReport() {
    for (const button of windows) {
      const selected = Number(button.dataset.days) === days;
      button.classList.toggle("on", selected);
      button.setAttribute("aria-pressed", String(selected));
    }
    if (!report) return;
    if (!report.date) {
      results.innerHTML = '<div class="empty-row">没有找到搜推报表</div>';
      return;
    }
    results.innerHTML = table([
      { label: "商品分类", render: groupLabel },
      ...SLOT_COLUMNS.map(([label, key]) => ({
        label, align: "right", render: (group) => formatMetric(group[key]),
      })),
      ...TRAFFIC_COLUMNS.map(([label, key, percent]) => ({
        label, align: "right", render: (group) => formatMetric(group.traffic?.[days]?.[key], percent),
      })),
    ], report.groups);
  }

  async function loadReport() {
    const selectedDate = dateSelect.value;
    report = null;
    dateSelect.disabled = true;
    refreshButton.disabled = true;
    section.setAttribute("aria-busy", "true");
    dateLabel.textContent = "集团店";
    results.innerHTML = '<div class="empty-row" role="status">正在读取搜推报表…</div>';
    try {
      report = await ws.soutuiOverview(selectedDate);
      dateSelect.innerHTML = '<option value="">最新报表</option>' + report.dates.map((date) =>
        `<option value="${esc(date)}">${esc(date)}</option>`).join("");
      dateSelect.value = selectedDate;
      dateLabel.textContent = report.date ? `集团店 · 报表日期 ${report.date}` : "集团店";
      paintReport();
    } catch (error) {
      const message = error.status === 405
        ? "当前中台尚未加载搜推报表接口。请重启中台后再刷新报表。"
        : `读取搜推报表失败 · ${error.message}`;
      results.innerHTML = `<div class="empty-row" role="status">${esc(message)}</div>`;
    } finally {
      dateSelect.disabled = false;
      refreshButton.disabled = false;
      section.removeAttribute("aria-busy");
    }
  }

  for (const button of windows) {
    button.addEventListener("click", () => {
      days = Number(button.dataset.days);
      paintReport();
    });
  }
  dateSelect.addEventListener("change", loadReport);
  refreshButton.addEventListener("click", loadReport);
  paintReport();
  loadReport();
  return section;
}
