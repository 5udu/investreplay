# InvestReplay

InvestReplay lets you revisit the information available at decision time, review an execution and compare two simulated accounts. The interface and detailed guides are currently in Chinese. The examples are fictional.

From a source checkout with Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/), run the following.

```sh
uv sync --locked --extra investigation
uv run --no-sync research-agent init
uv run --no-sync research-agent research register --demo
uv run --no-sync research-agent serve
```

Open [the local workspace](http://127.0.0.1:8765/). Choose **量化实验** (experiments), **预览实验** (preview), then **确认运行** (run). The two synthetic accounts end at CNY 10,495.67 and CNY 10,555.12. Open **首个分歧日** to inspect their first divergence. [Screenshot](experiment.png)

No key is needed for the local walkthrough. Live features use your own DeepSeek API key and budget. Set `DEEPSEEK_API_KEY` on the server, copy [the model profile](../config/deepseek.example.toml) outside version control, review the estimated rates and limits, set `RESEARCH_AGENT_CONFIG` to its absolute path and restart. Opt in per task. [Model and privacy details](models.md)

This is a local single-user research tool. Do not expose its HTTP port to a network. Back up your data before upgrading. The application does not submit orders. Simulation outputs are not investment advice or evidence of future performance.

[Contributing](../CONTRIBUTING.md) · [License](../LICENSE)
