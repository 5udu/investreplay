import { $, api, button, esc, notify, openPanel, options, pct, stamp } from "./ui.js";

import { bindEvaluation, bindTraces } from "./evaluation.js";

let stream;
let active;
const terminal = new Set(["COMPLETED", "PARTIAL", "FAILED", "CANCELLED"]);

export function stopResearchStream() {
  stream?.close();
  stream = undefined;
}

function answerMarkup(answer) {
  if (!answer) return "";
  return `<p>${esc(answer.summary || answer.stop)}</p>
    ${answer.topic ? `<p>${esc(answer.topic.title)} · ${esc(answer.topic.versions.at(-1)?.statement)}</p>
      ${button("go", "打开课题", "file", "", "topics/" + answer.topic.id)}` : ""}
    ${answer.indicator_draft ? `<details><summary>查看指标草稿</summary>
      <pre>${esc(JSON.stringify(answer.indicator_draft, null, 2))}</pre></details>
      <button type="button" data-save-indicator="${esc(JSON.stringify(answer.indicator_draft))}">确认保存第 1 版</button>` : ""}
    ${answer.strategy_draft ? `<details><summary>查看策略草稿</summary>
      <pre>${esc(JSON.stringify(answer.strategy_draft, null, 2))}</pre></details>
      <button type="button" data-save-strategy="${esc(JSON.stringify(answer.strategy_draft))}">确认冻结实验草稿</button>` : ""}
    ${answer.strategy_result ? `<p>基准 ${pct(answer.strategy_result.A.net_return_pct)} · 变体 ${pct(answer.strategy_result.B.net_return_pct)} ·
      可比较信号 ${answer.strategy_result.qualified} · 未知 ${answer.strategy_result.unknown}</p>
      <details><summary>查看证据和对照</summary><pre>${esc(JSON.stringify(answer.strategy_result, null, 2))}</pre></details>` : ""}
    ${(answer.facts || []).map((fact) => `<div class="historyRow">
      <span><b>${esc(fact.label)}</b> · ${esc(fact.value)}
      ${fact.evaluation_at ? `<small>评价于 ${esc(stamp(fact.evaluation_at))}</small>` : ""}</span>
      <button type="button" data-research-evidence="${esc(fact.evidence_id)}">证据</button>
    </div>`).join("")}
    ${(answer.candidates || []).map((item) =>
      `<button type="button" class="historyRow" data-result-choice="${esc(item.id)}">${esc(item.question)}</button>`
    ).join("")}
    ${answer.issues?.length ? `<small>证据缺口 · ${esc(answer.issues.join("、"))}</small>` : ""}`;
}

function watch(runId, sessionId, config) {
  stopResearchStream();
  stream = new EventSource("/v1/research-runs/" + encodeURIComponent(runId) + "/events");
  stream.addEventListener("progress", (event) => {
    const data = JSON.parse(event.data);
    const spot = $("#research-progress");
    if (spot && sessionId === active) {
      spot.textContent = data.kind.startsWith("TOOL_")
        ? "已核对 · " + data.payload.action.tool
        : data.kind;
    }
  });
  stream.addEventListener("finished", () => {
    stopResearchStream();
    if (sessionId === active && location.hash.startsWith("#research/")) {
      researchPage(config, sessionId).catch((error) => notify(error.message));
    }
  });
}

export async function researchPage(config, sessionId) {
  stopResearchStream();
  active = sessionId;
  const [{ items }, session, results] = await Promise.all([
    api("research-sessions"),
    sessionId ? api("research-sessions/" + encodeURIComponent(sessionId)) : null,
    api("research-results"),
  ]);
  if (sessionId !== active || !location.hash.startsWith("#research")) return;
  const pending = session?.runs.find((run) => !terminal.has(run.state));
  $("#content").innerHTML = `<div class="titleRow"><h1>研究对话</h1></div>
    <details class="card padded bench" id="benchmarks"><summary>评测历史与版本对照</summary>
      <p>仅同一数据、预算和模型下的结果可比。离线模式使用规则响应，横线表示不适用。</p><section></section></details>
    <div class="card padded">
      <form id="research-session-form">
        <label>会话标题<input name="title" maxlength="120" required></label>
        <button class="primary" type="submit">新建会话</button>
      </form>
      <nav>${items.map((item) =>
        button("go", item.title, "file", item.id === sessionId ? "active" : "", "research/" + item.id)
      ).join("")}</nav>
    </div>
    ${session ? `<section class="card padded"><h2>${esc(session.title)}</h2>
      ${session.runs.map((run) => `<article class="card padded">
        <h3>${esc(run.question)}</h3>${answerMarkup(run.result)}
        <details class="bench" data-run-trace="${esc(run.id)}"><summary>执行轨迹与调用用量</summary><pre></pre></details>
        ${run.id === pending?.id ? '<p id="research-progress" role="status">正在核对</p><button type="button" id="research-cancel">停止</button>' : ""}
      </article>`).join("")}
      <form id="research-turn">
        <label>核对结果<select name="result_id">
          ${options([["", "沿用当前结果或搜索"], ...results.items.map((r) => [r.id, r.question])])}
        </select></label>
        <label>研究问题<textarea name="question" maxlength="2400" required placeholder="具体是哪条条件失效了？"></textarea></label>
        ${config.provider === "deepseek" ? '<label><input name="share_model" type="checkbox">允许本轮将问题原文和工具返回的研究事实发送给 DeepSeek</label>' : ""}
        <button class="primary" type="submit" ${pending ? "disabled" : ""}>发送</button>
      </form></section>` : ""}`;
  bindEvaluation($("#benchmarks"));
  bindTraces($("#content"));
  const create = $("#research-session-form");
  create.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const item = await api("research-sessions", { title: create.elements.title.value });
      location.hash = "research/" + item.id;
    } catch (error) { notify(error.message); }
  });
  if (!session) return;
  const form = $("#research-turn");
  for (const control of document.querySelectorAll("[data-save-strategy]")) {
    control.addEventListener("click", async () => {
      try {
        const spec = JSON.parse(control.dataset.saveStrategy);
        await api("strategy-research", spec);
        location.hash = "indicators";
      } catch (error) { notify(error.message); }
    });
  }
  for (const control of document.querySelectorAll("[data-save-indicator]")) {
    control.addEventListener("click", async () => {
      try {
        const spec = JSON.parse(control.dataset.saveIndicator);
        await api("indicators", { spec, expected_version: 0 });
        control.disabled = true;
        notify("已保存指标 " + spec.name);
      } catch (error) { notify(error.message); }
    });
  }
  for (const link of document.querySelectorAll("[data-research-evidence]")) {
    link.addEventListener("click", async () => {
      try {
        const evidence = await api("evidence/" + encodeURIComponent(link.dataset.researchEvidence));
        openPanel("原始证据", `<pre>${esc(JSON.stringify(evidence.content, null, 2))}</pre>`, true);
      } catch (error) { notify(error.message); }
    });
  }
  for (const choice of document.querySelectorAll("[data-result-choice]")) {
    choice.addEventListener("click", () => {
      form.elements.result_id.value = choice.dataset.resultChoice;
      form.elements.question.focus();
    });
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fields = new FormData(form);
    const submit = form.querySelector("button[type=submit]");
    submit.disabled = true;
    try {
      await api("research-sessions/" + sessionId + "/turns", {
        question: fields.get("question"),
        result_id: fields.get("result_id") || null,
        share_model: Boolean(fields.get("share_model")),
      });
      await researchPage(config, sessionId);
    } catch (error) { notify(error.message); }
    finally { submit.disabled = false; }
  });
  if (pending) {
    watch(pending.id, sessionId, config);
    $("#research-cancel").addEventListener("click", async () => {
      try {
        await api("research-runs/" + pending.id + "/cancel", {});
        await researchPage(config, sessionId);
      } catch (error) { notify(error.message); }
    });
  }
}
