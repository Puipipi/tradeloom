"""Headless browser regression for the evidence review controls using scoped HTTP fixtures."""
from argparse import ArgumentParser
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
SOURCE = "1" * 32
OTHER = "2" * 32
COMPANY = "3" * 32
CONTACT = "4" * 32
ORDER = "5" * 32
MARK = "6" * 32
OBS = "7" * 32


def exercise(page):
    lines = ["小王：可选甲或乙。", "林：💬本单选乙。"]
    def turn(line, quote, speaker):
        start = lines[line-1].index(quote)
        return dict(source_id=SOURCE, line=line, start=start, end=start+len(quote), quote=quote, speaker=speaker)
    mark = dict(id=MARK, meaning="买方选择", scope="order_only", role="buyer",
                evidence=turn(2, "本单选乙", "林"), related=[turn(1, "可选甲或乙", "小王")],
                details={"choice":"乙","resolved":True}, decision_maker="", uncertainty="",
                order_reference="SO-X", order_id=ORDER)
    state = dict(orders=[dict(id=ORDER,reference="SO-X",occurred_on="2026-10-01",erpnext={})],
                 sources=[dict(id=SOURCE,display_name="本次.txt",line_count=2),dict(id=OTHER,display_name="另一聊天.txt",line_count=1)],
                 contacts=[dict(id=CONTACT,name="林",reference="采购")],tasks=[],observations=[])
    citation = dict(source_id=SOURCE,start=2,end=2,role="buyer",speaker="林",contact_id=CONTACT,order_id=ORDER,date="")
    row = dict(id=OBS,kind="explicit",source_id=SOURCE,mark_ids=[MARK],marks=[mark],status="pending",
               aspect="选项",statement="选乙",sentiment="neutral",recommendation="",uncertainty="",due_on="",
               outstanding=False,citations=[citation])
    review_payloads, requests, errors = [], [], []
    page.on("pageerror",lambda error: errors.append(str(error)))
    def respond(route):
        req = route.request
        parsed = urlsplit(req.url)
        path = parsed.path
        if path == "/customers/" + COMPANY:
            template = (ROOT/"workbench/templates/workbench/customer_profile.html").read_text("utf-8")
            template = template.replace("{{ customer.id }}",COMPANY).replace("{{ customer.display_name }}","合成客户")
            route.fulfill(content_type="text/html; charset=utf-8",body=template+'<script src="/customer-profile.js"></script>')
            return
        if path == "/customer-profile.js":
            route.fulfill(content_type="text/javascript",path=ROOT/"workbench/static/workbench/customer-profile.js")
            return
        base = "/api/customers/" + COMPANY + "/profile"
        assert path.startswith(base),path
        suffix = path[len(base):]
        requests.append(suffix)
        if suffix == "":
            result = state
        elif suffix.endswith("/marks"):
            items = [mark] if SOURCE in suffix else []
            result = dict(items=items,next_offset=None,offset=0,total=len(items))
        elif suffix.endswith("/excerpt"):
            n = int(parse_qs(parsed.query)["start"][0]); result = [dict(line=n,text=lines[n-1])]
        elif suffix.endswith("/marks/" + MARK + "/propose"):
            state["observations"] = [row]
            result = row
        elif suffix == "/observations/" + OBS:
            body = req.post_data_json; review_payloads.append(body)
            row.update(body)
            result = row
        else:
            raise AssertionError(suffix)
        route.fulfill(json=result)
    page.route("http://test.invalid/**",respond)
    page.goto("http://test.invalid/customers/" + COMPANY)
    page.locator("#profile-marks summary").click()
    card = page.locator("#profile-mark-list [data-mark]")
    expect(card).to_contain_text("小王")
    expect(card).to_contain_text("本单选乙")
    expect(card).to_contain_text("仅限本单")
    expect(card).to_contain_text("SO-X")
    card.get_by_role("button",name="查看第 2 行").click()
    expect(page.locator("#profile-lines mark")).to_have_text("本单选乙")
    page.get_by_role("button",name="关闭").click()
    card.get_by_role("button",name="生成待复核观察").click()
    obs = page.locator("#profile-observation-" + OBS)
    expect(obs).to_contain_text("待核对")
    obs.locator("summary").click()
    form = obs.locator("form")
    form.locator('[name="statement"]').fill("本单选择乙")
    form.get_by_role("button",name="确认入档").click()
    expect(obs).to_contain_text("已核实")
    assert review_payloads[-1]["mark_ids"] == [MARK]
    assert review_payloads[-1]["citations"] == [citation]
    obs.locator("summary").click()
    form.get_by_role("checkbox",name="保留此证据关联").uncheck()
    form.get_by_role("button",name="确认入档").click()
    page.wait_for_function("document.querySelector('form[data-observation]').closest('details').open === false")
    assert review_payloads[-1]["mark_ids"] == []
    page.get_by_test_id("profile-source").select_option(OTHER)
    expect(page.locator("#profile-mark-list")).to_have_text("这份聊天尚无匹配标注。")
    assert requests[-1] == "/sources/" + OTHER + "/marks"
    assert not errors, errors


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--channel", default="msedge")
    args = parser.parse_args()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        try:
            exercise(browser.new_page())
        finally:
            browser.close()
    print("PASS Chinese evidence UI: attributed clauses, astral character offsets, pending conversion, reviewed link retention/removal, source switch.")
