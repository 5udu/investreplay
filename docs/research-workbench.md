# 新版研究工作台

[目录结构](project-layout.md) · [旧业务数据格式](data.md) · [模型与授权](models.md)

## 研究对话

按首页示例建立过一份核对、交易或实验结果后，打开「研究对话」。新建会话并选择报告，输入「只看触发」「为什么后来失效」或「改成 11:00，再比较与收盘的差异」。可以点开每条事实的原始证据。盘中重核只使用截止时间前能看到的原始数据。

默认在本地运行，支持常见报告追问、已关联课题检索和简单组合指标草稿。已有多个候选时可手选报告。启用模型且为本次问题授予外发权限后，由模型根据工具反馈选择下一步。浏览器断开后仍能回来查看研究结果。持久回执用于恢复已提交步骤。

## 长期课题

在「长期课题」保存一条可以证伪的判断，填写什么证据会推翻它。随后可建立新会话、修订判断、关联已有核验报告。用户确认的版本按原时点保存。

已在配置中维护 `[sources].sessions` 的使用者可以选择一个固定指标版本并启用交易日跟踪。系统在评价窗口结束后按规则核对，时间线标记指标样本未知、等待交易证据或已观察。只有明确关联的交易记录才参与行为核对。守约与亏损、偏离与盈利分别展示。跟踪可暂停，迟到证据再次核对时保留原修订。服务需处于运行状态，关闭期间到期的窗口可在重启后补查。

## 指标、数据与策略

可以在研究对话输入「创建指标 偏热且接力弱：RHI-P 达到偏热线 且 收盘 STEI 低于 45」，也可在「指标与策略」输入公式并试算。当前表达式支持同一交易日的比较、常数，以及一组「且」或「或」条件。RHI-P、RHI-C、暂估偏热线和三个 STEI 时点独立登记。必需输入缺失就保留未知。

导入本机已有文件时使用以下命令。将文件名换成实际路径，程序读取内容并写入当前运行库。

```powershell
uv run --no-sync research-agent indicator-import .\rhi_provisional_history.csv --format rhi-archive
uv run --no-sync research-agent indicator-import .\stei_daily.csv --format stei-close
uv run --no-sync research-agent indicator-import .\observations.csv --format normalized
```

规范化 CSV 表头为 `feature,session_date,value,source,visibility,available_at`。分数使用 0–100。日期使用 `YYYY-MM-DD`，可见时间使用带时区的 ISO 8601。经来源凭证核实后使用 `VERIFIED`，无法核实的历史结果标为 `RECONSTRUCTED`。RHI 对账快照的 `confirmed_at` 可能被重写，旧归档中的确认值和没有时点证明的 STEI 分数导入为历史重建。它们可以用于显式的历史试算。

策略对照从现有「量化实验」已登记的材料集中取信号和报价。选择一个指标版本和日期区间，冻结草稿后确认运行。基准和变体在同一有时点依据的信号范围内，从相同初始资金分别模拟。报告展示覆盖、费用、回撤、首个分歧、随机对照和分月贡献。修改条件后可派生新实验，若窗口或样本改变，比较页会标明不可直接计算收益差。该路径使用归档信号和示例成交规则。

## 可选的 MCP 客户端

为外部客户端选择一个明确授权的独立运行库。在 DSH、Hermes 或其他 MCP 客户端中添加本地 stdio 进程，配置启动命令及环境变量。示例中的路径按本机安装位置填写。

```json
{
  "command": "research-agent",
  "args": ["mcp-readonly"],
  "env": {"RESEARCH_AGENT_HOME": "D:/local-data/investreplay-demo"}
}
```

该进程提供 `search_results` 和 `read_result` 两项只读能力。策略登记、账户与写入规则由本机工作台管理。传输及初始化见 [MCP stdio 规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)。
