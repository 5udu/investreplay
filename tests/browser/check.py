"""用本地 Playwright 驱动真实 Chromium。与离线 pytest 独立运行。"""

import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
(ROOT / ".tools").mkdir(exist_ok=True)
PYTHON = os.environ.get("INVESTREPLAY_PYTHON", sys.executable)


@contextmanager
def server(home: Path, day: int):
    """用工程虚拟环境运行 API，浏览器测试无需把 Playwright 加入应用依赖。"""
    env = dict(os.environ)
    for k in ("RESEARCH_AGENT_CONFIG", "RESEARCH_AGENT_HOME", "DEEPSEEK_API_KEY"):
        env.pop(k, None)
    child = subprocess.Popen(
        [
            PYTHON,
            str(Path(__file__).with_name("server.py")),
            str(home),
            f"2026-12-{day}T17:00:00+08:00",
        ],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        port = int(child.stdout.readline())
        url = f"http://127.0.0.1:{port}"
        for _ in range(70):
            try:
                if child.poll() is not None:
                    raise RuntimeError("浏览器验证服务启动失败")
                with urlopen(url, timeout=1):
                    break
            except OSError:
                time.sleep(0.15)
        yield url
    finally:
        child.terminate()
        child.wait(timeout=10)


def main() -> None:
    """A03、A14 从新建到跨日重开，并验证事件断连与补发。"""
    errors = []
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        home = Path(tmp) / "test"
        browser = pw.chromium.launch(channel="chromium")

        def new_page():
            page = browser.new_page(viewport={"width": 1440, "height": 940})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(9000)
            return page

        page = new_page()

        def click(name):
            page.get_by_role("button", name=name, exact=True).first.click()

        def fill(name, value):
            page.locator(f'form [name="{name}"]').fill(value)

        with server(home, 21) as url:
            page.goto(url)
            expect(page.locator("#table tbody tr")).to_have_count(19)
            click("只看差异")
            expect(page.locator("#table tbody tr")).to_have_count(2)
            click("明细")
            expect(page.locator("dialog pre")).to_contain_text("计算明细")
            click("关闭")
            click("观察预案")
            click("新建观察卡")
            fill("topic", "合成研究")
            fill("thesis", "测试观察")
            fill("members", "SZ990001，原组，合成条件")
            fill("original_text", "<img src=x onerror=alert(1)>")
            click("添加条件")
            page.locator(".ruleRow input").nth(0).fill("SZ990001")
            page.locator(".ruleRow input").nth(1).fill("2")
            page.locator(".ruleRow input").nth(2).fill("2026-12-22T10:00")
            click("保存草稿")
            expect(page.locator("dialog img")).to_have_count(0)
            click("采纳预案")
            click("确认采纳")
            expect(page.locator("dialog .badge")).to_have_text("已采纳")
            click("修订")
            fill("thesis", "修订待确认")
            fill("reason", "测试并列比较")
            click("保存草稿")
            expect(page.locator("dialog .changed")).to_contain_text("修订待确认")
            page.close()
        with server(home, 22) as url:
            page = new_page()
            page.goto(url + "/#plans")
            expect(page.locator("tbody")).to_contain_text("v1")
            click("查看版本")
            click("v1")
            expect(page.locator("dialog .badge")).to_have_text("已采纳")
            click("关闭")
            click("导入示例预案")
            click("发起核对")
            click("提交研究")
            page.wait_for_url("**/#task/*")
            task = page.url.split("/")[-1]
            page.reload()
            expect(page.locator("#table tbody tr")).to_have_count(19, timeout=15000)
            click("查看证据")
            expect(page.locator("dialog pre")).to_contain_text("comparison")
            click("关闭")
            with page.expect_download() as saved:
                page.get_by_text("导出报告", exact=True).click()
            assert "0.315789%" in saved.value.path().read_text(encoding="utf8")
            result = page.evaluate(
                """task=>new Promise(resolve=>{
                const es=new EventSource('/v1/tasks/'+task+'/events?drop=1'), ids=[];
                const timer=setTimeout(()=>{es.close();resolve([])},10000);
                for(const type of ['stage','usage','progress','done']){
                  es.addEventListener(type,e=>{ids.push(+e.lastEventId);
                    if(type==='done'){clearTimeout(timer);es.close();resolve(ids)}});
                }
            })""",
                task,
            )
            assert len(result) > 4 and result == list(range(1, len(result) + 1)), result
            assert (home / "reconnected.txt").read_text() == "1"
            page.close()
            page = new_page()
            page.goto(url + "/#history")
            expect(page.locator(".historyRow")).to_have_count(1)
            page.locator(".historyRow").click()
            expect(page.locator("#table tbody tr")).to_have_count(19)
            page.set_viewport_size({"width": 390, "height": 850})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            print("A14 Chromium passed, resumed from 1, event count", len(result))
        browser.close()
        assert not errors, errors


if __name__ == "__main__":
    main()
