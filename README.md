# InvestReplay · 可追溯的投研复盘 Agent

**回到决策当时，核对一条判断用了哪些证据，再重放改变规则后的每一笔交易。**

InvestReplay 是面向个人投研的本地工作台。用户可以追问预案为何失效、复核一笔交易的盈亏，或用同一份行情对照两条策略。Agent 负责查找报告、选择工具和定位证据，Python 程序负责时点校验、账户核算和结果验证。

`Python 3.12` · `FastAPI` · `LangGraph` · `Pydantic` · `SQLite` · `DuckDB` · `DeepSeek`

> **项目验证**　181 项自动化测试通过。使用 DeepSeek V4.1 Flash 运行 30 道合成投研任务，启用动态工具发现和提前停止的 Agent 通过 28 道。

[案例演示](#案例演示) · [工程设计](#工程设计) · [Agent 评测](#agent-评测) · [本地运行](#本地运行) · [English quick start](docs/quickstart.en.md)

## 案例演示

### 少选了两个信号，为什么买入次数没变？

给两个模拟账户各 10,000 元，使用相同的行情、费用和交易规则。唯一的区别是，B 只在前一交易日上涨家数占比达到 50% 时接受信号，A 只要求该数据可用。

![工作台中的双账户对照实验，可查看首次分歧、账户权益与逐日流水](docs/experiment.png)

| 合成数据回放 | A · 基准 | B · 增加广度门槛 |
|---|---:|---:|
| 入选信号 | 6 | 4 |
| 模拟买入 | 3 次 | 3 次 |
| 交易费用 | 44.33 元 | 44.88 元 |
| 期末权益 | 10,495.67 元 | 10,555.12 元 |

**答案藏在 1 月 6 日的持仓里。** 1 月 5 日市场广度为 25%。次日，A 以 10 元买入 900 股，B 保持空仓。1 月 7 日开盘时，A 仍持仓，无法参与新信号，B 却可以买入。两个账户最终都买了 3 次，期末权益相差 59.45 元。

这也是系统为每条策略独立维护现金、持仓和费用的原因。直接从 A 的成交清单中删掉被过滤的交易，就会漏掉 B 后来获得的买入机会。

[手算与模拟假设](docs/data.md#手算验证) · [账户重放代码](src/research_agent/experiments/ledger.py) · [独立账本核验](src/research_agent/tools/verify_experiment.py) · [手机布局](docs/mobile.png)

## 工程设计

### 如何避免用事后信息解释当时的决策？

一条报价在 10:00 发生，10:05 才发布。复盘 10:03 的决策时，这条报价必须排除。行情快照同时检查事件时间 `event_time` 和实际可见时间 `available_at`，在截止点内选择当时可见的版本。同一时点存在冲突报价时返回错误，可见时间未知的数据仅允许用于事后重建。

策略草稿预览和实际冻结共用时点检查，防止后来创建的指标版本进入历史实验。研究课题按版本保存假设、反证、结论和适用范围，历史判断单独呈现。

[行情快照](src/research_agent/tools/get_snapshot.py) · [策略输入校验](src/research_agent/application/strategy_research.py) · [跨时点回归测试](tests/integration/test_benchmark_integration.py)

### 如何让模型的回答可以复核？

以追问“刚才那份报告里，哪条条件失效了？”为例，一次研究会话按以下顺序执行。

| 步骤 | 系统行为 | 源码入口 |
|---|---|---|
| 确定研究对象 | 沿用会话中的结果 ID，按用户和截止时间检索。存在多个候选时可请求澄清 | [研究会话](src/research_agent/application/research_sessions.py) |
| 组装上下文 | 加载匹配的 Skill、授权工具和观察结果，区分核验事实、研究假设与推断 | [Context Builder](src/research_agent/agent/runtime/context.py) |
| 执行工具 | 模型返回结构化动作。工具目录检查权限和参数，业务服务读取核验结果 | [工具契约](src/research_agent/agent/tool_catalog.py) |
| 返回证据 | 模型选择已有事实的下标，程序校验下标并保留原始证据 ID，用户可从报告打开证据 | [Agent Loop](src/research_agent/agent/runtime/loop.py) |

### 中途超时或进程重启怎么办？

研究轮次通过 SQLite 租约领取。已提交的工具步骤保存动作与结果，重启后仅在动作一致时复用回执。模型请求发送前预留 Token 和费用，远端结果未知时保留预留并停止自动重发，降低重复计费风险。工作台可展开每一轮的工具输入、观察结果、引用、用量和停止原因。

[执行回执与恢复](src/research_agent/adapters/session_store.py) · [模型预算](src/research_agent/agent/providers/deepseek.py) · [研究工作台指南](docs/research-workbench.md)

## Agent 评测

**回答是否有据可查？执行过程中是否遵守了任务约束？** 每道题都定义初始状态、可见证据、允许的工具、关键操作和独立评分标准。评分器同时核对业务结果、引用、时点和调用轨迹。例如，模型即使算对了均值，重复执行已完成的报告定位操作也会导致该题失败。

### 30 道合成任务的实测结果

模型使用 DeepSeek V4.1 Flash，研究循环启用动态工具发现和提前停止。每题最多调用模型 4 次，Token 上限为 16,000，超时为 60 秒。

| 任务类型 | 典型任务 | 通过数 |
|---|---|---:|
| 金融数据统计 | 剔除缺报，计算等权涨幅均值 | 5/5 |
| 历史预案复盘 | 按报价顺序判断是否先触发再止损 | 5/5 |
| 交易复核与归因 | 区分滑点、交易费用和已实现盈亏 | 5/5 |
| 策略对照实验 | 计算最大回撤、信号保留率和收益差 | 5/5 |
| 多轮投研与检索 | 根据上轮问题定位历史报告，回答后续追问 | 3/5 |
| 异常与证据冲突 | 排除晚到更正，识别冲突报价，处理主来源故障 | 5/5 |
| **合计** | **任务成功率 93.3%** | **28/30** |

本次运行的数值准确率为 **95.8%**，引用完全匹配率为 **96.7%**。共调用模型 37 次，使用 21,415 Token，单题耗时中位数为 2.81 秒。

两道失败题都涉及多轮检索。一次在报告定位完成后再次请求同一工具，触发重复调用保护。另一次在工具请求被拒绝后算出了正确均值，但操作序列未通过校验。工作台可以展开逐步轨迹，区分计算错误和工具选择错误。

**评测范围**　这套题使用冻结的合成数据和隔离工具，多轮任务提供预置历史。题集也用于开发调试，尚无独立留出集。结果仅描述这次运行，不能据此推断开放式投研能力或实盘收益。动态工具发现在工作台中可通过 `[agent]` 下的 `dynamic_discovery` 开启，提前停止仅对显式声明可直接返回结果的工具生效。

[任务集](evaluation/datasets/v1/) · [执行器](evaluation/runner.py) · [评分器](evaluation/evaluator.py) · [指标口径与复核方法](docs/benchmark.md)

## 本地运行

准备 Python 3.12、[uv](https://docs.astral.sh/uv/getting-started/installation/) 和桌面浏览器。首次安装需要联网，之后可离线体验合成案例，无需 API Key。请在仓库根目录执行，首次演示使用独立的空运行目录。

```sh
uv sync --locked
uv run --no-sync research-agent init
uv run --no-sync research-agent research register --demo
uv run --no-sync research-agent serve
```

打开[本机工作台](http://127.0.0.1:8765/)，依次选择 **量化实验 → 预览实验 → 确认运行 → 首个分歧日**，查看 1 月 6 日和 7 日的流水。把门槛从 50 调到 60，派生新版本并比较结果。按 `Ctrl+C` 停止服务。

### 运行测试与评测

```sh
uv sync --locked --extra investigation
uv run --no-sync python -m pytest -q
uv run --no-sync python -m evaluation.cli
```

本次 Windows / Python 3.12 验证中，**181 项 pytest 测试通过**。另用 Chromium 验证了研究对话、评测面板、调用轨迹和窄屏布局。

默认评测使用规则响应验证执行流程。若要运行包含真实模型调用的完整评测，请先[配置本地密钥](docs/models.md)，再执行 `uv run --no-sync python -m evaluation.cli --live`。该命令会发送合成任务并产生模型费用。逐题回执、汇总和人工复审表默认写入 `var/evaluation/`，可在 **研究对话 → 评测历史与版本对照** 查看结果。

工作台面向单人本机使用，默认监听 `127.0.0.1`，外部模型默认关闭。启用 DeepSeek 后，研究对话按轮授权发送问题和工具观察。演示数据均为合成材料。

[开发与测试](docs/development.md) · [数据接入](docs/data.md) · [安全与隐私](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [来源与依赖](SOURCES.md) · [版本记录](CHANGELOG.md) · [Apache-2.0](LICENSE)
