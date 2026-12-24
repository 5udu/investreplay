"""在隔离目录登记公开开发资料，验证实验到子版本的浏览器链路。"""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from check import PYTHON, ROOT, server
from playwright.sync_api import expect, sync_playwright


def main() -> None:
    errors = []
    with TemporaryDirectory(dir=ROOT / ".tools") as tmp, sync_playwright() as pw:
        home = Path(tmp) / "runtime"
        env = {**os.environ, "RESEARCH_AGENT_HOME": str(home), "PYTHONPATH": str(ROOT / "src")}
        env.pop("RESEARCH_AGENT_CONFIG", None)
        for args in [["init"], ["research", "register", "--demo"]]:
            subprocess.run(
                [PYTHON, "-m", "research_agent", *args],
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
        with server(home, 23) as url:
            browser = pw.chromium.launch(channel="chromium")
            page = browser.new_page(viewport={"width": 1400, "height": 940})
            page.set_default_timeout(45000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on(
                "response",
                lambda r: (
                    print("HTTP", r.status, r.url, flush=True) if r.status >= 400 else None
                ),
            )

            def click(name: str) -> None:
                page.get_by_role("button", name=name, exact=True).first.click()

            page.goto(url + "#experiments")
            click("核查信号覆盖")
            click("确认运行")
            click("查看覆盖缺口")
            expect(page.locator("dialog tbody").first.locator("tr")).to_have_count(1)
            click("关闭")
            click("以此版本做对照")
            click("确认运行")
            expect(page.locator(".xp-chart")).to_be_visible(timeout=45000)
            expect(page.locator("#content")).to_contain_text("0.5945")
            page.screenshot(path=str(ROOT / ".tools/d21-desktop.png"))
            page.set_viewport_size({"width": 390, "height": 844})
            page.screenshot(path=str(ROOT / ".tools/d21-mobile.png"))
            assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
            page.set_viewport_size({"width": 1400, "height": 940})
            click("首个分歧日")
            click("单笔")
            expect(page.locator("dialog")).to_contain_text("模拟来源")
            click("关闭")
            with page.expect_download() as download:
                page.get_by_text("基准流水 ↓", exact=True).click()
            assert "signal_id" in download.value.path().read_text("utf-8-sig")
            with page.expect_download() as datafile:
                page.get_by_text("账户 Parquet ↓", exact=True).click()
            assert datafile.value.path().read_bytes()[:4] == b"PAR1"
            click("预览子实验")
            expect(page.locator("dialog")).to_contain_text("50 → 60")
            click("确认运行")
            expect(page.locator("h1")).to_contain_text("v2", timeout=45000)
            click("比较版本")
            page.locator('dialog [data-do="expCompareTo"]').first.click()
            expect(page.locator("dialog")).to_contain_text("同口径比较")
            assert not errors, errors
            browser.close()
    print("A50 browser PASS")


if __name__ == "__main__":
    main()
