import { $, api, esc, button, badge, openPanel, notify } from "./ui.js";

let card, report;
const titles = { BREADTH_GROUP: "市场广度分档", SIGNAL_AUDIT: "信号审计", BREADTH_AB: "信号 × 市场广度 双账户" };
const bands = { STRONG: "强档", MID: "中档", WEAK: "弱档", MISSING: "缺分" };
const labels = {
  scores: "每日分数",
  groups: "分档统计",
  differences: "覆盖缺口",
  signals: "预登记信号",
  months: "分月归因",
  extremes: "极端成交",
  decisions: "新日选",
  controls: "随机对照",
  ledger_A: "基准流水",
  ledger_B: "过滤流水",
  ledger_FULL: "全期流水",
  equity_A: "基准权益",
  equity_B: "过滤权益",
  equity_FULL: "全期权益",
};
const actions = {
  BUY: "买入",
  HELD_AT_AUCTION: "竞价前占仓",
  FILTERED: "过滤",
  SELL_CLOSE: "收盘卖出",
  SELL_OPEN: "开盘卖出",
  SELL_BLOCKED: "卖出受阻",
  MISSING_SCORE: "缺分",
  INSUFFICIENT_CASH: "不足一手",
  OPEN_MISSING: "缺开盘报价",
  HALTED: "停牌",
};
const amount = (n) =>
  n == null
    ? "—"
    : (n / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = (n) => (n == null ? "—" : n.toFixed(2) + "%");
const key = () => crypto.randomUUID();
const table = (cols, rows) =>
  `<div class="xp-scroll"><table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((v) => `<td>${v}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
const block = (name, body) =>
  `<section class="card padded xp-block"><h3>${esc(name)}</h3>${body}</section>`;
const stat = (k, v) => `<div><small>${esc(k)}</small><b>${esc(v)}</b></div>`;
const links = (items) =>
  items
    .map(
      (r) =>
        `<button class="historyRow" data-do="${r.task_id ? "task" : "expOpen"}" data-id="${esc(r.task_id || r.id)}"><span>${esc(r.question)}<small>${titles[r.template]} · v${r.version} · ${esc(r.created_at.slice(0, 10))} ${esc(r.stop_reason)}</small></span>${r.status === "DRAFT" ? "待确认" : badge(r.status)}</button>`,
    )
    .join("") || '<p class="muted">没有匹配的实验。</p>';
const hits = (items) =>
  items
    .map(
      (m) =>
        `<div class="xp-hit"><span>${esc(m.title)} <small>v${m.version} · ${m.rows ?? "文档"} ${m.rows ? "行" : ""} · ${esc(m.start)} ${esc(m.end)}</small></span><small>${esc(m.content_digest.slice(0, 10))}</small></div>`,
    )
    .join("") || "暂无已登记材料";

export async function experimentsPage() {
  const [data, history] = await Promise.all([api("research/materials"), api("experiments")]);
  if (!location.hash.startsWith("#experiments")) return;
  const parent = location.hash.split("/")[1];
  $("#content").innerHTML =
    `<div class="titleRow"><h1>量化实验</h1><span class="muted">本地计算 · 模拟账户</span></div>
  <div class="xp-wrap">${block(
    parent ? "从单笔复核发起 · 仅关联任务，不导入个人成交" : "研究问题",
    data.sets.length
      ? `<textarea id="xQuestion" aria-label="研究问题" rows="2">只在前一交易日市场广度达到 50% 时参与示例策略，扣费后表现是否改善？</textarea>
  <div class="xp-bar"><select id="xTemplate" aria-label="实验模板"><option value="">自动识别模板</option>${Object.entries(
    titles,
  )
    .map(([k, v]) => `<option value="${k}">${v}</option>`)
    .join("")}</select>
  <select id="xSet" aria-label="材料版本">${data.sets.length > 1 ? '<option value="">选择材料版本</option>' : ""}${data.sets.map((x) => `<option value="${x.material_set_id}">${x.recorded_at.slice(0, 10)} · ${x.digest.slice(0, 8)}</option>`).join("")}</select>
  ${button("expDraft", "预览实验", null, "primary")}</div><p class="muted">也可以选择 市场广度分档或 信号审计。确认前不会运行。</p>`
      : "<p>尚未登记研究资料。在项目目录执行以下命令，再刷新页面。</p><pre>research-agent research register --demo</pre>",
  )}
  ${block("查找旧研究", `<div class="xp-bar"><input id="xSearch" placeholder="信号、广度或失败原因" aria-label="查找材料">${button("expSearch", "搜索")}</div><div id="xHits">${hits(data.hits.slice(0, 4))}</div>${data.sets.length ? button("expAudit", "核查信号覆盖") : ""}`)}
  ${block("实验记录", '<div id="xHistory">' + links(history.items) + "</div>")}</div>`;
}
function preview(v, config) {
  if (v.required) {
    notify("请选择实验模板和唯一材料版本");
    return;
  }
  card = v;
  const s = v.spec,
    ab = s.template === "BREADTH_AB";
  openPanel(
    "确认实验方案",
    `<div class="xp-wrap"><h3>${esc(s.question)}</h3><p>${titles[v.template]} · v${v.version} · ${s.window.start_date} 至 ${s.window.last_session}</p>
  ${v.change ? `<p class="xp-note">唯一改动　市场广度 ≥ ${esc(v.change.before)} → ${esc(v.change.after)}，父实验保留。</p>` : ""}
  ${
    ab
      ? `<p class="xp-note">A　前日广度已知的全部信号<br>B　仅增加 市场广度 ≥ ${s.filter.threshold}</p>
  <p>同日起各 10,000 元，单仓整手。缺分日双方不新开仓。竞价前有仓即跳过。未平仓按期末收盘估值。</p>
  <p>双边佣金 0.025%（最低 5 元），过户费 0.001%，卖出印花税 0.05%。分项四舍五入到分。买入后下一交易日收盘退出，受阻顺延至下一开盘。</p>
  <p>按月等信号数随机对照 500 次 · 种子 ${s.controls.seed}</p>`
      : "<p>按原始观测与归档记录核对。资料不足时保留缺项。</p>"
  }
  <p class="muted">模拟账户 · 样本内探索 · 方案 ${v.spec_digest.slice(0, 12)}</p>
  ${v.existing?.length ? button("task", "查看同条件已有结果", null, "", v.existing[0].task_id) : ""}
  <label>补查上限<select id="xRounds">${[0, 1, 2]
    .filter((n) => n <= config.limits.max_supplements)
    .map((n) => `<option value="${n}" ${n === 1 ? "selected" : ""}>${n} 轮</option>`)
    .join("")}</select></label>
  ${config.provider !== "off" ? `<label><input type="checkbox" id="xModel"> 本次允许 ${esc(config.provider)} 读取匿名摘要，最多 ${Math.min(4, config.limits.max_model_calls)} 次、${config.limits.max_cost_fen} 分</label>` : ""}
  <div class="xp-bar">${button("expRun", "确认运行", null, "primary")}${button("close", "返回")}</div></div>`,
  );
}
function chart(series) {
  const a = series.equity_A,
    b = series.equity_B;
  if (!a?.length || a.length !== b?.length || [...a, ...b].some((r) => r.equity_fen == null))
    return "<p>缺少完整估值，暂不绘制。</p>";
  const all = [...a, ...b].map((r) => r.equity_fen / 100);
  const lo = Math.floor(Math.min(...all) / 1000) * 1000,
    hi = Math.ceil(Math.max(...all) / 1000) * 1000 || 10000;
  const y = (v) => 20 + (170 * (hi - v)) / Math.max(1, hi - lo);
  const line = (rows, c) =>
    `<polyline fill="none" stroke="${c}" stroke-width="2.6" points="${rows.map((r, i) => [76 + (649 * i) / Math.max(1, rows.length - 1), y(r.equity_fen / 100)].join(",")).join(" ")}"/>`;
  return `<div class="xp-legend"><b>● A 原策略</b><b>● B 过滤版</b>　日末权益 / 元</div><svg class="xp-chart" viewBox="0 0 740 225" role="img" aria-label="每日权益曲线">${[lo, Math.round((lo + hi) / 2), hi].map((v) => `<path d="M76 ${y(v)}H725" stroke="#e1e5f0"/><text x="0" y="${y(v) + 5}">${v}</text>`).join("")}${line(a, "#6253d9")}${line(b, "#09876b")}<text x="76" y="217">${a[0].session}</text><text x="725" text-anchor="end" y="217">${a.at(-1).session}</text></svg>`;
}
export async function experimentReport(r, task, config) {
  const series = await api("results/" + r.id + "/series");
  if (location.hash !== "#task/" + task.id) return;
  report = r;
  const c = r.comparison,
    a = r.audit,
    s = r.score,
    x = r.arms;
  const headline = c
    ? stat("净差 / 百分点", c.delta_pp?.toFixed(4) ?? "未知") +
      stat("A 扣费收益", pct(x.A.net_return_pct)) +
      stat("B 扣费收益", pct(x.B.net_return_pct)) +
      stat("随机对照位置", pct(c.percentile))
    : stat("有效分数", s.valid + " / " + s.days) +
      (a
        ? stat("预登记信号", a.signals) + stat("覆盖缺口", a.missing)
        : "");
  const sections = [];
  if (c) {
    sections.push(
      block(
        "共同窗口 · " + c.common_start + " 起",
        chart(series) +
          table(
            ["账户", "净收益", "最大回撤", "买入", "费用 / 元", "未平仓", "期末 / 元"],
            Object.entries(x).map(([k, b]) => [
              k,
              pct(b.net_return_pct),
              pct(b.max_drawdown_pct),
              b.buys,
              amount(b.fees_fen),
              b.open_qty + " 股",
              amount(b.equity_fen),
            ]),
          ) +
          `<p class="muted">FULL 为全期参考。${c.pool_count} 个有分信号，B 保留 ${c.kept} 个。选择日期查看当日资金和事件。</p>
      <div class="xp-bar"><input type="date" id="xDay" aria-label="复核日期" value="${c.first_divergence || c.common_start}">${button("expDay", "查看当日流水")}${button("expFirst", "首个分歧日")}</div>`,
      ),
    );
    sections.push(
      block(
        "反证与分月归因",
        `<p>随机对照匹配每月入选信号数。相对 A 的净差分位数（百分点）</p><div class="xp-stats">${Object.entries(
          c.quantiles,
        )
          .map(([k, v]) => stat(k.toUpperCase(), v?.toFixed(2) ?? "—"))
          .join("")}</div>` +
          table(
            ["月份", "A 月末 / 元", "B 月末 / 元", "差额变化 / 元"],
            c.months.map((m) => [m.month, amount(m.a_fen), amount(m.b_fen), amount(m.change_fen)]),
          ) +
          table(
            ["最差已平仓", "卖出日", "代码", "净损益 / 元"],
            c.extremes.map((m) => [m.arm, m.session, m.code, amount(m.pnl_fen)]),
          ),
      ),
    );
    sections.push(
      block(
        "追问与派生版本",
        `<div class="xp-bar"><input id="xFollow" aria-label="实验追问" value="那改成 60 呢">${button("expFork", "预览子实验")}${button("expCompare", "比较版本")}</div>`,
      ),
    );
  }
  if (a)
    sections.push(
      block(
        "信号与日期核验",
        `<p>已登记 ${a.signals} 条信号，缺前日广度或不在窗口内 ${a.missing} 条。</p>
         <div class="xp-bar">${button("expDiff", "查看覆盖缺口")}${!c ? button("expFrom", "以此版本做对照") : ""}</div>`,
      ),
    );
  sections.push(
    block(
      "市场广度分档 · 每日等权",
      table(
        ["档位", "天数", "日均变动"],
        s.groups.map((g) => [bands[g.band], g.days, pct(g.mean_change_pct)]),
      ),
    ),
  );
  sections.push(
    block(
      "核验与导出",
      `<p>已补查 ${
        Object.keys(r.agent.observations)
          .map(
            (k) =>
              ({
                inspect_date_window: "日期边界",
                inspect_missing_score: "缺少广度",
                inspect_divergence: "首次分歧",
                inspect_ledger_event: "账户事件",
                inspect_concentration: "月度集中",
                inspect_availability: "可见时间",
              })[k],
          )
          .join("、") || "0 项"
      } · 待查 ${r.agent.remaining.length} 项</p><p>${task.usage.steps} 步 · ${task.usage.model_calls} 次模型调用 · ${task.usage.cost_fen} 分　${esc(r.agent.stop)}</p><div class="xp-bar">${Object.entries(
        r.references,
      )
        .map(([k, v]) =>
          button(
            "expEvidence",
            { score: "指标", audit: "审计", arms: "账户", comparison: "对照" }[k] + "证据",
            null,
            "",
            v,
          ),
        )
        .join("")}${button("expText", "完整报告")}</div>
  <div class="xp-files"><a href="${r.download}">Markdown ↓</a>${r.account_file ? `<a href="/v1/results/${r.id}/accounts.parquet">账户 Parquet ↓</a>` : ""}${r.tables.map((k) => `<a href="/v1/results/${r.id}/tables/${k}">${labels[k]} ↓</a>`).join("")}</div>`,
    ),
  );
  $("#content").innerHTML =
    `<div class="titleRow"><h1>${titles[r.template]} · v${r.version}</h1>${button("go", "实验列表", null, "", "experiments")}</div>
    <div class="xp-wrap">${block(r.scope, `<h2>${esc(r.conclusion)}</h2><div class="xp-stats">${headline}</div><p class="xp-note">${c && c.percentile != null ? `${c.valid_draws} 组随机对照中，有 ${(100 - c.percentile).toFixed(1)}% 的收益高于过滤版。B 期末持有 ${x.B.open_qty} 股，按收盘价估值。` : ""}${a ? `已登记信号中有 ${a.missing} 条覆盖缺口。` : ""} ${esc(r.issues.join(" · "))} 不代表实际竞价可成交。</p>`)}
    ${sections.join("")}</div>`;
  report.series = series;
}

export async function experimentAction(el, go, config) {
  const action = el.dataset.do,
    id = el.dataset.id;
  if (action === "expSearch") {
    const q = "?q=" + encodeURIComponent($("#xSearch").value);
    const [d, h] = await Promise.all([api("research/materials" + q), api("experiments" + q)]);
    $("#xHits").innerHTML = hits(d.hits);
    $("#xHistory").innerHTML = links(h.items);
    return;
  }
  if (action === "expOpen") return preview(await api("experiments/" + id), config);
  if (["expDraft", "expAudit", "expFrom"].includes(action)) {
    const from = action === "expFrom",
      audit = action === "expAudit";
    const template = from ? "BREADTH_AB" : audit ? "SIGNAL_AUDIT" : $("#xTemplate").value || null;
    const body = {
      question: from
        ? "示例策略 × 市场广度 强档"
        : audit
          ? "信号覆盖审计"
          : $("#xQuestion").value,
      template,
      material_set_id: from ? report.spec.material_set_id : $("#xSet").value || null,
    };
    if (from) body.parent_task_id = report.task_id;
    else if (location.hash.split("/")[1]) body.parent_task_id = location.hash.split("/")[1];
    return preview(await api("experiments", body, key()), config);
  }
  if (action === "expRun") {
    const model = !!$("#xModel")?.checked;
    const budget = model
      ? {
          max_model_calls: Math.min(4, config.limits.max_model_calls),
          max_tokens: config.limits.max_tokens,
          max_cost_fen: config.limits.max_cost_fen,
        }
      : {};
    const job = await api(
      "experiments/" + card.id + "/runs",
      {
        confirmed_digest: card.spec_digest,
        engine: model ? "model" : "rule",
        share_aggregates: model,
        budget: { ...budget, max_supplements: Number($("#xRounds").value) },
      },
      el.dataset.key,
    );
    return go("task/" + job.id);
  }
  const r = report,
    base = "results/" + r.id;
  if (action === "expFork") {
    const text = $("#xFollow").value;
    if (/跳过|分歧/.test(text))
      return experimentAction({ dataset: { do: "expFirst" } }, go, config);
    const val = text.match(/(?:改成|改为|门槛|≥|>=|^)[ ]*(\d+(?:\.\d+)?)/);
    if (!val) return notify("请输入 市场广度 门槛，例如改成 60");
    return preview(
      await api(
        "experiments/" + r.version_id + "/versions",
        {
          expected_version: r.version,
          change: { field: "filter.threshold", value: val[1] },
          reason: text,
        },
        key(),
      ),
      config,
    );
  }
  if (action === "expCompare") {
    const list = (await api("experiments?family_id=" + r.family_id)).items.filter(
      (x) => x.result_id && x.result_id !== r.id,
    );
    return openPanel(
      "同系列版本",
      list
        .map((x) =>
          button("expCompareTo", x.question + " · v" + x.version, null, "historyRow", x.result_id),
        )
        .join("") || "尚无其他完成的版本。",
    );
  }
  if (action === "expCompareTo") {
    const data = await api(base + "/compare?other_result_id=" + id);
    return openPanel(
      data.comparable ? "同口径比较" : "口径不同，仅并列展示",
      table(
        ["版本", "相对基准净差", "B 最大回撤"],
        data.results.map((v) => [
          v.version_id.slice(0, 8),
          v.comparison?.delta_pp ?? "未知",
          pct(v.arms?.B.max_drawdown_pct),
        ]),
      ) +
        "<pre>" +
        esc(JSON.stringify(data.differences, null, 2)) +
        "</pre>",
    );
  }
  if (action === "expText")
    return openPanel("完整实验报告", "<pre>" + esc(r.report) + "</pre>", true);
  if (action === "expEvidence")
    return openPanel(
      "已核验的事实",
      "<pre>" + esc(JSON.stringify((await api("evidence/" + id)).content, null, 2)) + "</pre>",
      true,
    );
  if (action === "expDiff")
    return openPanel(
      "覆盖缺口",
      table(
        ["原因", "信号日", "入场日", "代码"],
        r.series.differences.map((x) => [x.reason, x.T, x.entry, x.code]),
      ),
      true,
    );
  if (action === "expSignal") {
    const [arm, signal] = id.split("|");
    const data = await api(
      base + "/ledger?arm=" + arm + "&signal_id=" + encodeURIComponent(signal),
    );
    return openPanel(
      "单笔复核 · 模拟来源",
      `<p>仅核验模拟成交，不写入个人交易记录。</p>` +
        table(
          ["日期", "事件", "数量", "金额", "费用", "现金变化"],
          data.events.map((x) => [
            x.session,
            actions[x.event],
            x.qty,
            amount(x.gross_fen),
            amount(x.fee_fen),
            amount(x.cash_delta_fen),
          ]),
        ) +
        "<pre>" +
        esc(JSON.stringify({ 信号: data.signals, 单笔核算: data.trade_review }, null, 2)) +
        "</pre>",
      true,
    );
  }
  if (action === "expFirst" || action === "expDay") {
    const day = action === "expFirst" ? r.comparison.first_divergence : $("#xDay").value;
    if (!day) return notify("没有可显示的分歧日");
    const books = await Promise.all(
      ["A", "B"].map((a) => api(base + "/ledger?arm=" + a + "&session=" + day)),
    );
    return openPanel(
      day + " · 模拟账户",
      books
        .map(
          (b) =>
            `<h3>账户 ${b.arm}　现金 ${amount(b.equity[0]?.cash_fen)} 元</h3>` +
            table(
              ["代码", "事件", "股数", "费 / 元", "复核"],
              b.events.map((x) => [
                x.code,
                actions[x.event] || esc(x.event),
                x.qty,
                amount(x.fee_fen),
                button("expSignal", "单笔", null, "", b.arm + "|" + x.signal_id),
              ]),
            ),
        )
        .join(""),
      true,
    );
  }
}
