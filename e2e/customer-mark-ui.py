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
    other_contact, second_order, reverse_order = "8"*32, "9"*32, "a"*32
    state["contacts"].append(dict(id=other_contact,name="另一买方",reference="不同联系人"))
    for oid, ref in ((second_order,"SO-Y"),(reverse_order,"SO-Z")):
        state["orders"].append(dict(id=oid,reference=ref,occurred_on="2026-11-20",erpnext={}))
    labels = [("price","customer_stated","买方表示比较到岸价"),("information","customer_stated","要求先筛选"),
              ("tradeoff","observed_choice","实际选乙"),("decision_evidence","assistant_inferred","可能由质检核对"),
              ("experience","customer_stated","物流慢，产品满意")]
    def dimension_data():
        if row["status"] != "verified":
            return {"findings":[],"sequences":[]}
        findings = [dict(observation_id=OBS,dimension=dim,basis=basis,statement=statement,
                         contact_id=CONTACT,order_id=ORDER,citations=[citation],details={},
                         recommendation="先给两个可比选项" if dim=="tradeoff" else "")
                    for dim,basis,statement in labels]
        def example(oid):
            return dict(observation_ids=[OBS],order_id=oid,citations=[{**citation,"order_id":oid}])
        seq = dict(contact_id=CONTACT,steps=["筛选","选定"],order_count=2,
                   support=[example(ORDER),example(second_order)],contrary=[example(reverse_order)])
        return {"findings":findings,"sequences":[seq]}
    review_payloads, requests, errors = [], [], []
    assessments, reminders, native_runs = [], [], []
    assessment = {
        "id": "inquiry-fixture", "selection": {},
        "axes": {key: {"status_label":"待确认", "summary":summary,
                       "findings":[{"label":label,"value":value,"citations":[mark["evidence"]]}],"unknowns":[]}
                 for key, summary, label, value in [
                     ("project","选型","讨论对象","乙"),("fit","资料待补","供货条件","未知"),
                     ("progress","买方选乙","买方表达","选择乙")]},
        "unknowns": ["数量尚待确认"],
        "action": {"kind":"clarify","label":"澄清数量","reason":"买方只确认了选项。","citations":[mark["evidence"]],
                   "question":"需要多少件？","window":"下周","due_on":"","followup_allowed":True}
    }
    page.on("pageerror",lambda error: errors.append(str(error)))
    def respond(route):
        req = route.request
        parsed = urlsplit(req.url)
        path = parsed.path
        if path == "/customers/" + COMPANY:
            template = (ROOT/"workbench/templates/workbench/customer_profile.html").read_text("utf-8")
            template = template.replace("{{ customer.id }}",COMPANY).replace("{{ customer.display_name }}","合成客户")
            route.fulfill(content_type="text/html; charset=utf-8",body=template+'<script src="/customer-inquiry.js"></script><script src="/customer-profile.js"></script>')
            return
        if path in ("/customer-profile.js","/customer-inquiry.js"):
            route.fulfill(content_type="text/javascript",path=ROOT/"workbench/static/workbench"/path[1:])
            return
        if path == "/tradeloom/customer-analysis":
            if req.method == "POST":
                native_runs.append(req.post_data_json)
                route.fulfill(json={"sessionId":"native-fixture","status":"submitted"})
            else:
                route.fulfill(json={"status":"completed","assessment":assessment})
            return
        base = "/api/customers/" + COMPANY + "/profile"
        assert path.startswith(base),path
        suffix = path[len(base):]
        requests.append(suffix)
        if suffix == "":
            result = {**state,"profile_dimensions": dimension_data()}
        elif suffix.endswith("/marks"):
            items = [mark] if SOURCE in suffix else []
            result = dict(items=items,next_offset=None,offset=0,total=len(items))
        elif suffix.endswith("/excerpt"):
            q = parse_qs(parsed.query)
            result = [dict(line=n,text=lines[n-1]) for n in range(int(q["start"][0]),int(q["end"][0])+1)]
        elif suffix.endswith("/inquiries/assess"):
            selected = req.post_data_json
            assessments.append(selected)
            assessment["selection"] = selected
            result = assessment
        elif suffix.endswith("/inquiries/inquiry-fixture/followup"):
            reminders.append(suffix)
            result = {"id":"internal-task-fixture"}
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
    dims = page.locator("#profile-dimensions")
    expect(dims.locator("[data-profile-finding]")).to_have_count(5)
    expect(dims.locator("[data-dimension=tradeoff]")).to_contain_text("实际选择")
    expect(dims.locator("[data-dimension=decision_evidence]")).to_contain_text("助手推断")
    sequence = dims.locator("[data-sequence-contact]")
    expect(sequence).to_contain_text("2 笔独立订单支持")
    sequence.get_by_text("相反例证",exact=False).click()
    expect(sequence).to_contain_text("SO-Z")
    expect(sequence).to_contain_text("先给两个可比选项")
    page.locator("#profile-filter-contact").select_option(other_contact)
    expect(dims.locator("[data-profile-finding]")).to_have_count(0)
    expect(dims.locator("[data-sequence-contact]")).to_have_count(0)
    page.locator("#profile-filter-contact").select_option(CONTACT)
    dims.locator("[data-dimension=price]").get_by_role("button",name="核对与修正观察").click()
    expect(form.locator('[name=statement]')).to_be_focused()
    form.get_by_role("checkbox",name="保留此证据关联").uncheck()
    form.get_by_role("button",name="确认入档").click()
    page.wait_for_function("document.querySelector('form[data-observation]').closest('details').open === false")
    assert review_payloads[-1]["mark_ids"] == []
    page.locator("#customer-inquiry summary").click()
    expect(page.locator("#inquiry-buyer")).to_have_value("林")
    page.locator("#inquiry-staff").get_by_label("小王").check()
    page.locator("#inquiry-topic").fill("乙")
    page.locator("#inquiry-assess").click()
    result = page.locator("#inquiry-result")
    expect(result).to_contain_text("与书面供货条件的匹配")
    expect(result).to_contain_text("数量尚待确认")
    expect(result).to_contain_text("需要多少件？")
    assert assessments[-1] == dict(start=1,end=2,buyer="林",staff=["小王"],topic="乙")
    result.get_by_role("button",name="建立内部跟进任务").click()
    expect(result.get_by_role("button",name="已建立内部任务")).to_be_disabled()
    assert len(reminders) == 1
    page.locator("#inquiry-native").click()
    expect(page.locator("#inquiry-native-status")).to_have_text("客户助手已读取所选询盘的证据评估。")
    assert native_runs == [dict(customer_id=COMPANY,source_id=SOURCE,inquiry=assessments[-1])]
    page.locator("#inquiry-start").fill("2")
    expect(result).to_be_empty()
    page.locator("#inquiry-assess").click()
    expect(page.locator("#inquiry-status")).to_contain_text("请先读取")
    page.locator("#customer-inquiry summary").click()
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
    print("PASS Chinese evidence UI: attributed clauses, astral character offsets, pending conversion, review links, source switch; scoped inquiry axes, internal reminder and native selection; five dimensions, evidence basis, correction, independent orders, opposing evidence and contact isolation (HTTP fixtures).")
