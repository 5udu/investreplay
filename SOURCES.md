# 材料、依赖与授权范围

[Apache License 2.0](LICENSE) 适用于本仓库有权授权的项目源码、文档、自制合成示例与测试材料。界面截图由本项目在合成输入下生成。项目没有随附真实行情库、券商账单、第三方模型权重或 API 服务使用权。

| 路径 | 来源及用途 |
|---|---|
| examples | 手工构造价格、日历、参考广度、逐股变化及信号，用于核算教学 |
| tests/fixtures | 虚构预案、成交回放和独立预期，用于回归测试 |
| evaluation | 合成案例、评测标签和空白计时表。计时表不代表用户实测 |
| methods | 项目内的方法约束与核验规则 |
| docs 下的截图 | 使用仓内示例在本机浏览器生成 |

依赖由用户安装，分别遵循各自许可证。直接依赖、可选依赖、开发工具见 [pyproject.toml](pyproject.toml)，具体版本、下载源和摘要见 [uv.lock](uv.lock)。FastAPI、Uvicorn、HTTPX 与 Pydantic 用于服务和输入契约，LangGraph、SQLite 检查点、aiosqlite 与可选 LangChain 用于流程和补查，DuckDB、NumPy 与 pandas 用于数据处理。构建使用 Hatchling，测试和质量检查使用 pytest、Ruff 与独立安装的 Playwright Chromium。

部署前请核对所用发行包内的许可证和声明。若自行分发已安装环境、浏览器或额外数据，请另行核对相应再分发条件。用户提供的数据、模型服务及第三方商标不由本项目转授。
