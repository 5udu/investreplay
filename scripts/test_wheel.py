"""仅安装锁定依赖与 wheel，在源码目录之外复核三条合成路径。"""

import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """安装到一次性环境并通过实际 CLI 检查运行资源。"""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("RESEARCH_AGENT_", "DEEPSEEK_", "PYTHONPATH", "VIRTUAL_ENV"))
    }
    (wheel,) = (ROOT / "dist").glob("research_agent-*.whl")
    with TemporaryDirectory() as folder:
        work = Path(folder)
        venv = work / "venv"
        env.update(UV_PROJECT_ENVIRONMENT=str(venv), RESEARCH_AGENT_HOME=str(work / "data"))
        subprocess.run(
            ["uv", "sync", "--locked", "--no-install-project", "--no-dev"],
            cwd=ROOT,
            check=True,
            env=env,
        )
        bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
        ext = ".exe" if os.name == "nt" else ""
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(bin_dir / ("python" + ext)),
                "--no-deps",
                str(wheel),
            ],
            cwd=work,
            env=env,
            check=True,
        )

        def cli(*args: str, body: dict | None = None) -> dict:
            output = subprocess.check_output(
                [str(bin_dir / ("research-agent" + ext)), *args],
                input=json.dumps(body).encode(),
                env=env,
                cwd=work,
            )
            return json.loads(output)

        cli("init")
        skill = subprocess.check_output(
            [
                str(bin_dir / ("python" + ext)),
                "-c",
                "from research_agent.agent.skill_loader import select_skill; "
                "print(select_skill('只看触发').name)",
            ],
            env=env,
            cwd=work,
        )
        if skill.strip() != b"plan-review":
            raise ValueError("安装包无法加载研究技能")
        cli("review-a01")
        cli("trade", "preview", body={"source_id": "radar_1450"})
        cli("research", "register", "--demo")
        draft = cli(
            "experiment",
            "draft",
            body={"question": "市场广度过滤策略", "template": "BREADTH_AB"},
        )
        result = cli("experiment", "run", draft["id"], draft["spec_digest"])
        if (
            result["status"] != "COMPLETED"
            or result["usage"]["model_calls"]
            or not all(x in result["report"] for x in ("10,495.67", "10,555.12"))
        ):
            raise ValueError("安装包离线实验不符合预期")
        print("Installed wheel OK")


if __name__ == "__main__":
    main()
