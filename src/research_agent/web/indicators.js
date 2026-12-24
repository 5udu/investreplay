import { $, api, esc, notify, openPanel, options, pct } from "./ui.js";

const blank = ["", "请选择"];
const iso = (value) => value.length === 16 ? value + ":00+08:00" : value + "+08:00";

function strategyResult(result) {
  const { A, B, comparison } = result;
  openPanel("策略对照结果", `<p>${esc(result.scope)}</p>
    <p>可比较信号 ${result.qualified} · 保留 ${result.kept} · 证据不足 ${result.unknown}</p>
    <table><thead><tr><th>账户</th><th>净收益</th><th>最大回撤</th><th>买入数</th></tr></thead>
    <tbody>${[["基准", A], ["变体", B]].map(([name, x]) => `<tr><td>${name}</td>
    <td>${pct(x.stats.net_return_pct)}</td><td>${pct(x.stats.max_drawdown_pct)}</td>
    <td>${x.stats.buys}</td></tr>`).join("")}</tbody></table>
    <p>首个分歧日 ${esc(comparison.first_divergence || "无")} · 有效随机对照 ${comparison.valid_draws}</p>
    <details><summary>分月贡献与极端成交</summary><pre>${esc(JSON.stringify(comparison, null, 2))}</pre></details>`, true);
}

async function watchStrategy(id) {
  for (;;) {
    if (location.hash !== "#indicators") return;
    const info = await api("strategy-research/" + id + "/status");
    if (info.state === "COMPLETED") {
      const result = await api("strategy-research/" + id + "/result");
      await indicatorsPage();
      if (location.hash === "#indicators") strategyResult(result);
      return;
    }
    if (["FAILED", "CANCELLED"].includes(info.state)) {
      $("#strategy-description").textContent = info.error_code || "实验已取消。";
      return;
    }
    $("#strategy-description").textContent = info.state === "RUNNING" ? "正在模拟和核算。" : "已排队。";
    await new Promise((resolve) => setTimeout(resolve, 800));
  }
}
export async function indicatorsPage() {
  const [catalog, materials, runs] = await Promise.all([
    api("indicators"), api("research/materials"), api("strategy-research"),
  ]);
  if (location.hash !== "#indicators") return;
  const indicatorNames = catalog.items.map((x) => [x.id, x.name + " · v" + x.version]);
  const materialNames = materials.sets.map((x) => [x.material_set_id, "材料 " + x.material_set_id.slice(0, 8)]);
  let draft;
  let strategy;
  $("#content").innerHTML = `<div class="titleRow"><h1>指标与策略</h1></div>
    <section class="card padded research-form"><h2>定义和试算指标</h2>
      <form id="indicator-draft">
        <label>名称<input name="name" maxlength="100" required placeholder="偏热且接力弱"></label>
        <label>公式<textarea name="formula" maxlength="1500" required placeholder="RHI-P 达到偏热线 且 收盘 STEI 低于 45"></textarea></label>
        <button type="submit" class="primary">生成草稿</button>
      </form>
      <div id="indicator-preview">
        <form id="indicator-eval">
          <label>试算对象<select name="id">${options([["", "当前草稿"], ...indicatorNames])}</select></label>
          <label>指标交易日<input type="date" name="session_date" required></label>
          <label>可见截止（北京时间）<input type="datetime-local" name="as_of" required></label>
          <label><input type="checkbox" name="reconstructed">允许使用历史重建数据</label>
          <button type="submit">试算</button>
        </form>
        <p id="indicator-description" role="status"></p>
        <button type="button" id="indicator-save" disabled>确认保存指标版本</button>
      </div>
    </section>
    <section class="card padded research-form"><h2>策略对照实验</h2>
      <form id="strategy-draft">
        <label>实验名称<input name="name" required></label>
        <label>材料版本<select name="material_set_id" required>${options([blank, ...materialNames])}</select></label>
        <label>过滤指标<select name="indicator_id" required>${options([blank, ...indicatorNames])}</select></label>
        <label>开始日<input type="date" name="start_date" required></label>
        <label>结束日<input type="date" name="end_date" required></label>
        <label>研究截止（北京时间）<input type="datetime-local" name="research_as_of" required></label>
        <label>父实验<select name="parent_id">${options([blank, ...runs.items.map((x) => [x.id, x.name])])}</select></label>
        <button type="submit" class="primary">冻结实验草稿</button>
      </form>
      <p id="strategy-description" role="status"></p>
      <button type="button" id="strategy-run" disabled>确认运行两个模拟账户</button>
      <button type="button" id="strategy-cancel" hidden>取消实验</button>
      <h3>已登记的实验</h3>
      ${runs.items.map((x) => `<div class="historyRow"><span>${esc(x.name)}</span>
        <button type="button" data-strategy-id="${esc(x.id)}" data-digest="${esc(x.spec_digest)}"
          data-state="${esc(x.state)}"
          data-completed="${x.completed ? "1" : "0"}">${x.completed ? "查看结果" : "查看进度或草稿"}</button>
        ${x.parent_id ? `<button type="button" data-compare-before="${esc(x.parent_id)}" data-compare-after="${esc(x.id)}">与父版比较</button>` : ""}
      </div>`).join("")}
    </section>`;

  function wire(id, action) {
    $(id).addEventListener("submit", async (event) => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(event.currentTarget));
      try { await action(fields); }
      catch (error) { notify(error.message); }
    });
  }
  wire("#indicator-draft", async (data) => {
    draft = (await api("indicators/draft", data)).spec;
    $("#indicator-description").textContent = draft.description;
    $("#indicator-save").disabled = false;
  });
  wire("#indicator-eval", async (data) => {
    if (!data.id && !draft) return notify("请先生成草稿或选择指标。");
    const body = { session_date: data.session_date, as_of: iso(data.as_of),
      reconstructed: Boolean(data.reconstructed) };
    const outcome = data.id
      ? await api("indicators/" + data.id + "/preview", body)
      : await api("indicators/preview", { ...body, spec: draft });
    openPanel("指标试算", `<p>${outcome.value == null ? "条件未知" : outcome.value ? "条件满足" : "条件未满足"}</p>
      <pre>${esc(JSON.stringify(outcome.checks, null, 2))}</pre>`, true);
  });
  $("#indicator-save").addEventListener("click", async () => {
    if (!draft) return;
    try {
      const current = Math.max(0, ...catalog.items.filter((x) => x.name === draft.name).map((x) => x.version));
      const result = await api("indicators", { spec: draft, expected_version: current });
      notify("已保存 " + result.name + " · v" + result.version);
      await indicatorsPage();
    } catch (error) { notify(error.message); }
  });
  wire("#strategy-draft", async (data) => {
    strategy = await api("strategy-research", {
      ...data, parent_id: data.parent_id || null, research_as_of: iso(data.research_as_of),
    });
    $("#strategy-description").textContent = "已冻结 " + strategy.signals + " 个信号，其中 " + strategy.known + " 个具备时点证据。";
    $("#strategy-run").disabled = strategy.known === 0;
  });
  const run = $("#strategy-run");
  run.addEventListener("click", async () => {
    if (!strategy) return;
    run.disabled = true;
    try {
      const id = strategy.id;
      await api("strategy-research/" + id + "/run", { spec_digest: strategy.spec_digest });
      const cancel = $("#strategy-cancel");
      cancel.hidden = false;
      cancel.onclick = async () => {
        try { await api("strategy-research/" + id + "/cancel", {}); }
        catch (error) { notify(error.message); }
      };
      try { await watchStrategy(id); }
      finally { cancel.hidden = true; }
    } catch (error) { notify(error.message); }
    finally { run.disabled = false; }
  });
  for (const item of document.querySelectorAll("[data-strategy-id]")) {
    item.addEventListener("click", async () => {
      try {
        if (item.dataset.completed === "1") {
          strategyResult(await api("strategy-research/" + item.dataset.strategyId + "/result"));
        } else if (["QUEUED", "RUNNING", "FAILED", "CANCELLED"].includes(item.dataset.state)) {
          await watchStrategy(item.dataset.strategyId);
        } else {
          strategy = { id: item.dataset.strategyId, spec_digest: item.dataset.digest };
          $("#strategy-description").textContent = "已选择此前冻结的实验草稿。";
          run.disabled = false;
        }
      } catch (error) { notify(error.message); }
    });
  }
  for (const item of document.querySelectorAll("[data-compare-before]")) {
    item.addEventListener("click", async () => {
      try {
        const value = await api("strategy-research/" + item.dataset.compareBefore + "/compare/" + item.dataset.compareAfter);
        openPanel("策略版本比较", `<p>${value.comparable ? "同一核算口径" : "口径或样本有差异，收益差暂不可比较"}
          · 共同信号 ${value.common_signals}</p>
          <p>父版 ${pct(value.before_return_pct)} · 当前版 ${pct(value.after_return_pct)}
          ${value.delta_pp == null ? "" : " · 差值 " + Number(value.delta_pp).toFixed(4) + " 个百分点"}</p>
          <pre>${esc(JSON.stringify(value.changes, null, 2))}</pre>`);
      } catch (error) { notify(error.message); }
    });
  }
}
