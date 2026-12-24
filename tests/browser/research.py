"""验证研究对话、指标保存、课题记忆与窄屏工作台。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from check import ROOT, server
from playwright.sync_api import expect, sync_playwright


def main() -> None:
    """通过页面操作验收核心研究流程。"""
    errors = []
    temp = ROOT / ".tools"
    temp.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=temp) as folder, sync_playwright() as pw:
        with server(Path(folder) / "runtime", 23) as url:
            browser = pw.chromium.launch(channel="chromium")
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            page.on("pageerror", lambda error: errors.append(str(error)))
            summary = Path(folder) / "runtime/evaluation/20261224T031336264637Z"
            summary.mkdir(parents=True)
            (summary / "summary.json").write_text(
                json.dumps(
                    dict(
                        model="offline-rule",
                        version="a" * 64,
                        dataset="b" * 64,
                        summary={"fixed": {"n": 30, "task_success_rate": 0.9}},
                    )
                ),
                "utf8",
            )
            page.goto(url + "#research")
            page.get_by_text("评测历史与版本对照").click()
            expect(page.get_by_text("90.0%", exact=True)).to_be_visible()
            page.get_by_text("评测历史与版本对照").click()
            page.get_by_label("会话标题").fill("投研对话验证")
            page.get_by_role("button", name="新建会话", exact=True).click()
            page.get_by_label("研究问题").fill(
                "创建指标 偏热且接力弱：RHI-P 达到偏热线 且 收盘 STEI 低于 45"
            )
            page.get_by_role("button", name="发送", exact=True).click()
            page.get_by_role("button", name="确认保存第 1 版", exact=True).click()
            expect(page.get_by_role("status")).to_contain_text("已保存指标 偏热且接力弱")
            page.goto(url + "#topics")
            page.get_by_label("课题名称").fill("个人执行复核")
            page.get_by_label("待验证的判断").fill("热度升高时容易偏离事前计划")
            page.get_by_label("什么证据会推翻它").fill("新样本显示没有偏离差异")
            page.get_by_role("button", name="确认并建立课题", exact=True).click()
            page.get_by_role("button", name="从该课题发起对话", exact=True).click()
            page.get_by_label("研究问题").fill("这个课题的历史判断是什么？")
            page.get_by_role("button", name="发送", exact=True).click()
            expect(page.get_by_text("已找回关联课题。")).to_be_visible()
            page.get_by_text("执行轨迹与调用用量").last.click()
            expect(page.locator("[data-run-trace] pre").last).to_contain_text("context_digest")
            page.set_viewport_size({"width": 390, "height": 844})
            page.get_by_text("评测历史与版本对照").click()
            expect(page.get_by_text("90.0%", exact=True)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.goto(url + "#indicators")
            expect(page.get_by_role("heading", name="指标与策略", exact=True)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            browser.close()


if __name__ == "__main__":
    main()
