import {
  $,
  icon,
  esc,
  stamp,
  pct,
  showPct,
  color,
  label,
  badge,
  button,
  api,
  openPanel,
} from "./ui.js";
let data, names, example, rows, tab, metric, subset, sort, asc;
const metrics = { close_pct: "收盘涨幅", open_pct: "开盘溢价", from_open_pct: "开盘至收盘" };
const titles = {
  original: "原始预案",
  compare: "分组计算",
  snapshot: "行情快照",
  review: "条件轨迹",
  decision: "决策快照",
};
const groups = [
  ["n_total", "样本数量"],
  ["n_valid", "收盘有效"],
  ["n_up", "上涨家数"],
  ["mean_close_pct", "平均收盘涨幅"],
  ["median_close_pct", "收盘中位数"],
  ["mean_open_pct", "平均开盘溢价"],
  ["mean_from_open_pct", "开盘至收盘"],
  ["n_loss_ge_5pct", "跌幅 ≥ 5%"],
];
const stock = (s) => esc((data.dataset === "a01" && names[s]) || s);
const ref = (key, text) => button("evidence", text, null, "cite", key);
function cards(a, b) {
  const blocks = [
    ["layers", "样本数量", "n_total", " 只"],
    ["trend", "平均收盘涨幅", "mean_close_pct", ""],
    ["bars", "上涨家数", "n_up", " 只"],
    ["shield", "跌幅 ≥ 5%", "n_loss_ge_5pct", " 只"],
  ];
  return `<section class="metrics">${blocks.map(([ic, title, k, unit], i) => `<article class="card stat s${i}"><div class="statLabel">${title}<i>${icon(ic, 18)}</i></div><strong class="num ${unit ? "" : color(a[k])}">${unit ? (a[k] ?? "—") : pct(a[k])}<small>${unit}</small></strong><div class="muted">${b ? "对照组　" + (unit ? (b[k] ?? "—") + unit : pct(b[k])) : "原组 · 有效 " + a.n_valid + " / " + a.n_total + " 只"}</div></article>`).join("")}</section>`;
}
function chart() {
  const el = $("#graph");
  if (!el) return;
  const list = (data.details[subset] || [])
    .filter((r) => r[metric] != null)
    .sort((a, b) => b[metric] - a[metric]);
  if (!list.length) {
    el.innerHTML = '<div class="empty">当前指标暂无有效数据</div>';
    return;
  }
  const width = Math.max(440, el.clientWidth),
    height = 221,
    left = 49,
    right = 9,
    top = 20,
    h = 163;
  const values = list.map((x) => Number(x[metric])),
    mx = Math.max(...values, 0),
    mn = Math.min(...values, 0);
  const step =
    [0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 50, 100].find((x) => (mx - mn) / x <= 5) ||
    Math.ceil((mx - mn) / 5);
  const hi = Math.max(step, Math.ceil(mx / step) * step),
    lo = Math.floor(mn / step) * step;
  const y = (v) => top + ((hi - v) * h) / (hi - lo),
    zero = y(0),
    gap = (width - left - right) / list.length,
    bw = Math.min(36, gap * 0.62);
  let svg = "";
  for (let t = lo; t <= hi; t += step)
    svg += `<path d="M${left} ${y(t)}H${width - right}" stroke="${t ? "#e8ebf2" : "#bfc5d2"}" stroke-dasharray="${t ? "3 4" : "0"}"/><text x="${left - 8}" y="${y(t) + 4}" text-anchor="end">${t}%</text>`;
  const every = Math.ceil(54 / gap);
  list.forEach((r, i) => {
    const v = values[i],
      x = left + gap * (i + 0.5),
      yp = y(v),
      bottom = y(lo);
    svg += `<g class="bar" data-index="${i}" tabindex="0" aria-label="${stock(r.symbol)} ${pct(v)}"><rect x="${x - gap / 2}" y="0" width="${gap}" height="${height}" fill="transparent"/><rect x="${x - bw / 2}" y="${Math.min(yp, zero)}" width="${bw}" height="${Math.max(1, Math.abs(zero - yp))}" rx="${Math.min(3, bw / 4)}" fill="${v > 0 ? "#ed6263" : v < 0 ? "#21af90" : "#a8afc0"}"/>${i % every === 0 ? `<text x="${x}" y="${bottom + 22}" text-anchor="middle">${stock(r.symbol).slice(0, 6)}</text>` : ""}</g>`;
  });
  el.innerHTML = `<svg role="img" aria-label="按涨幅降序排列的逐股数据" viewBox="0 0 ${width} ${height}">${svg}</svg><div class="tip" hidden></div>`;
  const tip = el.querySelector(".tip");
  for (const g of el.querySelectorAll(".bar")) {
    g.onfocus = g.onmouseenter = () => {
      const r = list[g.dataset.index];
      tip.hidden = false;
      tip.textContent = `${names[r.symbol] && data.dataset === "a01" ? names[r.symbol] + " " : ""}${r.symbol}　${pct(r[metric])}`;
    };
    g.onblur = g.onmouseleave = () => (tip.hidden = true);
  }
}
const observer = new ResizeObserver(chart);
function insight(a, b, v) {
  const agent = data.agent,
    delta = data.facts.difference;
  let items = [];
  if (agent?.items)
    items = agent.items.map((i) => [
      i.text,
      i.metric_ref.startsWith("verdict") ? "review" : "compare",
    ]);
  else {
    if (v && data.mode !== "RECONSTRUCTION")
      items.push([
        "预案核对结果为「" + label[v.verdict] + "」，以原预案登记的观察时点为准。",
        "review",
      ]);
    if (a?.n_valid)
      items.push([
        `原组 ${a.n_valid} 只有效样本中，${a.n_up} 只收涨，平均收盘涨幅 ${pct(a.mean_close_pct)}。`,
        "compare",
      ]);
    if (delta)
      items.push([
        `原组独有 ${delta.original_only.length} 只，对照组独有 ${delta.comparison_only.length} 只。两组名单不同，均值不可直接替代。`,
        "compare",
      ]);
  }
  if (data.mode === "RECONSTRUCTION")
    items.push(["仅有事后材料，无法确认原预案是否命中。", "original"]);
  if (!items.length) items.push(["当前证据不足，暂无法给出确定结论。", "snapshot"]);
  return `<article class="card insights"><h3>${icon("spark", 19)}研究摘要</h3>${items.map(([s, k], i) => `<p><b>${i === 0 ? "核心观察" : i === 1 && delta && !agent?.items ? "分组差异" : "核对限制"}</b>${esc(s)} ${ref(k, String(i + 1))}</p>`).join("")}<div class="small muted">${agent?.status === "ACCEPTED" ? esc(agent.model) + " · 引用已校验" : "依据程序核验结果整理"}</div></article>`;
}
export function renderReport(result, workspace, preview = false, state = null) {
  data = result;
  names = workspace.names;
  example = preview;
  tab = "detail";
  metric = "close_pct";
  subset = "original";
  sort = metric;
  asc = false;
  const { original: a, comparison: b, verdict: v } = data.facts,
    original = data.details.original || [],
    other = data.details.comparison || [];
  const inA = new Set(original.map((r) => r.symbol)),
    inB = new Set(other.map((r) => r.symbol));
  rows = [...original, ...other.filter((r) => !inA.has(r.symbol))].map((r) => ({
    ...r,
    member: !b
      ? "原组"
      : !inA.has(r.symbol)
        ? "仅对照组"
        : inB.has(r.symbol)
          ? "两组共有"
          : "仅原组",
  }));
  observer.disconnect();
  $("#content").innerHTML =
    `<div class="titleRow"><div><div class="titleLine"><h1>${example ? "合成示例 · 机器人板块次日表现核对" : esc(data.topic) + " · 预案核对"}</h1>${badge(data.mode === "RECONSTRUCTION" ? data.mode : state.status)}</div><div class="meta">${icon("calendar", 15)} 原计划 ${esc(data.trade_date)} <span>→</span> 评价 ${stamp(data.evaluation_at)}<em></em>${example ? "A01 示例研究" : "版本 v" + data.version}</div></div><div class="actions">${button("evidence", "查看证据", "layers")}<a class="btn primary" href="${esc(data.download)}" download>${icon("download")}导出报告</a></div></div>
 ${state ? `<div class="question">${esc(state.question)} <span>${state.usage.steps} 步 · ${state.usage.model_calls} 次模型调用 · ${state.usage.tokens} Token · 估算 ${state.usage.cost_fen} 分 ${state.usage.unknown_calls ? " · 待结算 " + state.usage.reserved_fen + " 分" : ""}</span>${button("follow", "追问", "send", "link")}</div>` : ""}
 ${a ? cards(a, b) : ""}
 <div class="analysis"> <article class="card figure"><div class="between"><h3>个股涨跌分布</h3><div class="seg">${button("metric", "收盘涨幅", null, "selected", "close_pct")}${button("metric", "开盘溢价", null, "", "open_pct")}</div></div>
 <div class="legend"><i class="dot up"></i>上涨<i class="dot dn"></i>下跌${b ? '<select id="subset" aria-label="选择图表分组"><option value="original">原组</option><option value="comparison">对照组</option></select>' : ""}</div><div id="graph"></div></article>${insight(a, b, v)}</div>
 <section class="card tableBox"><div class="tableHeader"><div class="tabs">${[
   ["detail", "逐股明细"],
   ["groups", "分组对照"],
   ["checks", "条件核对"],
 ]
   .map(([k, s]) => button("tab", s, null, k === "detail" ? "selected" : "", k))
   .join(
     "",
   )}</div><div id="tools"><label class="search">${icon("search", 15)}<input placeholder="搜索名称或代码" id="filter"></label>${b ? button("diff", "只看差异", "filter", "compact") : ""}</div></div><div id="table"></div></section>
 <div class="end">${icon("info", 15)} 等权统计，未扣除交易费用。${data.dataset === "a01" ? "该样例仅覆盖原组，不代表全市场。" : ""}${button("fromReport", "建立观察卡", "plus", "link")}${example ? button("import", "导入示例预案", "download", "link") : button("plan", "查看预案版本", "plans", "link", data.plan_id)}</div>`;
  observer.observe($("#graph"));
  chart();
  table();
  $("#filter").oninput = table;
  if ($("#subset"))
    $("#subset").onchange = (e) => {
      subset = e.target.value;
      chart();
    };
}
function table() {
  const facts = data.facts;
  $("#tools").hidden = tab !== "detail";
  if (tab === "groups") {
    $("#table").innerHTML =
      `<table><thead><tr><th>核对指标</th><th>原组</th><th>对照组</th></tr></thead><tbody>${groups.map(([k, n]) => `<tr><td>${n}</td>${["original", "comparison"].map((g) => `<td>${k.endsWith("pct") && k.startsWith("m") ? showPct(facts[g]?.[k]) : (facts[g]?.[k] ?? "—")}${facts[g]?.denominators?.[k] != null ? ` <small>有效 ${facts[g].denominators[k]}</small>` : ""}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
    return;
  }
  if (tab === "checks") {
    $("#table").innerHTML =
      `<div class="padded"><h3>${label[facts.verdict?.verdict] || "未核验"}</h3><pre>${esc(data.report.split("## 条件核对")[1]?.split("## ")[0].trim())}</pre><h4>限制与缺口</h4><pre>${esc(data.report.split("## 限制与证据")[1]?.split("T05")[0].trim())}</pre></div>`;
    return;
  }
  const query = $("#filter").value.trim().toUpperCase();
  const list = rows
    .filter(
      (r) =>
        (!$("[data-do=diff]")?.classList.contains("selected") || r.member !== "两组共有") &&
        (r.symbol + " " + (data.dataset === "a01" ? names[r.symbol] : ""))
          .toUpperCase()
          .includes(query),
    )
    .sort((a, b) =>
      a[sort] == null ? 1 : b[sort] == null ? -1 : (a[sort] - b[sort]) * (asc ? 1 : -1),
    );
  $("#table").innerHTML =
    `<table><thead><tr><th>证券名称 / 代码</th><th>分组归属</th>${Object.entries(metrics)
      .map(
        ([k, n]) =>
          `<th>${button("sort", n + (k === sort ? (asc ? " ↑" : " ↓") : " ↕"), null, "plain", k)}</th>`,
      )
      .join("")}<th>证据</th></tr></thead><tbody>${list
      .map(
        (r) =>
          `<tr><td><b>${stock(r.symbol)}</b> ${data.dataset === "a01" ? `<small>${r.symbol}</small>` : ""}</td><td><span class="tag ${r.member.startsWith("仅") ? "special" : ""}">${r.member}</span></td>${Object.keys(
            metrics,
          )
            .map((k) => `<td>${showPct(r[k])}</td>`)
            .join("")}<td>${button("stock", "明细", null, "link", r.symbol)}</td></tr>`,
      )
      .join(
        "",
      )}</tbody></table>${list.length ? "" : '<div class="empty">没有符合条件的证券</div>'}`;
}
export function reportAction(action, id, el) {
  if (action === "sort") {
    asc = sort === id ? !asc : false;
    sort = id;
    table();
  }
  if (action === "diff") {
    el.classList.toggle("selected");
    table();
  }
  if (action === "metric" || action === "tab") {
    el.parentElement.querySelector(".selected")?.classList.remove("selected");
    el.classList.add("selected");
    if (action === "metric") {
      metric = id;
      chart();
    } else {
      tab = id;
      table();
    }
  }
}
export async function showEvidence(key = "compare", symbol = "") {
  const refs = data.references;
  if (!refs[key]) key = Object.keys(refs)[0];
  const r = await api((example ? "example/" : "") + "evidence/" + refs[key]);
  const rowsForSymbol = symbol ? rows.find((x) => x.symbol === symbol) : null;
  const quote = rowsForSymbol
    ? await api((example ? "example/" : "") + "evidence/" + refs.snapshot)
    : null;
  const content = quote
    ? { 报价: quote.content.rows.filter((q) => q.symbol === symbol), 计算明细: rowsForSymbol }
    : r.content;
  openPanel(
    symbol ? "逐股证据 · " + symbol : "研究证据",
    `<div class="actions wrap">${Object.keys(refs)
      .map((k) => button("evidence", titles[k] || k, null, k === key ? "selected" : "", k))
      .join(
        "",
      )}</div><h3>${titles[key]} · ${esc(r.quality)}</h3><p class="muted">${esc(r.id)}</p>${key === "compare" ? `<p>公式版本　${esc(data.formula)}</p><p>收盘涨幅 =（收盘价 ÷ 昨收价 − 1）× 100%</p><p>等权均值按各指标有效样本计算，缺失不填零。</p>` : ""}<pre>${esc(JSON.stringify(content, null, 2))}</pre><small>内容指纹　${esc(r.digest)}</small>`,
    true,
  );
}
export const current = () => data;
