import { api, esc } from "./ui.js";

const labels = { fixed: "固定流程", native: "原生模型", current: "原循环", optimized: "候选循环" };
const metrics = [
  ["task_success_rate", "任务成功"], ["numerical_accuracy", "数值"], ["citation_accuracy", "引用"],
  ["temporal_leakage_rate", "时点泄漏"], ["tool_precision", "工具精确率"], ["tool_recall", "召回率"],
  ["invalid_rate", "无效调用"], ["repeat_rate", "重复调用"], ["recovery_rate", "恢复"],
  ["tokens", "Token"], ["p50_ms", "P50 ms"], ["p95_ms", "P95 ms"],
  ["estimated_fen", "估算费用（分）"], ["unsettled", "用量待核"]
];

function table(run) {
  const arms = Object.keys(run.summary);
  const value = (x, i) => x == null ? "—" : i < 9 ? (100 * x).toFixed(1) + "%" : x.toLocaleString("zh-CN");
  return `<h3>${esc(run.model)} · ${esc(run.run)}</h3>
    <p>代码 ${esc(run.version.slice(0, 10))} · 数据 ${esc(run.dataset.slice(0, 10))}</p>
    <div class="benchScroll"><table><thead><tr><th>合成任务</th>${arms.map(a => `<th>${labels[a]} · ${esc(run.summary[a].n)} 题</th>`).join("")}</tr></thead>
    <tbody>${metrics.map(([k, title], i) => `<tr><th>${title}</th>${arms.map(a => `<td>${esc(value(run.summary[a][k], i))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

export function bindEvaluation(root) {
  root.addEventListener("toggle", async () => {
    if (!root.open) return;
    const body = root.querySelector("section");
    try {
      const { items } = await api("evaluation/history");
      body.innerHTML = items.length ? items.map((r, i) => i ? `<details><summary>${esc(r.run)} · ${esc(r.model)}</summary>${table(r)}</details>` : table(r)).join("") :
        "还没有已完成的评测。运行 python -m evaluation.cli 后重新展开。";
    } catch (error) { body.textContent = error.message; }
  });
}

export function bindTraces(root) {
  for (const panel of root.querySelectorAll("[data-run-trace]")) {
    panel.addEventListener("toggle", async () => {
      if (!panel.open) return;
      const body = panel.querySelector("pre");
      try {
        const run = await api("research-runs/" + encodeURIComponent(panel.dataset.runTrace));
        body.textContent = JSON.stringify({ 状态: run.state, 停止原因: run.result?.stop,
          技能: run.result?.skill, 用量: run.usage, 执行: run.result?.trace,
          核验引用: run.result?.facts, 回执: run.events }, null, 2);
      } catch (error) { body.textContent = error.message; }
    });
  }
}
