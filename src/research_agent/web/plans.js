import { $, esc, stamp, button, api, badge, input, foot, openPanel, options } from "./ui.js";
let all = [],
  view,
  revision,
  sourceRefs;
const ops = { ge: "≥", gt: ">", eq: "=", lt: "<", le: "≤" };
const kinds = { return_pct: "个股涨幅 (%)", mean_return_pct: "组均涨幅 (%)", n_up: "上涨家数" };
const line = (m) => [m.symbol, m.group_key, m.inclusion_reason].join("，");
function ruleText(rule) {
  if (!rule) return "未设置";
  if (typeof rule === "string") return esc(rule);
  return rule.conditions
    .map((c) =>
      esc(`${stamp(c.window)}　${c.subject} ${kinds[c.metric]} ${ops[c.operator]} ${c.threshold}`),
    )
    .join(rule.aggregation === "all" ? " 且 " : " 或 ");
}
export function plansPage(list) {
  $("#content").innerHTML =
    `<div class="titleRow"><h1>观察预案</h1><div class="actions">${button("import", "导入示例预案", "download")}${button("newPlan", "新建观察卡", "plus", "primary")}</div></div>
 <section class="card tableBox"><table><thead><tr><th>题材与判断</th><th>计划日期</th><th>最新版本</th><th>有效版本</th><th>操作</th></tr></thead><tbody>${list.map((v) => `<tr><td><b>${esc(v.topic)}</b><div class="ellipsis muted">${esc(v.thesis)}</div></td><td>${v.trade_date}</td><td>v${v.version}　${badge(v.state)}</td><td>${v.active ? "v" + v.active.version : "—"}</td><td>${button("plan", "查看版本", null, "link", v.plan_id)}</td></tr>`).join("")}</tbody></table>${list.length ? "" : '<div class="empty">尚无观察预案。可以新建观察卡，或导入 A01 历史预案。</div>'}</section>`;
}
export async function versions(id) {
  all = (await api("plans/" + id + "/versions")).versions;
  showVersion(all.length);
}
export function showVersion(n) {
  view = all[n - 1];
  const latest = all.at(-1),
    prev = all.find((v) => v.id === view.parent_version_id);
  const canChange =
    (view === latest && ["DRAFT", "ADOPTED"].includes(view.state)) ||
    (latest.state === "DISCARDED" && view.state === "ADOPTED");
  const fields = [
    ["计划日期", (v) => v.trade_date],
    ["研究判断", (v) => esc(v.thesis)],
    ["观察窗口", (v) => esc(v.observe_window)],
    ["触发条件", (v) => ruleText(v.trigger)],
    ["失效条件", (v) => ruleText(v.invalidate)],
    ["固定名单", (v) => v.members.map((m) => esc(line(m))).join("<br>")],
    ["原文", (v) => esc(v.original_text)],
  ];
  openPanel(
    "预案版本 · " + view.topic,
    `<div class="actions wrap">${all.map((v) => button("version", "v" + v.version, null, v === view ? "selected" : "", v.version)).join("")} ${badge(view.state)}</div>
 <p>${view.adopted_at ? "采纳于 " + stamp(view.adopted_at) : "登记于 " + stamp(view.created_at)}　${esc(view.change_reason)}</p>
 <div class="compareVersions"><table><thead><tr><th>字段</th>${prev ? "<th>v" + prev.version + "</th>" : ""}<th>v${n}</th></tr></thead><tbody>${fields.map(([k, f]) => `<tr class="${prev && f(view) !== f(prev) ? "changed" : ""}"><td>${k}</td>${prev ? "<td>" + f(prev) + "</td>" : ""}<td>${f(view)}</td></tr>`).join("")}</tbody></table></div>
 <h4>版本记录</h4>${view.actions.map((a) => `<p>${stamp(a.occurred_at)}　${{ ADOPT: "采纳", REPLACE: "替换", DISCARD: "放弃" }[a.action]}</p>`).join("") || '<p class="muted">尚无操作记录</p>'}
 <h4>历史核对</h4>${view.reviews.map((t) => button("task", t.question, "file", "link", t.id)).join("") || '<p class="muted">尚无核对记录</p>'}
 <footer>${canChange ? button("edit", "修订", "edit") : ""}${view.state === "DRAFT" ? button("decision", "放弃草稿", null, "danger", "DISCARD") + button("decision", "采纳预案", "check", "primary", "ADOPT") : ""}${["ADOPTED", "RECONSTRUCTION"].includes(view.state) ? button("runPlan", "发起核对", "send", "primary", view.id) : ""}</footer>`,
    true,
  );
}
export function decide(action) {
  const adopt = action === "ADOPT";
  openPanel(
    adopt ? "确认采纳预案" : "确认放弃草稿",
    `<form id="decision" data-action="${action}"><p>${esc(view.topic)} · v${view.version}　共 ${view.members.length} 条成员记录</p><p>${adopt ? "采纳后，此版本将成为当前有效预案，替换此前的有效版本。" : "放弃后该草稿不再可用，历史记录仍保留。"}</p>${foot(adopt ? "确认采纳" : "确认放弃")}</form>`,
  );
}
function ruleRow(c = {}) {
  return `<div class="ruleRow"><input aria-label="条件对象" placeholder="代码或组名" value="${esc(c.subject)}" required><select aria-label="指标">${options(Object.entries(kinds), c.metric)}</select><select aria-label="比较符">${options(Object.entries(ops), c.operator)}</select><input aria-label="阈值" type="number" placeholder="阈值" step="any" required value="${esc(c.threshold)}"><input aria-label="条件时间" type="datetime-local" required value="${c.window ? stamp(c.window).replace(" ", "T") : ""}">${button("removeRule", "移除", null, "link")}</div>`;
}
function ruleForm(name, title, rule) {
  return `<fieldset id="${name}"><legend>${title}</legend><div class="between"><select aria-label="条件组合">${options(
    [
      ["all", "全部满足"],
      ["any", "任一满足"],
    ],
    rule?.aggregation,
  )}</select>${button("addRule", "添加条件", "plus", "link")}</div>${typeof rule === "string" ? input(name + "Text", "原文字段（添加结构化条件后替换）", rule) : ""}<div class="rules">${(rule?.conditions || []).map(ruleRow).join("")}</div></fieldset>`;
}
export function addRule(el) {
  el.closest("fieldset").querySelector(".rules").insertAdjacentHTML("beforeend", ruleRow());
}
export function editPlan(today, revise = false, result = null) {
  revision = revise ? view : null;
  sourceRefs = result?.task_id ? Object.values(result.references) : [];
  const v = revision || {},
    members =
      v.members?.map(line) ||
      result?.details.original?.map((r) => r.symbol + "，" + result.topic + "，原组观察") ||
      [];
  openPanel(
    revise ? "修订观察卡" : "新建观察卡",
    `<form id="card" data-source="${esc(result?.task_id)}">
 <div class="pair">${input("topic", "题材", v.topic || result?.topic || "", "text", "required")}${input("trade_date", "计划日期", v.trade_date || today, "date", "required")}</div>
 ${input("thesis", "研究判断", v.thesis, "text", 'required placeholder="记录待验证的判断"')}
 ${input("observe_window", "观察窗口", v.observe_window || "次日", "text", "required")}
 <label>固定名单 · 每行填写代码，组名，入选理由<textarea required name="members" placeholder="SZ990001，观察组，符合筛选条件">${esc(members.join("\n"))}</textarea></label>
 ${ruleForm("trigger", "触发条件", v.trigger)}${ruleForm("invalidate", "失效条件", v.invalidate)}
 <label>预案原文<textarea name="original_text" required>${esc(v.original_text)}</textarea></label>
 ${revise ? input("reason", "修订原因", "", "text", "required") : ""}<div class="muted">保存为草稿后，需手动确认采纳。所有时间为北京时间。</div>${foot("保存草稿")}</form>`,
    true,
  );
}
function readRule(name) {
  const box = $("#" + name);
  const conditions = [...box.querySelectorAll(".ruleRow")].map((row) => {
    const [subject, metric, operator, threshold, at] = [
      ...row.querySelectorAll("input,select"),
    ].map((e) => e.value.trim());
    return {
      subject,
      metric,
      operator,
      threshold,
      window: at + ":00+08:00",
      unit: metric === "n_up" ? "count" : "pct",
    };
  });
  return conditions.length
    ? { conditions, aggregation: box.querySelector("select").value }
    : box.querySelector("label input")?.value || null;
}
export async function savePlan(form, key) {
  const values = Object.fromEntries(new FormData(form));
  const base = () => ({ expected_version: all.length, target_version: view.version });
  if (form.id === "decision")
    return api(
      "plans/" + view.plan_id + "/actions",
      { ...base(), action: form.dataset.action },
      key,
    );
  const members = values.members
    .trim()
    .split(/\r?\n/)
    .filter((s) => s.trim())
    .map((row) => {
      const [symbol, group_key, ...reasons] = row.split(/[,，]/).map((s) => s.trim());
      if (!/^(SZ|SH|BJ)\d{6}$/i.test(symbol) || !group_key || !reasons.join("").trim())
        throw Error("请按“交易所代码，组名，入选理由”填写名单");
      return { symbol: symbol.toUpperCase(), group_key, inclusion_reason: reasons.join("，") };
    });
  const { topic, trade_date, thesis, original_text, observe_window } = values;
  const plan = {
    topic,
    trade_date,
    thesis,
    original_text,
    observe_window,
    members,
    trigger: readRule("trigger"),
    invalidate: readRule("invalidate"),
  };
  if (revision)
    return api(
      "plans/" + revision.plan_id + "/actions",
      { ...base(), action: "REVISE", reason: values.reason, changes: plan },
      key,
    );
  if (form.dataset.source) {
    plan.source_task_id = form.dataset.source;
    plan.source_refs = sourceRefs;
  }
  return api("plans", plan, key);
}
export const selectedPlan = () => view;
