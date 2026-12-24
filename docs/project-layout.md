# InvestReplay 重构后的项目目录

目录基线 v0.2 · 兼容当前 0.3.0

保留 `src/research_agent` Python 包和模块化单体。新主 Agent 放在 `agent/runtime/`，现有业务工作流、金融计算、API 和工作台沿用当前目录。新增功能到对应开发阶段时再创建目录。

## 1. 仓库根目录

```text
investreplay/
├── src/research_agent/           # 应用、计算和随包发布的 Web 页面
├── skills/                       # P1 · 主 Agent 的研究方法
│   ├── catalog.toml              # 技能版本、摘要、工具声明
│   ├── plan-review/SKILL.md
│   ├── indicator-research/SKILL.md
│   └── trade-attribution/SKILL.md
├── methods/                      # 现有工作流使用的版本化方法卡
├── migrations/                   # SQLite 迁移，保留 001–010，增量追加
├── config/                       # 默认配置和示例配置
├── examples/                     # 可发布的合成样例
├── tests/                        # 单元、集成、端到端和浏览器测试
├── evaluation/                   # Agent 任务质量、证据和基线对照评测
│   └── research/                 # P1 · 新主 Agent 的评测任务
├── scripts/                      # 构建、安装包和发布检查
├── docs/                         # 工程说明和部署文档
├── outputs/                      # 本地讨论稿与分析产物
├── var/                          # 默认本地运行目录，可通过环境变量指定
├── pyproject.toml
└── uv.lock
```

`var/` 沿用现有运行目录规则，存放数据库、检查点、快照和生成结果。`outputs/` 用于本地研究产物，`examples/` 与测试夹具只放合成或可公开分发的数据。个人 RHI、STEI、V4 材料从授权目录导入运行库，源码中维护格式、算法和可公开样例。

## 2. Python 包

树中未列出的现有文件仍按原路径保留。阶段号表示对应新增模块所属的开发阶段。

```text
src/research_agent/
├── bootstrap.py                  # CLI 入口与启动装配
├── settings.py                   # 配置与运行路径
├── storage.py / backup.py        # 数据库、迁移、备份与恢复
│
├── agent/
│   ├── runtime/                  # P1 · 模型决策、工具反馈、上下文与预算
│   ├── providers/                # P1 · 模型协议、模拟响应、实际调用适配
│   ├── tool_catalog.py           # P1 · 模型可见工具定义、参数及返回校验
│   ├── research_tools.py         # P1 · 工具绑定到投研服务
│   ├── skill_loader.py           # P1 · 技能发现、按需加载与版本锁定
│   └── router.py 等现有文件      # 原预案、交易、实验入口继续使用
│
├── application/
│   ├── research_sessions.py      # P1 · 会话、轮次、授权、登记与恢复
│   ├── evidence.py               # P1 · 统一证据查询、时点和可见范围
│   ├── topics.py                 # P2 · 课题、判断版本、观察、用户确认
│   ├── work_items.py             # P2 · 持久工作项、等待关系与重领
│   ├── indicators.py             # P3 · 指标登记、试算、版本与查询
│   ├── behavior.py               # P4 · 判断、执行与结果的对照
│   ├── followups.py              # P4 · 跟踪规则、到期与数据到齐
│   ├── strategy_research.py      # P5 · 策略草稿、实验提交和结果比较
│   └── dispatch.py 等现有服务    # 原业务入口与新工作项的增量接入
│
├── domain/
│   ├── topics.py                 # P2 · 判断、观察和结算的业务契约
│   ├── indicators.py             # P3 · 指标定义、频率、单位、时间约束
│   ├── strategies.py             # P5 · 策略及实验规格
│   └── plans.py、trades.py 等     # 现有业务契约
│
├── workflows/
│   ├── review.py                 # 现有预案核对
│   ├── trade.py                  # 现有交易复核
│   ├── experiment.py             # 现有固定模板实验
│   ├── followup.py               # P4 · 已确认课题的到期核对
│   └── strategy_experiment.py    # P5 · 冻结输入、执行对照、核验和发布
│
├── tools/                        # 现有行情快照、分组、核算和独立核验函数
├── experiments/                  # 现有固定模板的量化实现，保留原路径
├── indicators/                   # P3 · 受控表达式、计算算子、RHI 与 STEI
├── strategies/                   # P5 · 策略计算、账户模拟与研究诊断
│
├── adapters/
│   ├── session_store.py          # P1 · 会话、运行事件和回执持久化
│   ├── topic_store.py            # P2 · 课题、判断、观察与证据关联存取
│   ├── indicator_sources.py      # P3 · 指标材料导入、格式映射与来源时点
│   └── records.py 等现有适配器    # SQLite、行情、成交和研究材料接入
│
├── api/
│   ├── research.py               # P1 · 新会话和研究 API，后续增加课题 API
│   ├── events.py                 # 事件流，增量支持研究会话
│   └── mcp.py                    # P5 · 可选只读工具入口
├── web/
│   ├── research.js               # P1 · 研究对话、工具进度与证据跳转
│   ├── topics.js                 # P2 · 课题列表与跨日时间线
│   └── app.js 等现有页面         # 当前工作台
└── reports/                      # 已核验事实的呈现与导出
```

## 3. 模块之间怎么连接

```text
Web / CLI / MCP
    → application/              执行用户请求、校验归属、保存业务状态
        → agent/runtime/        处理需要模型参与的研究轮次
        → workflows/            执行需冻结、恢复与复核的业务任务
        → adapters/             读写记录与证据

agent/runtime/ → 注册的工具回调 → application/ 的具体领域服务
workflows/     → tools/、indicators/、strategies/ → 计算结果和核验证据
```

API 或 CLI 启动时装配运行器和工具。运行器使用注入的工具协议。工具绑定层调用证据、课题、交易、实验等具体服务，避免循环调用会话服务。业务工作流提交回执后，由调度器恢复等待中的研究轮次。指标、策略计算使用明确的输入与参数，API、模型调用和持久化在外层处理。

| 容易混淆的位置 | 放置规则 | 示例 |
|---|---|---|
| `skills/` 与 `workflows/` | 技能给模型研究方法。流程代码保证执行顺序与校验 | 技能建议比较样本与反例。实验流程冻结材料、独立核算和发布 |
| `tools/` 与 `agent/research_tools.py` | 现有工具实现领域操作。Agent 工具绑定负责把模型参数交给应用服务 | `tools/compare_groups.py` 计算两组差异。Agent 走受控查询与证据引用 |
| `domain/indicators.py`、`indicators/` 与 `application/indicators.py` | 分别负责规格、计算与业务用例 | 定义 RHI-P 的可见性字段、计算组合条件、登记新版本 |
| `agent/runtime/` 与 `application/dispatch.py` | 前者推进一次研究轮次，后者按工作项调度与恢复 | 查完证据后模型决定是否试算。晚上数据到齐后调度器提交核对 |
| `application/topics.py` 与 `adapters/topic_store.py` | 前者定义谁能确认、如何修订。后者实现持久化 | 用户采纳判断后追加版本，历史回放按生效时点查询 |

## 4. 实施时的目录变更

| 阶段 | 首次落地 | 兼容检查 |
|---|---|---|
| P0 | 使用现有目录建立测试与发布基线 | 核对 `010` 迁移、旧实验摘要与构建产物 |
| P1 | 开始使用 `agent/runtime/`、`agent/providers/`、`skills/`、证据和会话入口 | 原 API 和方法卡继续可用。将 `skills/` 纳入 sdist、wheel 和发布检查白名单，测试可从已安装的包加载技能 |
| P2 | 加课题、持久工作项与时间线 | 新状态由增量迁移加入，与既有任务通过 ID 关联。测试中断、恢复和重复领取 |
| P3 | 加指标规格、计算包及数据适配 | RHI-P、RHI-C 与不同 STEI 时点能各自查询。新增代码位于 `indicators/` |
| P4 | 加行为核对与跟踪流程 | 调度使用同一工作项机制，复用个人交易及预案的既有接口 |
| P5 | 加 `strategies/`、策略实验流程与可选 `api/mcp.py` | 验证新旧实验和相同证据引用。外部宿主通过只读适配层接入 |

旧实验的实现摘要包含 `experiments/*.py`、`tools/run_experiment.py`、`tools/verify_experiment.py` 和 `uv.lock`。重构时保留这些文件的兼容边界，将新指标和策略算法放在各自目录。旧运行库通过它对应的版本导出，导入当前主线时保留来源与计算口径。

相关现有实现见[实验摘要](../src/research_agent/domain/experiments.py)、[打包清单](../pyproject.toml)、[发布检查](../scripts/check_release.py)和[开发与验证](development.md)。
