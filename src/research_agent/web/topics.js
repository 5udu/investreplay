import { $, api, button, esc, notify, options, stamp } from "./ui.js";

const stanceText = { support: "支持", against: "反证", inference: "推断", unverified: "待验证" };
const statusText = {
  OBSERVED: "已核对", WAITING_DATA: "等时点数据", WAITING_TRADE_EVIDENCE: "等交易证据",
  PLAN_DEVIATION: "有条件偏离", CHECKED_CONDITIONS_MET: "已查条件满足",
  UNKNOWN_PLAN: "缺事前预案", UNKNOWN_CONDITIONS: "条件未知", NO_VERIFIED_BUY: "无核实买入",
};

export async function topicsPage(id) {
  const [{ items }, timeline, indicators, results, rules] = await Promise.all([
    api("topics"), id ? api("topics/" + id + "/timeline") : null,
    api("indicators"), api("research-results"), id ? api("topics/" + id + "/followups") : null,
  ]);
  if (!location.hash.startsWith("#topics")) return;
  const latest = timeline?.versions.at(-1);
  const resultOptions = options(results.items.map((r) => [r.id, r.question]));
  $("#content").innerHTML = `<div class="titleRow"><h1>长期课题</h1></div>
    <div class="card padded research-form">
      <form id="topic-create">
        <label>课题名称<input name="title" maxlength="120" required></label>
        <label>待验证的判断<textarea name="statement" maxlength="1500" required></textarea></label>
        <label>什么证据会推翻它<textarea name="falsifier" maxlength="1500" required></textarea></label>
        <label>成立条件<input name="conditions" maxlength="1500"></label>
        <button type="submit" class="primary">确认并建立课题</button>
      </form>
      <nav>${items.map((topic) => button("go", topic.title, "file", "", "topics/" + topic.id)).join("")}</nav>
    </div>
    ${timeline ? `<section class="card padded research-form"><h2>${esc(timeline.title)}</h2>
      <button type="button" id="topic-chat" class="primary">从该课题发起对话</button>
      ${timeline.versions.map((v) => `<article class="padded"><b>版本 ${v.version} · ${esc(stamp(v.accepted_at))}</b>
        <p>${esc(v.statement)}</p><small>反证条件 · ${esc(v.falsifier)}</small>
        <p>成立条件 · ${esc(v.conditions || "未记录")}</p>
        ${v.conclusion ? `<p>历史结论 · ${esc(v.conclusion)}<br>适用范围 · ${esc(v.applies_to || "未记录")}</p>` : ""}
        ${v.reason ? `<p>${esc(v.reason)}</p>` : ""}</article>`).join("")}
      <details><summary>确认新的判断版本</summary><form id="topic-revise">
        <label>判断<textarea name="statement" required>${esc(latest.statement)}</textarea></label>
        <label>反证条件<textarea name="falsifier" required>${esc(latest.falsifier)}</textarea></label>
        <label>成立条件<input name="conditions" value="${esc(latest.conditions)}"></label>
        <label>本次研究结论<input name="conclusion" maxlength="1500"></label>
        <label>结论适用范围<input name="applies_to" maxlength="1500"></label>
        <label>修改依据<input name="reason" required></label>
        <button type="submit">确认新版本</button>
      </form></details>
      <details><summary>关联核验结果</summary><form id="topic-observe">
        <label>核验结果<select name="result_id" required>${resultOptions}</select></label>
        <label>观察时间（北京时间）<input name="observed_at" type="datetime-local" required></label>
        <label>证据关系<select name="stance">${options(["unverified","support","against","inference"].map(k => [k, stanceText[k]]))}</select></label>
        <label>备注<input name="note"></label><button type="submit">保存证据关联</button>
      </form></details>
      <details><summary>按交易日持续跟踪</summary><form id="topic-follow">
        <label>指标版本<select name="indicator_id" required>
          ${options(indicators.items.map((x) => [x.id, x.name + " · v" + x.version]))}
        </select></label>
        <label>起始交易日<input name="start_date" type="date" required></label>
        <button type="submit">启用跟踪</button>
      </form>
      ${rules.items.map((rule) => `<div class="historyRow">
        <span>v${rule.version} · ${esc(rule.start_date)} 起</span>
        <button type="button" data-follow-id="${esc(rule.id)}" data-active="${rule.active ? "1" : "0"}">${rule.active ? "暂停" : "恢复"}</button>
      </div>`).join("")}</details>
      <h3>验证时间线</h3>
      ${timeline.behavior_summary.map((row) => `<p>
        ${row.mode === "PROSPECTIVE" ? "前瞻跟踪" : "历史核对"} ·
        指标条件 ${row.condition == null ? "未知" : row.condition ? "满足" : "未满足"} ·
        已观察 ${row.observed_days} 日 · 有可判定实盘记录 ${row.known_behavior_days} 日
        ${row.known_behavior_days ? " · 其中有计划偏离 " + row.deviation_days + " 日" : ""}
      </p>`).join("")}
      ${timeline.observations.length ? timeline.observations.slice().reverse().map((item) => `<article class="padded">
        <b>v${item.version} · ${esc(item.session_date || stamp(item.observed_at))}</b>
        <p>${esc(statusText[item.status] || item.kind)} ${esc(stanceText[item.stance])}${item.note ? " · " + esc(item.note) : ""}</p>
        ${item.condition ? `<small>指标条件 · ${item.condition.value == null ? "未知" : item.condition.value ? "满足" : "未满足"}</small>` : ""}
        ${(item.behavior || []).map((b) => `<p>${esc(statusText[b.behavior] || b.behavior)} · ${esc(b.source_kind)}
          ${b.actual_pnl_fen == null ? "" : " · 实际损益 " + (b.actual_pnl_fen / 100).toFixed(2) + " 元"}</p>`).join("")}
        ${item.result_id ? `<a href="/v1/results/${encodeURIComponent(item.result_id)}/report">下载核验报告</a>` : ""}
      </article>`).join("") : "<p>还没有验证记录。</p>"}
    </section>` : ""}`;

  function submit(selector, action) {
    $(selector)?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(event.currentTarget));
      try { await action(fields); }
      catch (error) { notify(error.message); }
    });
  }
  submit("#topic-create", async (fields) => {
    const topic = await api("topics", {
      title: fields.title, initial: { conditions: fields.conditions || null, statement: fields.statement, falsifier: fields.falsifier },
    });
    location.hash = "topics/" + topic.id;
  });
  if (!timeline) return;
  submit("#topic-revise", async (fields) => {
    await api("topics/" + id + "/versions", { expected_version: latest.version, hypothesis: Object.fromEntries(Object.entries(fields).filter(([,v]) => v.trim())) });
    await topicsPage(id);
  });
  submit("#topic-observe", async (fields) => {
    await api("topics/" + id + "/observations", {
      ...fields, observed_at: fields.observed_at + ":00+08:00",
      note: fields.note || null, version: latest.version,
    });
    await topicsPage(id);
  });
  submit("#topic-follow", async (fields) => {
    await api("topics/" + id + "/followups", { ...fields, version: latest.version });
    await topicsPage(id);
  });
  $("#topic-chat").addEventListener("click", async () => {
    try {
      const session = await api("research-sessions", { title: timeline.title });
      await api("topics/" + id + "/sessions/" + session.id, {});
      location.hash = "research/" + session.id;
    } catch (error) { notify(error.message); }
  });
  for (const control of document.querySelectorAll("[data-follow-id]")) {
    control.addEventListener("click", async () => {
      try {
        await api("followups/" + control.dataset.followId, { active: control.dataset.active !== "1" });
        await topicsPage(id);
      } catch (error) { notify(error.message); }
    });
  }
}
