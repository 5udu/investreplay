// 仅使用本地图标和静态模板，所有研究材料先作为文本转义。
const paths = {
  plus: "M12 5v14M5 12h14",
  work: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  plans: "M6 4h12a2 2 0 0 1 2 2v15H6a2 2 0 0 1 0-4h14M4 19V6a2 2 0 0 1 2-2M9 9h6",
  clock: "M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l3 2",
  search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5",
  panel: "M3 5h18v14H3zM9 5v14",
  arrow: "M9 6l6 6-6 6",
  down: "M6 9l6 6 6-6",
  download: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  layers: "M12 3 2 8l10 5 10-5-10-5zM2 12l10 5 10-5M2 16l10 5 10-5",
  file: "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h5",
  db: "M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
  trend: "M3 17l6-6 4 4 8-9M15 6h6v6",
  bars: "M4 20V10m5 10信号m6 16v-7m5 7V7",
  chart: "M3 4v16h18M7 15l4-5 4 3 6-8",
  calendar: "M4 6h16v15H4zM8 3v5m8-5v5M4 11h16",
  shield: "M12 3 4 6v6q0 6 8 10 8-4 8-10V6zM12 8v5m0 3v.3",
  spark: "M10 3q0 9 9 9-9 0-9 9 0-9-9-9 9 0 9-9ZM19 2v6m-3-3h6M19 16v5m-2.5-2.5h5",
  check: "M4 12l5 5L20 6",
  close: "M6 6l12 12M6 18 18 6",
  send: "M5 12h14m-6-6 6 6-6 6",
  info: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5m0-9v.2",
  settings:
    "M3 7h4m4 0h10M3 17h10m4 0h4M7 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  edit: "M4 16 16 4l4 4L8 20H4ZM13 7l4 4",
  act: "M12 2signalm0 12signalM2 12h4m12 0h4M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0ZM14 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z",
  filter: "M3 5h18l-7 8v6l-4 2v-8Z",
  stack: "M3 6h18v14H3zM6 3h12M8 11h8",
};
export const $ = (s) => document.querySelector(s);
export const icon = (name, size = 17) =>
  `<svg class="ico" width="${size}" height="${size}" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
export const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
export const stamp = (x) =>
  x ? new Date(Date.parse(x) + 28800000).toISOString().slice(0, 16).replace("T", " ") : "—";
export const pct = (x) =>
  x == null ? "—" : (Number(x) > 0 ? "+" : "") + Number(x).toFixed(2) + "%";
export const color = (x) => (Number(x) > 0 ? "red" : Number(x) < 0 ? "green" : "");
export const showPct = (x) => `<span class="${color(x)} num">${pct(x)}</span>`;
export const label = {
  ADOPTED: "已采纳",
  DRAFT: "草稿",
  RECONSTRUCTION: "历史重建",
  DISCARDED: "已放弃",
  SUPERSEDED: "已修订",
  REPLACED: "已替换",
  WAITING: "待补充",
  COMPLETED: "已完成",
  PARTIAL: "部分完成",
  FAILED: "失败",
  CANCELLED: "已取消",
  QUEUED: "排队中",
  RUNNING: "核对中",
  CHECKING: "校验中",
  PLANNING: "准备中",
  CONFIRMED: "成立",
  INVALIDATED: "触发后失效",
  PENDING: "尚待观察",
  NOT_TRIGGERED: "未触发",
  INSUFFICIENT: "证据不足",
  MIXED: "部分成立",
};
export const badge = (k) => `<span class="badge ${esc(k)}">${esc(label[k] || k)}</span>`;
export const button = (action, text, symbol, cls = "", id = "") =>
  `<button type="button" class="${cls}" data-do="${action}" data-id="${esc(id)}">${symbol ? icon(symbol) : ""}${esc(text)}</button>`;
export const panel = $("#panel");
export function openPanel(title, body, drawer = false) {
  panel.className = drawer ? "drawer" : "";
  panel.innerHTML = `<div class="dialogHead"><h2>${esc(title)}</h2><button type="button" data-do="close" class="plain" aria-label="关闭">${icon("close", 19)}</button></div><div class="dialogBody">${body}</div>`;
  if (!panel.open) panel.showModal();
  panel.scrollTop = 0;
}
let dismiss;
export function notify(text) {
  const box = $("#notice");
  box.textContent = text;
  box.classList.add("visible");
  clearTimeout(dismiss);
  dismiss = setTimeout(() => box.classList.remove("visible"), 4500);
}
const errors = {
  RESEARCH_SESSION_BUSY: "此会话仍有研究任务正在运行",
  HISTORICAL_SCOPE_UNAVAILABLE: "当前报告缺少该时点可核查的原始证据",
  INDICATOR_FORMULA_UNSUPPORTED: "请使用支持的指标名称和比较条件",
  INDICATOR_TIME_REQUIRED: "请明确 STEI-0945、STEI-1000 或收盘 STEI",
  INDICATOR_EVIDENCE_INSUFFICIENT: "没有可用于对照的时点可见指标",
  FOLLOWUP_REQUIRES_CALENDAR: "请先配置交易日历，并选择有上一交易日的日期",
  INVALID_INPUT: "请检查必填项、代码格式、条件与时间",
  VERSION_CONFLICT: "版本已变化，请刷新后重新操作",
  WAIT_CONFLICT: "等待项已变化，请重新打开任务",
  IDEMPOTENCY_CONFLICT: "请求编号已使用，请刷新确认上次结果",
  BUDGET_EXCEEDED: "预算超过本机配置",
  UNKNOWN_AVAILABILITY: "此来源只能用于历史重建",
  NO_VERIFIABLE_RESULT: "缺少可核验的数据，请检查名单、时点与行情覆盖",
  SOURCE_UNAVAILABLE: "数据源不可用，请检查本机配置",
  UNKNOWN_ORIGINAL_GROUP: "原组名称与预案不匹配",
  UNKNOWN_COMPARISON_GROUP: "未找到对照组",
  INVALID_DECISION_TIME: "请核实原决策时间",
  RETROSPECTIVE_ONLY: "历史材料仅供重建",
  TASK_NOT_FOUND: "未找到该研究",
  PLAN_NOT_FOUND: "未找到该预案",
  BUDGET_EXHAUSTED: "执行预算已用完",
  NON_TRADING_DAY: "当日不在已登记的交易日历中",
};
const fields = {
  evaluation_at: "评价时间",
  decision_at: "原决策截止时间",
  plan_review: "预案核对问题",
  topic: "题材或预案版本",
  dataset: "行情源",
  mode: "研究模式",
  symbol: "含交易所前缀的单个代码",
  original_ref: "原组名称",
  comparison_ref: "对照组名称",
  previous_session: "上一交易日的日历记录",
  evaluation_only: "仅包含新评价时间的追问",
  version_or_filters: "版本或题材请只选一种",
  plan_date: "明确的原计划日期",
};
export const explain = (k) => errors[k] || k || "请求失败";
export async function api(path, body, key) {
  const options = body
    ? {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": key || crypto.randomUUID(),
        },
        body: JSON.stringify(body),
      }
    : {};
  const res = await fetch("/v1/" + path, options);
  const data = await res.json();
  if (!res.ok)
    throw Error(
      data.required
        ? "请补充或确认" + data.required.map((k) => fields[k] || k).join("、")
        : explain(data.code),
    );
  return data;
}
export const input = (name, title, value = "", type = "text", attrs = "") =>
  `<label>${title}<input name="${name}" type="${type}" value="${esc(value)}" ${attrs}></label>`;
export const options = (items, selected) =>
  items
    .map(
      ([k, v]) =>
        `<option value="${esc(k)}" ${k === selected ? "selected" : ""}>${esc(v)}</option>`,
    )
    .join("");
export const foot = (title) =>
  `<footer>${button("close", "取消")}<button class="primary" type="submit">${title}${icon("send")}</button></footer>`;
