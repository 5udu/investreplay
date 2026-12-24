# 使用自己的 DeepSeek API Key

通过 [DeepSeek 开放平台](https://platform.deepseek.com/api_keys) 创建自己的 API Key，并确认[官方模型与计费说明](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。供应商直接向该账户计费。当前实现只提供 DeepSeek 适配，另有 off 和 mock。模拟调用的通过率不代表真实模型质量。默认配置的调用、费用和 Token 上限均为 0。

## 配置

1. 在源码目录运行 `uv sync --locked --extra investigation`。安装包用户应安装同名可选依赖。
2. 在运行服务的进程环境中设置 `DEEPSEEK_API_KEY`。源码环境也可复制 `.env.example` 为 `.env`，只在本机编辑。环境变量优先。安装包模式仅使用环境变量。请勿把密钥放入浏览器、代码、截图、命令行参数或问题描述。
3. 复制并检查 [模型配置](../config/deepseek.example.toml)。以下以 PowerShell 为例。命令假设你已提供本机密钥，并在关闭原进程后启动。

```powershell
Copy-Item config/deepseek.example.toml config/local.toml
$env:RESEARCH_AGENT_CONFIG = (Resolve-Path config/local.toml).Path
uv run --no-sync research-agent serve
```

4. 在工作台检查供应商及本次授权选项，只有希望发送匿名汇总时才勾选。只配置密钥不会自动开启模型。退回离线模式时停止服务，执行 `Remove-Item Env:RESEARCH_AGENT_CONFIG` 并重新启动。

## 哪些内容会离开本机

新版「研究对话」有独立的外发确认。勾选后，本轮原始问题、方法提示、工具声明、选定对象和已读取的摘要会交给 DeepSeek 选择下一步。摘要可能包含旧报告的问题、课题判断或交易核验数值。请只在可以向供应商披露这些内容时使用。旧工作流仍使用原有的匿名汇总授权。

原预案核对、交易复核和固定模板实验只外发各流程所需的方法指令、受控关键词、可选动作名、核验汇总或补查摘要。匿名汇总仍可能具有敏感性。涉及保密材料时请使用离线模式。

示例配置按每任务至多 4 次、16,000 Token、估算 100 分设置。费率是用于预留的演示值，实际费用看供应商账单。确认当前模型、定价和额度后再启用。模型 ID 与固定服务地址见[适配器](../src/research_agent/agent/model.py)。缺凭据、预算不足、模型不可用、引用错误等情况下核对状态与已完成事实。未触发或被拒绝的建议不能作为模型成功。调用结果未知时先查账，避免重复计费。

`agent-demo` 默认仅跑离线与模拟。不要在 CI 使用 `agent-demo --live`。该显式参数会以独立的演示预算发起真实请求，每次执行都可能付费，不沿用日常零额度。

[回到快速开始](../README.md)
