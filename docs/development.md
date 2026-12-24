# 开发与验证

## 从问题到证据

[CLI](../src/research_agent/bootstrap.py) 与 [本机 API](../src/research_agent/api) 接收问题和操作。应用层管理版本与确认，[工作流](../src/research_agent/workflows) 负责状态和恢复。主 Agent 在允许的工具和预算内补查。适配器从授权材料生成快照，领域逻辑执行核算，报告层引用结果。模型建议不能改写本地核算。实验要先登记材料、预览并确认草稿摘要，运行后保留版本，便于追踪变化。

## 命令

在源码仓库根目录用 Python 3.12 和 uv 执行。首次同步需联网，依赖按 uv.lock 从清华镜像和 PyPI 获取。检查网络和证书后重试失败的下载。基础环境会跳过需要可选依赖的测试，完整环境应全部执行。

```sh
uv sync --locked
uv run --no-sync ruff check
uv run --no-sync ruff format --check
uv run --no-sync python -m pytest -q -rs
uv sync --locked --extra investigation
uv run --no-sync python -m pytest -q
uv run --no-sync python -m evaluation.trade.check
uv run --no-sync python -m evaluation.trade.run
uv run --no-sync python -m evaluation.experiment.evaluate
```

评测使用合成输入和受控响应，可检查费用、引用、补查和时间范围。交易明细输出位于 `.tools/evaluation/`。模拟评测不能度量实际模型表现或人工节时。浏览器验收另装工具，使用临时运行目录和 Chromium。先关闭占用本机工作台端口的进程。

```sh
uv pip install playwright==1.60.0
uv run --no-sync python -m playwright install chromium
uv run --no-sync python tests/browser/check.py
uv run --no-sync python tests/browser/trades.py
uv run --no-sync python tests/browser/experiments.py
```

Linux 如需系统库可按 CI 使用 `install --with-deps chromium`。运行实验脚本后在 `.tools/` 查看桌面和窄屏截图，检查只含虚构材料后才能更新文档。

## 构建与检查

在独立 Git 仓库内检查已跟踪文件，先审核并暂存要进入候选的改动。脚本核对文件范围、常见凭据模式、文档内部链接、归档成员和内容。模式扫描仍需人工复核，特别是二进制图片与第三方授权。

```sh
python scripts/check_release.py
uv build
python scripts/check_release.py --dist dist
python scripts/test_wheel.py
```

## 故障与恢复

- 若数据库无法打开，请确认运行目录可写并使用本机短路径。Windows 上测试目录层级过深时也可把 TEMP 和 TMP 指到短的本机目录。不要用已有研究库试跑。
- 缺少实验材料时先核对 `RESEARCH_AGENT_HOME`，再执行 `research-agent research register --demo`。服务和 CLI 须使用相同运行目录。
- 模型未运行时检查[配置和授权](models.md)。仅在确认调用状态和剩余额度后重试。
- 备份前暂停写入，执行 `uv run --no-sync research-agent backup` 并保管返回的备份。用 `uv run --no-sync research-agent restore --help` 查看参数，恢复到新的空目录并核验后再切换运行路径。
