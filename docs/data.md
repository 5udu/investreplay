# 数据接入和手算

## 量化实验

把 [examples](../examples) 的五个文件复制到仓库外的独立目录，保留文件名和表头。日期统一为 YYYY-MM-DD，编码 UTF-8，证券代码保留前导零。将 `RESEARCH_AGENT_HOME` 设置为一个空目录的绝对路径并执行初始化。配置、CSV 和其他输入文件放在该目录之外。再执行 `uv run --no-sync research-agent research register --root <数据目录绝对路径>`。预览时检查日期、材料和缺失情况，修改文件后重新登记并新建草稿。基准和过滤账户从相同现金起算，不能把一边的成交列表直接裁剪成另一边。

| 文件 | 内容和单位 |
|---|---|
| [calendar.json](../examples/calendar.json) | 升序且不重复的交易日数组，决定下一交易日。 |
| [observations.csv](../examples/observations.csv) | date、code、change_pct。每日每标的最多一行，1 表示涨 1%，空值不参与分母，零参与分母。 |
| [daily.csv](../examples/daily.csv) | date、breadth。窗口内每日一行，参考广度为百分数，只用来核验逐股复算。 |
| [signals.csv](../examples/signals.csv) | date 是形成信号的交易日，entry_date 必须紧邻其后，code 为六位数。每个入场日至多一个预先指定的信号。 |
| [bars.json](../examples/bars.json) | 代码 → 日期 → open、close，价格为正整数分。halt 表示停牌，blocked 表示退出受阻。缺价不能推断成交。 |

广度为正变动家数除以有值家数再乘 100。以未舍入值按 25、50 分档。全部缺报的 1 月 9 日不入 A、B 两组。入场门槛独立于分档。按月等数量随机保留信号，重复 500 组作为对照。样本极小，随机组可能重复，不构成样本外验证。

## 手算验证

每笔按成交额计算佣金 0.025%（至少 5 元）和过户费 0.001%，卖出另计 0.05%，各项分别四舍五入到分。以竞价前持仓判断能否开仓，按 100 股一手买入。买入后的下一交易日收盘退出，受阻顺延至后续开盘，窗口末仍持有时单列估值。详见[模拟账本](../src/research_agent/experiments/ledger.py)。

1. 1 月 5 日有 1 家上涨、4 家有效，广度 25%。1 月 6 日 A 以 10 元买 900 股，买费 5.09 元，现金余 994.91 元。B 因门槛 50% 留在场外。
2. 1 月 7 日 A 开盘前仍持仓，错过新信号。收盘以 9.50 元退出，卖费为 5 + 0.09 + 4.28 = 9.37 元，现金回到 9,535.54 元。B 当天可参与新信号。
3. 完整窗口 A 毛收益 540 元，扣 44.33 元费用后权益 10,495.67 元。B 毛收益 600 元，扣 44.88 元后权益 10,555.12 元。对照[独立预期](../evaluation/experiment/labels.json)与工作台流水时，区分全期参考账户 FULL 和实际比较的 A、B。

## 交易复核与预案

[虚构回放](../tests/fixtures/replay/input.json)使用 REPLAY 类型。300 股以 10 元买入，标记价 10.10 元，已发生费用 5 元，未实现盈亏为 25 元。不把回放当作个人成交。预案核对使用[合成样本](../tests/fixtures/a01_inputs.json)，可执行 `uv run --no-sync research-agent review-a01` 检查分组统计。

导入自己的交易时，从 [默认配置](../config/defaults.toml) 复制一份到仓库外，添加下段并把 `RESEARCH_AGENT_CONFIG` 指向该文件的绝对路径，重启进程。

```toml
[trade]
csv = 'D:/local-data/fills.csv'
source_kind = "PAPER"
```

CSV 表头顺序如下。相同 source_key 只能对应一个标的。时间包含时区偏移，数量为股，价格为元，金额、费用为整数分。未知费用留空。仅在具备真实成交凭据时使用 REAL。事件和版本约束见[交易契约](../src/research_agent/domain/trades.py)。

```csv
source_key,event_key,symbol,event_type,side,occurred_at,available_at,qty,price,amount_fen,fee_fen,order_key
paper01,fill01,SH990088,FILL,BUY,2026-01-06T10:00:00+08:00,2026-01-06T10:00:00+08:00,300,10.00,300000,500,
```

PowerShell 中执行预览。检查结果后再决定是否登记。

```powershell
'{"source_id":"trade_csv","source_key":"paper01"}' | uv run --no-sync research-agent trade preview
```

不要向仓库提交自己的记录或行情。请自行确认数据许可、复权、停牌和可见时间。示例不会替你校验供应商的历史修订或幸存者偏差。
