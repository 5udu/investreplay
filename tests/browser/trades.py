"""隔离工作台的交易登记、复核、刷新、导出与跨日重开。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from check import ROOT, server
from playwright.sync_api import expect, sync_playwright


def main() -> None:
    """使用真实浏览器操作本地 API，验证两条交易链路。"""
    errors = []
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        home = Path(tmp) / "trade"
        browser = pw.chromium.launch(channel="chromium")
        page = browser.new_page(viewport={"width": 1440, "height": 930})
        page.set_default_timeout(10000)
        page.on("pageerror", lambda e: errors.append(str(e)))

        def click(name):
            page.get_by_role("button", name=name, exact=True).first.click()

        with server(home, 22) as url:
            page.goto(url + "/#trades")
            click("预览回放")
            click("确认登记")
            click("开始复核")
            expect(page.get_by_text("25.00", exact=True).first).to_be_visible()
            path = page.url.split("#")[1]
            page.reload()
            expect(page.get_by_text("25.00", exact=True).first).to_be_visible()
            page.screenshot(path=str(ROOT / ".tools/d14-trade.png"), full_page=True)
            page.locator('[data-do="trEvidence"]').first.click()
            expect(page.locator(".tradeJson")).to_be_visible()
            click("关闭")
            with page.expect_download() as download:
                page.get_by_text("导出报告", exact=True).click()
            assert "25.00 元" in download.value.path().read_text(encoding="utf8")
            click("继续追问")
            page.locator("#trNext select").select_option("cash")
            click("提交追问")
            expect(page.get_by_text("假设不参与，新增交易损益", exact=False)).to_be_visible()
            click("生成观察草稿")
            page.locator('#card [name="thesis"]').fill("测试观察")
            page.locator('#card [name="original_text"]').fill("等待确认")
            click("保存草稿")
            expect(page.get_by_text("草稿", exact=True).first).to_be_visible()
            page.keyboard.press("Escape")
            click("交易复核")
            # 用同一服务建立两个事前候选，验证目标选择和页面刷新。
            for i in range(2):
                plan = dict(
                    trade_date="2026-12-22",
                    topic=f"候选计划 {i}",
                    thesis="观察名单",
                    observe_window="当日",
                    original_text="当时的原件",
                    members=[dict(symbol="SZ990001", group_key="A", inclusion_reason="合成")],
                )
                draft = page.request.post(
                    url + "/v1/plans", data=plan, headers={"Idempotency-Key": f"plan-{i}"}
                )
                assert draft.ok, draft.text()
                pid = draft.json()["plan_id"]
                adopted = page.request.post(
                    url + f"/v1/plans/{pid}/actions",
                    data={"expected_version": 1, "target_version": 1, "action": "ADOPT"},
                    headers={"Idempotency-Key": f"adopt-{i}"},
                )
                assert adopted.ok, adopted.text()
            click("手录交易")
            page.locator('#trManual [name="intent_at"]').fill("2026-12-22T17:00")
            page.locator('#trManual [name="symbol"]').fill("SZ990001")
            page.locator('#trManual [name="qty"]').fill("100")
            page.locator('#trManual [name="price"]').fill("12.30")
            click("预览交易")
            click("确认登记")
            click("开始复核")
            expect(page.get_by_text("请选择当时的预案")).to_be_visible()
            page.reload()
            page.locator('[data-do="choose"]').filter(has_text="候选计划 1").click()
            expect(page.get_by_text("手录自述", exact=False)).to_be_visible()
            expect(page.get_by_text("已选择", exact=True)).to_be_visible()
        with server(home, 23) as url:
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url + "/#" + path)
            expect(page.get_by_text("25.00", exact=True).first).to_be_visible()
            page.screenshot(path=str(ROOT / ".tools/d14-mobile.png"), full_page=True)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()
    assert not errors, errors
    print("trade browser OK")


if __name__ == "__main__":
    main()
