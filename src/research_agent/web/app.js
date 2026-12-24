import {
  $,
  api,
  esc,
  icon,
  stamp,
  button,
  badge,
  panel,
  notify,
  openPanel,
  explain,
  input,
  options,
  foot,
} from "./ui.js";
import { experimentsPage, experimentReport, experimentAction } from "./experiments.js";
import { tradesPage, tradeReport, tradeAction, tradeSubmit } from "./trades.js";
import { renderReport, showEvidence, reportAction, current } from "./report.js";
import { researchPage, stopResearchStream } from "./research.js";
import { topicsPage } from "./topics.js";
import { indicatorsPage } from "./indicators.js";
import {
  plansPage,
  versions,
  showVersion,
  editPlan,
  addRule,
  savePlan,
  decide,
  selectedPlan,
} from "./plans.js";

let config,
  tasks = [],
  plans = [],
  state,
  events,
  generation = 0;
const titles = {
  experiments: "量化实验",
  trades: "交易复核",
  home: "研究工作台",
  history: "研究记录",
  plans: "观察预案",
  task: "研究详情",
  research: "研究对话",
  topics: "长期课题",
  indicators: "指标与策略",
};
const stages = {
  manifest: "核对材料清单",
  scores: "逐股复算 市场广度",
  audit: "核对 信号",
  arm_A: "重放基准账户",
  arm_B: "重放过滤账户",
  aggregate: "汇总反证",
  decision_seal: "封存决策依据",
  execution: "核对成交与费用",
  model_action_1: "选择第二轮补查",
  peer_snapshot: "查同分钟快照",
  member_attribution: "剔除本股后核对",
  constraint_check: "核对个人约束",
  execution_check: "查找费用凭证",
  alternative_check: "比较替代方案",
  bind: "绑定预案",
  original: "查找原件",
  decision: "核对决策依据",
  snapshot: "冻结行情",
  compare: "计算分组",
  review: "检查条件",
  verify: "核验证据",
  publish: "生成报告",
  model_intent: "解析意图",
  model_action_0: "选择补查",
  model_summary: "整理结论",
};
const dateTime = (x) => stamp(x).replace(" ", "T");
const terminal = ["COMPLETED", "PARTIAL", "FAILED", "CANCELLED"];
const route = () => location.hash.slice(1).split("/")[0] || "home";
const go = (dest) => {
  panel.close();
  document.body.classList.remove("mobileOpen");
  if (location.hash === "#" + dest) load();
  else location.hash = dest;
};
function sidebar() {
  const page = route(),
    id = location.hash.split("/")[1],
    active =
      page === "task"
        ? tasks.find((t) => t.id === id)?.kind === "TRADE_REVIEW"
          ? "trades"
          : tasks.find((t) => t.id === id)?.kind === "EXPERIMENT"
            ? "experiments"
            : "home"
        : page;
  $("#side").innerHTML =
    `<div class="brand"><img src="/assets/mark.svg" alt="" width="34"><b>InvestReplay</b></div>
 ${button("new", "新建研究", "plus", "primary new")}
 <nav>${[
   ["home", "work"],
   ["research", "search"],
   ["topics", "clock"],
   ["indicators", "layers"],
   ["trades", "trend"],
   ["experiments", "chart"],
   ["plans", "plans"],
   ["history", "clock"],
 ]
   .map(([k, i]) => button("go", titles[k], i, k === active ? "active" : "", k))
   .join("")}</nav>
 <div class="recent"><div class="between"><b>最近研究</b><button class="plain" data-do="searchHistory" aria-label="搜索研究">${icon("search", 16)}</button></div>
 ${tasks
   .slice(0, 9)
   .map((t) =>
     button("task", t.question, "file", "recentItem " + (id === t.id ? "current" : ""), t.id),
   )
   .join("")}
 <button class="recentItem ${page === "home" ? "current" : ""}" data-do="go" data-id="home">${icon("chart")}<span>机器人板块次日表现</span><small>示例</small></button></div>
 <button class="local" data-do="settings"><i>${icon("db", 19)}</i><span>本地工作区<small>${config.provider === "off" ? "离线模式" : config.provider === "mock" ? "模拟模型" : "DeepSeek · 按次授权"}</small></span>${icon("settings", 18)}</button>`;
  $("#head").innerHTML =
    `<div><button class="plain" data-do="toggle" aria-label="切换侧栏">${icon("panel", 19)}</button><em></em><button class="plain crumbs" data-do="go" data-id="home">研究工作台</button>${icon("arrow", 14)}<b>${page === "home" || page === "task" ? "核对详情" : titles[page] || "研究"}</b></div>
 <div><span class="online"><i class="dot dn"></i>本地服务正常</span><em></em><button class="plain" data-do="help" aria-label="使用说明">${icon("info", 19)}</button></div>`;
}
async function refresh() {
  [config, { items: tasks }, { items: plans }] = await Promise.all([
    api("workspace"),
    api("tasks"),
    api("plans"),
  ]);
  sidebar();
}
function history() {
  $("#content").innerHTML =
    `<div class="titleRow"><h1>研究记录</h1>${button("new", "新建研究", "plus", "primary")}</div><div class="card tableBox"><div class="padded"><label class="search">${icon("search")}<input id="query" placeholder="搜索问题、日期或题材"></label></div><div id="history"></div></div>`;
  function filter() {
    const term = $("#query").value.trim().toLowerCase();
    const list = tasks.filter((t) =>
      (t.question + stamp(t.evaluation_at) + (t.topic || "")).toLowerCase().includes(term),
    );
    $("#history").innerHTML = list.length
      ? list
          .map(
            (t) =>
              `<button class="historyRow" data-do="task" data-id="${t.id}">${icon("file", 20)}<span>${esc(t.question)}<small>${esc(t.topic || (t.mode === "TRADE" ? "交易复核" : t.mode === "EXPERIMENT" ? "量化实验" : "待选择"))}　·　评价于 ${stamp(t.evaluation_at)}</small></span>${badge(t.status)}${icon("arrow")}</button>`,
          )
          .join("")
      : '<div class="empty">未找到研究记录</div>';
  }
  $("#query").oninput = filter;
  filter();
}
function taskScreen(s) {
  $("#content").innerHTML =
    `<div class="titleRow"><div class="titleLine"><h1>${esc(s.question)}</h1>${badge(s.status)}</div>${!terminal.includes(s.status) ? button("cancel", "取消研究", null, "danger") : ""}</div>
 <section class="card padded"><div class="meta">评价时间 ${stamp(s.evaluation_at)} · 版本修订 ${s.revision}</div>
 ${
   s.status === "WAITING"
     ? s.choices?.length
       ? `<h3>${s.wait_reason === "GROUP_SELECTION" ? "请选择核对分组" : "请选择当时的预案"}</h3>${s.allow_skip ? button("choose", s.wait_reason === "GROUP_SELECTION" ? "跳过分组" : "跳过预案", null, "", "SKIP") : ""}${s.choices.map((c) => `<button class="historyRow" data-do="choose" data-id="${c.plan_version_id}"><span>${esc(c.topic)}${c.version ? ` · v${c.version}　${c.trade_date}` : ""}<small>${esc(c.thesis)}</small></span>选择 ${icon("arrow")}</button>`).join("")}`
       : `<h3>没有找到当时可用的原件</h3><p>请检查计划日期和决策时间。事后材料只能用于历史重建。</p>${button("go", "查看观察预案", "plans", "", "plans")}`
     : terminal.includes(s.status)
       ? `<h3>${s.status === "CANCELLED" ? "研究已取消" : esc(explain(s.stop_reason))}</h3>${button("new", "新建研究", "plus")}`
       : '<h3 id="stage">正在连接任务进度…</h3><progress></progress>'
 }
 <p class="muted" id="usage">${s.usage.steps} 步 · ${s.usage.model_calls} 次模型调用 · ${s.usage.tokens} Token · 预估 ${s.usage.cost_fen} 分</p></section>`;
}
function subscribe(s, gen) {
  const source = (events = new EventSource("/v1/tasks/" + s.id + "/events?after=" + s.last_seq));
  const reread = () => {
    source.close();
    if (gen === generation) load();
  };
  ["snapshot", "reset", "done", "waiting"].forEach((kind) => source.addEventListener(kind, reread));
  source.onerror = (e) => {
    if (e.data || source.readyState === 2) reread();
    else if ($("#stage")) $("#stage").textContent = "连接中断，正在尝试重连…";
  };
  for (const kind of ["stage", "progress", "usage"])
    source.addEventListener(kind, (e) => {
      if (gen !== generation || !$("#stage")) return;
      const item = JSON.parse(e.data);
      const prefix = item.round_no ? `第 ${item.round_no} 轮 · ` : "";
      $("#stage").textContent =
        prefix +
        (stages[item.stage] ||
          (item.stage.startsWith("control_")
            ? `随机对照 · 第 ${1 + Number(item.stage.slice(8)) / 50} / 10 批`
            : "核对中"));
      $("#usage").textContent =
        `已完成 ${item.progress} 项 · ${item.usage.model_calls} 次模型调用 · ${item.usage.tokens} Token`;
    });
}
async function load() {
  const gen = ++generation;
  events?.close();
  stopResearchStream();
  state = null;
  try {
    await refresh();
    if (gen !== generation) return;
    const page = route();
    if (page === "experiments") await experimentsPage(config);
    else if (page === "research") await researchPage(config, location.hash.split("/")[1]);
    else if (page === "topics") await topicsPage(location.hash.split("/")[1]);
    else if (page === "indicators") await indicatorsPage();
    else if (page === "trades") await tradesPage(config);
    else if (page === "history") history();
    else if (page === "plans") plansPage(plans);
    else if (page === "task") {
      const task = await api("tasks/" + encodeURIComponent(location.hash.split("/")[1]));
      if (gen !== generation) return;
      state = task;
      if (task.result) {
        const result = await api("results/" + task.result.id);
        if (gen === generation) {
          if (result.kind === "TRADE_REVIEW") tradeReport(result, config, task);
          else if (result.kind === "EXPERIMENT") await experimentReport(result, task, config);
          else renderReport(result, config, false, task);
        }
      } else {
        taskScreen(task);
        if (task.status !== "WAITING" && !terminal.includes(task.status)) subscribe(task, gen);
      }
    } else {
      const result = await api("example");
      if (gen === generation) renderReport(result, config, true);
    }
    window.scrollTo(0, 0);
  } catch (e) {
    if (gen === generation)
      $("#content").innerHTML =
        `<div class="card empty">${esc(e.message)} ${button("retry", "重新加载")}</div>`;
  }
}
const enabledPlans = () =>
  plans.flatMap((p) => (p.active ? [p.active] : p.origin === "RECONSTRUCTION" ? [p] : []));
function askForm(version = "", follow = false) {
  const list = enabledPlans();
  openPanel(
    follow ? "继续追问" : "新建研究",
    `<form id="ask" data-follow="${follow ? "yes" : ""}">
 <label>研究问题<textarea name="question" required maxlength="2000" placeholder="${follow ? "例如：那改成 11:00 呢？" : "例如：核对昨天的机器人预案，触发条件成立了吗？"}">${version ? "核对原预案的表现和触发条件" : ""}</textarea></label>
 ${
   follow
     ? '<p class="muted">沿用原版本、名单及决策时点。仅修改评价时间，例如“改为 2026-12-22 11:00”。</p>'
     : `<label>原始预案<select id="version" name="plan_version_id">${options([["", "按问题自动查找已采纳预案"], ...list.map((x) => [x.id, x.trade_date + " · " + x.topic + " v" + x.version + (x.origin === "RECONSTRUCTION" ? "（历史重建）" : "")])], version)}</select></label>
 <div id="params"></div>${!list.length ? `<div class="hint">还没有有效预案。${button("newPlan", "新建观察卡", null, "link")} 或 ${button("import", "导入 A01 合成示例", null, "link")}</div>` : ""}
 <details><summary>分组与执行预算</summary><div class="pair">${input("original_ref", "原组名称", "", "text", 'placeholder="单组可留空"')}${input("comparison_ref", "对照组名称")}</div><div class="pair">${input("max_steps", "最大步骤", config.limits.max_steps, "number", 'min="1" required')}${input("timeout_seconds", "超时（秒）", config.limits.timeout_seconds, "number", 'min="1" required')}</div></details>`
 }
 ${config.provider === "deepseek" ? '<label class="inline"><input type="checkbox" name="share">允许本次将匿名汇总发送至 DeepSeek，可能产生费用</label>' : ""}
 ${foot("提交研究")}</form>`,
  );
  if (follow) return;
  const change = () => {
    const item = list.find((v) => v.id === $("#version").value);
    const past = item?.origin === "RECONSTRUCTION";
    const choices = config.datasets.filter((d) => past || ["json", "csv"].includes(d));
    $("#params").innerHTML = `<label>行情来源<select name="dataset" required>${
      choices.length
        ? options(
            choices.map((d) => [d, d === "a01" ? "A01 · 机器人合成样例" : d.toUpperCase()]),
            "a01",
          )
        : '<option value="">请先在配置中登记 JSON 或 CSV 行情</option>'
    }</select></label>
  ${past ? '<p class="hint">历史重建不计个人命中率。</p>' : input("decision_at", "原决策截止时间", item?.adopted_at ? dateTime(item.adopted_at) : "", "datetime-local", 'required step="1"')}
  ${input("evaluation_at", "评价时间（北京时间）", past ? config.evaluation_date + "T15:00" : dateTime(config.now), "datetime-local", "required")}`;
    if (item?.adopted_at)
      $("#ask [name=decision_at]").value = new Date(Date.parse(item.adopted_at) + 28800000 + 1000)
        .toISOString()
        .slice(0, 19);
    $("#ask [name=comparison_ref]").value = past ? "a01:reason" : "";
  };
  $("#version").onchange = change;
  change();
}
const cn = (v) => v + (v.length === 16 ? ":00" : "") + "+08:00";
async function submitAsk(form, key) {
  const f = Object.fromEntries(new FormData(form));
  const body = { question: f.question, share_aggregates: !!f.share };
  if (form.dataset.follow === "yes") {
    body.parent_task_id = state.id;
    body.conversation_id = state.conversation_id;
  } else {
    body.dataset = f.dataset;
    body.mode = f.decision_at ? "ADOPTED" : "RECONSTRUCTION";
    if (f.decision_at) body.decision_at = cn(f.decision_at);
    body.evaluation_at = cn(f.evaluation_at);
    for (const k of ["plan_version_id", "original_ref", "comparison_ref"])
      if (f[k]?.trim()) body[k] = f[k].trim();
    body.budget = { max_steps: Number(f.max_steps), timeout_seconds: Number(f.timeout_seconds) };
  }
  const r = await api("tasks", body, key);
  if (r.task_id) go("task/" + r.task_id);
  else
    openPanel(
      "预案查找",
      r.candidates
        .map((c) => button("plan", c.topic + " · " + c.trade_date, "file", "historyRow", c.plan_id))
        .join("") || "没有找到匹配的预案",
    );
}
async function act(el) {
  const { do: action, id } = el.dataset;
  if (action.startsWith("exp")) return experimentAction(el, go, config);
  if (action.startsWith("tr")) return tradeAction(el, go);
  switch (action) {
    case "go":
      return go(id);
    case "retry":
      return load();
    case "task":
      return go("task/" + id);
    case "toggle":
      return document.body.classList.toggle(innerWidth < 850 ? "mobileOpen" : "collapsed");
    case "searchHistory":
      events?.close();
      generation++;
      panel.close();
      document.body.classList.remove("mobileOpen");
      history();
      historyFocus();
      return;
    case "close":
      return panel.close();
    case "help":
      return openPanel(
        "使用说明",
        "<h3>从观察卡开始</h3><p>先建立观察卡，检查名单和条件后采纳。新建研究可选择有效预案，也可按问题查找。</p><h3>体验历史核对</h3><p>首页 A01 是隔离示例。导入后可在观察预案中发起历史重建，查看逐股差异和证据。</p><h3>接入个人行情</h3><p>请在本地配置登记数据文件和交易日历。时间均为北京时间，盘中核对不使用未到期的收盘数据。</p>",
      );
    case "settings":
      return openPanel(
        "本地工作区",
        `<h3>运行配置</h3><p>行情源　${config.datasets.join("、").toUpperCase()}</p><p>模型　${config.provider === "off" ? "已关闭" : config.provider}</p><p>已登记交易日　${config.sessions.length} 天</p><p>任务步数上限　${config.limits.max_steps}</p><p>模型调用上限　${config.limits.max_model_calls} 次</p><p>费用预算　${config.limits.max_cost_fen} 分 / 任务</p><p class="muted">配置由本地管理员通过 TOML 文件管理。</p>`,
      );
    case "new":
      return askForm();
    case "follow":
      return askForm("", true);
    case "choose":
      await api(
        "tasks/" + state.id + "/resume",
        { answer: id, wait_id: state.wait_id, expected_revision: state.revision },
        el.dataset.key,
      );
      return load();
    case "cancel": {
      const fresh = await api("tasks/" + state.id);
      await api(
        "tasks/" + state.id + "/cancel",
        { expected_revision: fresh.revision },
        el.dataset.key,
      );
      return load();
    }
    case "evidence":
      return showEvidence(id || "compare");
    case "stock":
      return showEvidence("compare", id);
    case "plan":
      return versions(id);
    case "version":
      return showVersion(Number(id));
    case "runPlan":
      return askForm(selectedPlan().id);
    case "newPlan":
    case "edit":
    case "fromReport":
      return editPlan(
        stamp(config.now).slice(0, 10),
        action === "edit",
        action === "fromReport" ? { ...current(), task_id: state?.id } : null,
      );
    case "addRule":
      return addRule(el);
    case "removeRule":
      return el.closest(".ruleRow").remove();
    case "decision":
      return decide(id);
    case "import": {
      const r = await api("example/import", {}, "a01-import-v1");
      await refresh();
      if (route() === "plans") plansPage(plans);
      return versions(r.plan_id);
    }
    default:
      reportAction(action, id, el);
  }
}
function historyFocus() {
  window.history.pushState(null, "", "#history");
  sidebar();
  $("#query").focus();
}
document.addEventListener("click", async (e) => {
  const el = e.target.closest("[data-do]");
  if (!el || el.disabled) return;
  el.disabled = true;
  el.dataset.key ??= crypto.randomUUID();
  try {
    await act(el);
  } catch (err) {
    notify(err.message);
  } finally {
    el.disabled = false;
  }
});
panel.addEventListener("input", (e) => {
  if (e.target.form) delete e.target.form.dataset.key;
});
panel.addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  if (form.dataset.busy) return;
  form.dataset.busy = "1";
  form.dataset.key ??= crypto.randomUUID();
  e.submitter.disabled = true;
  try {
    if (form.id.startsWith("tr")) await tradeSubmit(form, form.dataset.key, go);
    else if (form.id === "ask") await submitAsk(form, form.dataset.key);
    else {
      const saved = await savePlan(form, form.dataset.key);
      await refresh();
      if (route() === "plans") plansPage(plans);
      await versions(saved.plan_id);
      notify("已保存 · v" + saved.version);
    }
  } catch (err) {
    let msg = form.querySelector(".error");
    if (!msg) {
      msg = document.createElement("p");
      msg.className = "error";
      form.querySelector("footer").before(msg);
    }
    msg.textContent = err.message;
    msg.scrollIntoView({ block: "nearest" });
  } finally {
    delete form.dataset.busy;
    e.submitter.disabled = false;
  }
});
window.addEventListener("hashchange", load);
window.addEventListener("pagehide", () => {
  events?.close();
  stopResearchStream();
});
window.addEventListener("pageshow", (e) => {
  if (e.persisted) load();
});
$("#shade").onclick = () => document.body.classList.remove("mobileOpen");
load();
