import {
  $,
  api,
  esc,
  stamp,
  button,
  badge,
  panel,
  openPanel,
  input,
  foot,
  options,
  notify,
  color,
  icon,
} from "./ui.js";
import { editPlan } from "./plans.js";
const origin = { REPLAY: "历史回放", PAPER: "模拟", REAL: "实盘" };
const proof = {
  SELF_REPORT: "手录估算",
  MARKET_PROXY: "行情代理",
  FILL_FILE: "成交文件",
  PAPER_LEDGER: "模拟账本",
};
const stages = {
  OPEN: "持仓",
  CLOSED: "已平仓",
  PARTIAL_EXIT: "部分退出",
  CANCELLED: "已撤单",
  UNFILLED: "未成交",
  MISSED: "未参与",
};
const events = { OBSERVE: "观察 / 估值", ORDER: "委托", FILL: "成交", CANCEL: "撤单", FEE: "费用" };
const verdict = {
  MET: "满足",
  NOT_MET: "未满足",
  UNKNOWN: "未知",
  NO_ORIGINAL: "无原件",
  SKIPPED: "已跳过",
  UNIQUE: "唯一匹配",
  SELECTED: "已选择",
  NO_DECISION_TIME: "决策时间未知",
};
const tools = {
  peer_snapshot: "同分钟快照",
  member_attribution: "剔除本股",
  execution_check: "费用凭证",
  constraint_check: "个人约束",
  alternative_check: "替代对照",
};
const stops = {
  SUFFICIENT: "已完成可用核对",
  SOURCE_MISSING: "缺少当时可用资料",
  LIMIT_REACHED: "补查额度已用完",
  SUMMARY_RESERVED: "保留总结额度",
  MODEL_FINISH: "模型选择结束",
  READY: "已取得观察",
  OUT_OF_SCOPE: "超出原候选范围",
  CONFLICT: "证据冲突",
};
const cn = (x) => (x ? x + (x.length === 16 ? ":00" : "") + "+08:00" : null);
const local = (x) => (x ? new Date(Date.parse(x) + 28800000).toISOString().slice(0, 19) : "");
const yuan = (x) =>
  x == null
    ? "待核"
    : (x / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const select = (name, title, items, chosen) =>
  `<label>${title}<select name="${name}">${options(Object.entries(items), chosen)}</select></label>`;
const timeInput = (name, title, value, required = false) =>
  input(name, title, local(value), "datetime-local", 'step="1" ' + (required ? "required" : ""));
const amt = (name, title, v) => input(name, title, v ?? "", "number", 'step="0.01" min="0"');
const toFen = (v) => (v === "" ? null : Math.round(Number(v) * 100));
let config, current, preview, versions, active;
export async function tradesPage(settings) {
  config = settings;
  $("#content").innerHTML =
    `<div class="titleRow"><h1>交易复核</h1><div class="tradeActions">${button("trLimits", "个人约束", "settings")}${button("trNew", "手录交易", "plus", "primary")}</div></div>
  <section class="card tradeIntro"><div><div class="meta">只读样例　/　2026.12.16</div><h2>合成标的 · 14:50 历史回放</h2><p>还原当时可见的证据，核对模拟成交与持仓成本。</p></div><div class="tradeActions">${config.trade_csv ? button("trCsv", "导入登记文件", "file") : ""}${button("trExample", "预览回放", "clock", "primary")}</div></section>
  <section class="card padded"><div class="between"><h2>交易记录</h2><span id="tradeCount" class="meta"></span></div>
  <form class="tradeFilters" id="tradeFilters">${input("symbol", "标的", "", "text", 'placeholder="如 SH990088"')}${input("day", "交易日", "", "date")}${select("source_kind", "来源", { "": "全部来源", ...origin })}${select("status", "状态", { "": "全部状态", ...stages })}<button type="submit">筛选</button></form><div id="tradeRows"></div></section>`;
  async function search(e) {
    e?.preventDefault();
    const q = new URLSearchParams(new FormData($("#tradeFilters")));
    q.set("symbol", q.get("symbol").trim().toUpperCase());
    const { items } = await api("trades?" + q);
    if (!$("#tradeRows")) return;
    $("#tradeCount").textContent = items.length + " 笔";
    $("#tradeRows").innerHTML =
      items
        .map(
          (t) =>
            `<button class="historyRow" data-do="trOpen" data-id="${t.trade_id}">${icon("layers", 20)}<span>${esc(t.symbol)}　·　${origin[t.source_kind]}<small>${stamp(t.intent_at || t.first_at)}　/　${proof[t.proof_kind]}　/　v${t.version}</small></span><b>${stages[t.status]}</b>${icon("arrow")}</button>`,
        )
        .join("") || '<div class="empty">还没有匹配的交易。可以先预览回放或手录一笔交易。</div>';
  }
  $("#tradeFilters").onsubmit = (e) => search(e).catch((err) => notify(err.message));
  await search();
}
function row(e = {}, i = 1) {
  return `<fieldset class="tradeEvent"><legend>事件</legend><div class="pair">${select("event_type", "类型", events, e.event_type || "FILL")}${select("side", "方向", { "": "无", BUY: "买入", SELL: "卖出" }, e.side || "BUY")}</div>
    <div class="pair">${timeInput("occurred_at", "发生时间", e.occurred_at || config.now, true)}${timeInput("available_at", "凭证到达时间（可空）", e.available_at)}</div>
    <div class="pair">${input("qty", "数量（股）", e.qty ?? "", "number", 'min="1"')}${input("price", "单价（元）", e.price || "", "number", 'min="0.00000001" step="any"')}</div>
    <div class="pair">${amt("fee", "费用（元，未知留空）", e.fee_fen == null ? "" : e.fee_fen / 100)}${input("order_key", "委托编号", e.order_key || "")}</div>
    <div class="between">${input("event_key", "稳定事件编号", e.event_key || "event-" + i, "text", "required")}${button("trRemove", "移除", null, "plain")}</div></fieldset>`;
}
function manual(v) {
  openPanel(
    v ? "更正交易 · v" + v.version : "手录交易",
    `<form id="trManual" data-revise="${v ? "yes" : ""}">
  <div class="pair">${input("symbol", "标的", v?.symbol, "text", 'placeholder="SZ990001" required pattern="(SH|SZ|BJ)[0-9]{6}"')}${select("source_kind", "来源", { PAPER: "模拟", REAL: "实盘自述" }, v?.source_kind || "PAPER")}</div>
  ${input("source_key", "稳定来源编号", v?.source_key || "manual:" + crypto.randomUUID(), "text", "required")}
  ${timeInput("intent_at", "意图时间（北京时间，可空）", v?.intent_at)}
  <div id="tradeEvents">${(v?.events || [{}]).map((e, i) => row(e, i + 1)).join("")}</div>
  ${button("trAdd", "添加事件", "plus")}<label>事后备注<textarea name="note">${esc(v?.note)}</textarea></label>
  ${v ? input("change_reason", "更正原因", "", "text", "required") : ""}
  <p class="muted">仅成交改变持仓。估值请选择观察并填入价格。成交金额按股数与单价计算。</p>${foot("预览交易")}</form>`,
    true,
  );
}
function timeline(rows) {
  return `<div class="tradeTable"><table><thead><tr><th>发生时间</th><th>事件</th><th>股数</th><th>单价</th><th>金额（元）</th><th>费用（元）</th><th>凭证可见</th></tr></thead><tbody>${rows.map((e) => `<tr><td>${stamp(e.occurred_at)}</td><td>${events[e.event_type]} ${e.side === "BUY" ? "买" : e.side === "SELL" ? "卖" : ""}</td><td>${e.qty ?? "—"}</td><td>${esc(e.price) || "—"}</td><td>${e.amount_fen == null ? "—" : yuan(e.amount_fen)}</td><td>${e.fee_fen == null && e.event_type !== "FILL" ? "—" : yuan(e.fee_fen)}</td><td>${stamp(e.available_at)}</td></tr>`).join("")}</tbody></table></div>`;
}
async function showPreview(data) {
  const p = await api("trades/preview", data);
  preview = { preview: data, input_digest: p.input_digest, preview_id: p.preview_id };
  const t = p.record;
  openPanel(
    "核对交易原件",
    `<h2>${t.symbol} · ${origin[t.source_kind]}</h2><p class="meta">${proof[t.proof_kind]} · 北京时间 ${t.saved_at ? "· 保存于 " + stamp(t.saved_at) : ""}</p>${timeline(t.events)}
    ${p.errors.map((x) => `<p class="error">${x.line ? "第 " + x.line + " 行 " : ""}${esc(x.code)}</p>`).join("")}
    ${p.missing.length ? '<p class="hint">存在缺失的凭证时间或费用，相关判断将保留未知。</p>' : ""}
    ${p.duplicate ? "<p>相同记录已存在，将打开已有版本。</p>" : ""}
    <footer>${button("close", "返回")}${p.errors.length ? "" : button("trSave", p.duplicate ? "打开记录" : "确认登记", "check", "primary")}</footer>`,
    true,
  );
}
async function openRecord(id, vid) {
  versions = (await api("trades/" + id + "/versions")).versions;
  active = versions.find((v) => v.id === vid) || versions.at(-1);
  const v = active;
  openPanel(
    "交易版本与复核",
    `<h2>${v.symbol} · ${origin[v.source_kind]} · v${v.version}</h2><p class="meta">${proof[v.proof_kind]}　登记于 ${stamp(v.recorded_at)}</p>
    <div class="tradeActions">${versions.map((a) => button("trVersion", "v" + a.version, null, a.id === v.id ? "primary" : "", a.id)).join("")}${v === versions.at(-1) && (v.proof_kind === "SELF_REPORT" || (config.trade_csv && ["PAPER_LEDGER", "FILL_FILE"].includes(v.proof_kind))) ? button("trCorrect", "更正", "edit") : ""}</div>
    ${timeline(v.events)}${v.change_reason ? `<p>修订原因　${esc(v.change_reason)}</p>` : ""}
    ${v.tasks.map((t) => button("task", "打开复核 · " + t.task_id.slice(0, 8), "file", "historyRow", t.task_id)).join("")}
    <form id="trReview">${input("question", "研究问题", "核对入场依据、实际执行和损益", "text", "required")}
    <div class="pair">${timeInput("decision_at", "决策时间（可空）", v.intent_at)}${timeInput(
      "evaluation_at",
      "评价截止",
      v.events
        .map((e) => e.occurred_at)
        .sort()
        .at(-1),
      true,
    )}</div>
    <div class="pair">${select("dataset", "行情来源", Object.fromEntries([...new Set(["json", ...config.datasets.filter((x) => x !== "a01")])].map((x) => [x, x.toUpperCase()])))}
    ${select("rounds", "最多补查", { 0: "固定核算", 1: "一次", ...(config.limits.max_supplements >= 2 ? { 2: "两次" } : {}) }, "1")}</div>
    <details><summary>对照与授权</summary>${input("alternative", "原候选代码，或 CASH 表示不参与")}${input("group", "原预案组名（多组时指定）")}
    <label class="inline"><input name="visible" type="checkbox">严格按凭证可见时间核算</label>
    ${config.provider !== "off" ? '<label class="inline"><input type="checkbox" name="model">允许本次模型选择补查，仅发送匿名状态与引用键，可能产生费用</label>' : ""}</details>
    ${foot("开始复核")}</form>`,
    true,
  );
}
export function tradeReport(r, settings, task) {
  current = r;
  config = settings;
  const x = r.execution,
    d = r.decision;
  const status = x.status === "UNAVAILABLE" ? "暂无可见凭证" : stages[x.status];
  const metric = (label, v) =>
    `<div><span class="meta">${label}</span><strong class="${color(v)}">${yuan(v)}</strong></div>`;
  const check = (label, v) =>
    `<div class="between"><span>${label}</span><b>${esc(verdict[v] || v)}</b></div>`;
  const rpl = r.replay;
  $("#content").innerHTML =
    `<div class="titleRow"><div><h1>${r.symbol} · 单笔复核</h1><p class="meta">${origin[r.source_kind]}　/　${proof[r.proof_kind]}　/　${status}</p></div><div class="tradeActions">${button("trFollow", "继续追问", "plus")}${button("go", "发起实验", "chart", "", "experiments/" + task.id)}${button("trDraft", "生成观察草稿", "edit")}<a class="btn" href="${r.download}" download>${icon("download")}导出报告</a></div></div>
    <section class="card padded"><div class="meta">北京时间　决策 ${stamp(d.at)}　→　评价 ${stamp(r.evaluation_at)}　${r.saved_at ? "· 原件保存 " + local(r.saved_at).replace("T", " ") : ""}</div>
    <div class="trMetrics">${metric("已实现（元）", x.realized_fen)}${metric("未实现（元）", x.unrealized_fen)}${metric("合计（元）", x.total_fen)}<div><span class="meta">剩余持仓（股）</span><strong>${x.remaining_qty ?? "—"}</strong></div></div>
    ${r.limitations.length ? `<div class="hint">${r.limitations.map(esc).join(" ")}</div>` : ""}</section>
    <div class="trGrid"><section class="card padded"><h2>决策依据</h2>${check("原预案", d.binding)}${d.group ? check("原分组", d.group) : ""}${check("入场触发", d.trigger)}${check("失效条件", d.invalidate)}${check("同组条件", d.peer_condition)}
    ${d.peer ? check(d.peer.basis + "上涨", d.peer.up + "/" + d.peer.denominator + " · " + ((100 * d.peer.up) / d.peer.denominator).toFixed(1) + "%") : ""}
    ${Object.entries(d.constraints)
      .map(([k, v]) =>
        check(
          {
            cap: "单笔上限",
            cash: "可用资金",
            permission: "交易权限",
            window: "可看盘时段",
            sellable: "可卖数量",
          }[k],
          v,
        ),
      )
      .join("")}
    ${rpl ? `<p class="hint">事后重建 · 预警时 ${esc(rpl.alert_pct)}%，14:50 剔除本股为 ${rpl.up}/${rpl.denominator}（${((100 * rpl.up) / rpl.denominator).toFixed(1)}%）。缺同轮全市场快照，无法判断主线与主动回流。</p>` : ""}</section>
    <section class="card padded"><h2>执行核算</h2>${check("入场成本（含费）", yuan(x.buy_cost_fen))}${check("剩余成本", yuan(x.remaining_cost_fen))}${check("持仓市值", yuan(x.market_fen))}${check("毛损益", yuan(x.gross_fen))}${check("估值时间", stamp(x.mark_at))}${r.deviation ? check("较计划数量差（股）", r.deviation.qty) + check("较计划金额差（元）", yuan(r.deviation.amount_fen)) : ""}${r.exits.map((e) => check("卖出 " + stamp(e.at) + " · 成交 / 同刻报价", e.price + " / " + (e.market_price || "未知"))).join("")}<p class="meta">按累计卖出数量分摊成本，不预扣未来卖费。</p></section></div>
    <section class="card padded"><h2>执行时间线</h2>${timeline(r.timeline)}</section>
    <div class="trGrid"><section class="card padded"><h2>假设对照</h2><p>${esc(r.comparison_text)}</p><h3>补查过程</h3>
    ${r.steps.map((s, i) => check(i + 1 + " · " + tools[s.tool], s.finding)).join("") || '<p class="muted">本次未执行可选补查。</p>'}
    ${r.focus_text ? `<p>解读重点　${esc(r.focus_text)}</p>` : ""}
    <p class="meta">决策 · ${esc(stops[d.stop] || d.stop)}　评价 · ${esc(stops[r.evaluation_stop] || r.evaluation_stop)}</p>
    <p class="meta">${task.usage.model_calls} 次模型调用 · ${task.usage.tokens} Token · ${task.usage.cost_fen} 分 · ${esc({ MODEL_OFF: "模型关闭", ACCEPTED: "引用已核验", BAD_CITATION: "模型引用未通过核验", MODEL_BUDGET: "模型预算不足", MODEL_UNKNOWN: "调用结果未知" }[r.agent.status] || r.agent.status)}</p></section>
    <section class="card padded"><h2>核验证据</h2>${Object.entries(r.references)
      .map(([name, ref]) =>
        button(
          "trEvidence",
          { decision: "决策快照", execution: "执行与金额", ...tools }[name] +
            " · " +
            ref.slice(0, 8),
          "file",
          "historyRow",
          ref,
        ),
      )
      .join("")}
    ${task.parent_task_id ? button("task", "查看父报告", "arrow", "", task.parent_task_id) : ""}</section></div>`;
}
export async function tradeAction(el, go) {
  const { do: a, id, key } = el.dataset;
  if (a === "trExample") return showPreview({ source_id: "radar_1450" });
  if (a === "trNew") return manual();
  if (a === "trCsv")
    return openPanel(
      "登记文件",
      `<form id="trSource">${input("source_key", "已登记 CSV 内的来源键", "", "text", "required")}${foot("预览交易")}</form>`,
    );
  if (a === "trLimits")
    return openPanel(
      "保存个人约束",
      `<form id="trConstraints">${timeInput("effective_from", "生效时间", config.now, true)}<div class="pair">${amt("cash", "可用资金（元）")}${amt("cap", "单笔上限（元）")}</div>${select("permitted", "交易权限", { "": "未知", yes: "允许", no: "不允许" })}${input("sellable_qty", "可卖数量（股）", "", "number", 'min="0"')}<div class="pair">${timeInput("start", "可看盘开始")}${timeInput("end", "可看盘结束")}</div><p class="muted">按保存时间记录新版本，不用于此前的决策。</p>${foot("保存约束")}</form>`,
    );
  if (a === "trAdd")
    return $("#tradeEvents").insertAdjacentHTML(
      "beforeend",
      row({ event_key: crypto.randomUUID() }),
    );
  if (a === "trRemove") return el.closest("fieldset").remove();
  if (a === "trCorrect") {
    if (active.proof_kind === "SELF_REPORT") return manual(active);
    return openPanel(
      "重新读取登记文件",
      `<form id="trRevision">${input("change_reason", "更正原因", "", "text", "required")}${foot("预览更正")}</form>`,
    );
  }
  if (a === "trSave") {
    const path = preview.preview.trade_id
      ? "trades/" + preview.preview.trade_id + "/versions"
      : "trades";
    const ref = await api(path, preview, key);
    await tradesPage(config);
    return openRecord(ref.trade_id, ref.trade_version_id);
  }
  if (a === "trOpen") return openRecord(id);
  if (a === "trVersion") return openRecord(active.trade_id, id);
  if (a === "trDraft")
    return editPlan(stamp(config.now).slice(0, 10), false, {
      ...current,
      topic: current.symbol + " 复核",
      details: { original: [{ symbol: current.symbol }] },
    });
  if (a === "trEvidence") {
    const ev = await api("evidence/" + id);
    return openPanel(
      "核验证据",
      `<p class="meta">${stamp(ev.created_at)} · ${esc(ev.id)}</p><pre class="tradeJson">${esc(JSON.stringify(ev.content, null, 2))}</pre>`,
      true,
    );
  }
  if (a === "trFollow")
    return openPanel(
      "派生复核",
      `<form id="trNext">${select("field", "只变更一项", { time: "评价时间", cash: "假设不参与", other: "比较原候选" })}${timeInput("at", "新评价时间", current.evaluation_at)}${input("symbol", "替代标的（仅比较原候选时填写）")}<p class="meta">保留原报告和交易版本，派生任务不继承模型授权。</p>${foot("提交追问")}</form>`,
    );
}
export async function tradeSubmit(form, key, go) {
  const f = Object.fromEntries(new FormData(form));
  if (form.id === "trManual") {
    const events = [...form.querySelectorAll("fieldset")].map((group) => {
      const v = Object.fromEntries([...group.elements].map((el) => [el.name, el.value]));
      const e = {
        event_key: v.event_key,
        event_type: v.event_type,
        occurred_at: cn(v.occurred_at),
        available_at: cn(v.available_at),
        price: v.price || null,
        qty: v.qty ? Number(v.qty) : null,
        order_key: v.order_key || null,
        side: ["FILL", "ORDER"].includes(v.event_type) ? v.side : null,
      };
      if (v.event_type === "FILL") {
        if (!v.price || !v.qty) throw Error("成交须提供单价和股数");
        e.amount_fen = Math.round(Number(v.price) * e.qty * 100);
      }
      if (v.fee !== "") e.fee_yuan = v.fee;
      return e;
    });
    if (!events.length) throw Error("请添加至少一条事件");
    const body = {
      manual: {
        symbol: f.symbol,
        source_kind: f.source_kind,
        source_key: f.source_key,
        intent_at: cn(f.intent_at),
        events,
        note: f.note || null,
      },
    };
    if (form.dataset.revise)
      Object.assign(body, {
        trade_id: active.trade_id,
        expected_version: active.version,
        change_reason: f.change_reason,
      });
    return showPreview(body);
  }
  if (form.id === "trRevision")
    return showPreview({
      source_id: "trade_csv",
      source_key: active.source_key,
      trade_id: active.trade_id,
      expected_version: active.version,
      change_reason: f.change_reason,
    });
  if (form.id === "trSource")
    return showPreview({ source_id: "trade_csv", source_key: f.source_key });
  if (form.id === "trConstraints") {
    if (Boolean(f.start) !== Boolean(f.end)) throw Error("请同时填写时段起止时间");
    await api(
      "constraints",
      {
        effective_from: cn(f.effective_from),
        cash_fen: toFen(f.cash),
        cap_fen: toFen(f.cap),
        permitted: f.permitted ? f.permitted === "yes" : null,
        sellable_qty: f.sellable_qty ? Number(f.sellable_qty) : null,
        windows: f.start ? [[cn(f.start), cn(f.end)]] : null,
      },
      key,
    );
    panel.close();
    return notify("已保存约束版本");
  }
  const body =
    form.id === "trNext"
      ? {
          kind: "TRADE_FOLLOW",
          parent_task_id: current.task_id,
          ...(f.field === "time"
            ? { evaluation_at: cn(f.at) }
            : { alternative: f.field === "cash" ? "CASH" : f.symbol }),
        }
      : {
          kind: "TRADE_REVIEW",
          trade_version_id: active.id,
          question: f.question,
          decision_at: cn(f.decision_at),
          evaluation_at: cn(f.evaluation_at),
          dataset: f.dataset,
          group: f.group || null,
          alternative: f.alternative || null,
          retrospective: !f.visible,
          engine: f.rounds === "0" ? "fixed" : f.model ? "model" : "rule",
          share_aggregates: !!f.model,
          budget: {
            max_supplements: Number(f.rounds),
            max_model_calls: f.model ? config.limits.max_model_calls : 0,
          },
        };
  const result = await api("tasks", body, key);
  go("task/" + result.task_id);
}
