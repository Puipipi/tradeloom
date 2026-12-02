"""Blind chronological replay of synthetic customer inquiries.

Run with the workbench dependencies: python e2e/inquiry-replay.py
Add --browser --channel msedge to exercise the shipped staff controls in Chromium.
"""
import argparse
import json
from pathlib import Path
import runpy
import tempfile

ROOT = Path(__file__).resolve().parents[1]
support = runpy.run_path(str(ROOT / "e2e/customer-profile-smoke.py"))
FIXTURES = ROOT / "workbench/tests/fixtures/inquiry_replay.json"
CUTS = (1, 2, 4, 6)
# No outcome/decision oracle is imported into the source store or passed to the assessor.
ACTIONS = {
    "price": ("clarify", "clarify", "clarify", "clarify"),
    "project": ("clarify", "clarify", "clarify", "quote_sample"),
    "color_sample": ("clarify", "clarify", "quote_sample", "quote_sample"),
    "season": ("clarify", "clarify", "defer", "defer"),
    "incompatible": ("clarify", "clarify", "clarify", "stop_quote"),
    "ambiguous": ("clarify", "clarify", "clarify", "clarify"),
}
# Independently annotated, explicitly observed later outcomes. A blank record
# means unknown, even for a long interval with no reply or purchase. The rows
# are synthetic evaluation labels, never features available to the assessor.
OUTCOMES = {
    "price": {"seller_reply": ("yes", "销售: 已回复，已发送标准规格。")},
    "project": {"seller_reply": ("yes", "销售: 已发送报价单。"),
                "quote_confirmed": ("yes", "买家: 确认报价单 QT-31。")},
    "color_sample": {"seller_reply": ("yes", "销售: 已回复对色方案。"),
                     "sample_confirmed": ("yes", "买家: 已签收并确认了色样。"),
                     "first_order": ("yes", "买家: 我们的首单 PO-21 已下单。")},
    "season": {"seller_reply": ("yes", "销售: 已回复并记录九月再联系。")},
    "incompatible": {"seller_reply": ("yes", "销售: 已回复本次定制条件。"),
                     "quote_confirmed": ("no", "买家: 本次定制报价不接受。")},
    "ambiguous": {"seller_reply": ("yes", "销售: 已发出澄清问题。")},
    "no_reply": {"seller_reply": ("no", "业务员核验记录: 我没有回复这条询盘。")},
}
COUNTERFACTUAL = {
    "seller_reply": ("yes", "销售: 已发送报价。"),
    "quote_confirmed": ("yes", "买家: 已确认报价 QT-22。"),
    "sample_confirmed": ("no", "买家: 这次明确不需要样品。"),
    "first_order": ("yes", "买家: 首单已确认，采购单为 PO-22。"),
}
OUTCOME_KEYS = ("seller_reply", "quote_confirmed", "sample_confirmed", "first_order")


def labels(outcomes):
    assert all(state in {"yes", "no"} and evidence for state, evidence in outcomes.values())
    return [outcomes.get(key, ("unknown", ""))[0] for key in OUTCOME_KEYS]


def selection(count, topic=""):
    return {"start": 1, "end": count, "buyer": "买家", "staff": ["销售"], "topic": topic}


def replay(prefix, topic=""):
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.test import Client
    from workbench.models import Customer
    client = Client(HTTP_HOST="127.0.0.1")
    customer = Customer.objects.create(display_name="Synthetic replay")
    base = f"/api/customers/{customer.pk}/profile/sources"
    content = "\n".join(prefix)
    uploaded = client.post(base, {"file": SimpleUploadedFile("inquiry.txt", content.encode())})
    assert uploaded.status_code == 200, uploaded.content
    source = uploaded.json()
    assert source["line_count"] == len(prefix)
    source_url = base + "/" + source["id"]
    excerpt = client.get(source_url + f"/excerpt?start=1&end={len(prefix)}")
    assert [line["text"] for line in excerpt.json()] == prefix
    assessed = client.post(source_url + "/inquiries/assess", selection(len(prefix), topic), content_type="application/json")
    assert assessed.status_code == 200, assessed.content
    result = assessed.json()
    return result, source["id"], customer.pk


def citations(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "citations":
                yield from item
            else:
                yield from citations(item)
    elif isinstance(value, list):
        for item in value:
            yield from citations(item)


def validate(result, source, prefix):
    assert set(result["axes"]) == {"project", "fit", "progress"}
    action = result["action"]
    assert action["reason"] and action["citations"], action
    for cite in citations(result):
        assert cite["source_id"] == source
        line = cite["line"]
        assert 1 <= line <= len(prefix), cite
        assert prefix[line - 1][cite["start"]:cite["end"]] == cite["quote"], cite
        assert cite["speaker"] in prefix[line - 1], cite
    return action["kind"]


def decision_signature(result):
    action = result["action"]
    return {"kind": action["kind"], "reason": action["reason"], "question": action["question"],
            "findings": {axis: [f["kind"] for f in entry["findings"]] for axis, entry in result["axes"].items()}}


def run(cases):
    snapshots = {}
    for name, lines in cases.items():
        checks = []
        for index, cut in enumerate(CUTS):
            prefix = lines[:cut]
            result, source, _ = replay(prefix)
            kind = validate(result, source, prefix)
            expected = ACTIONS[name][index]
            if expected:
                assert kind == expected, (name, cut, kind, result)
            if name == "incompatible" and cut < 6:
                assert kind != "stop_quote"
            if kind == "defer":
                action = result["action"]
                assert any("九月" in cite["quote"] and cite["speaker"] == "买家" for cite in action["citations"])
                assert action["due_on"] == "2026-09-01", action
            if name == "price" and cut == 1:
                action = result["action"]
                assert action["question"] and any(v in action["question"] for v in ("数量", "用途", "多少", "用量"))
                assert action["label"] != action["question"] and action["question"].count("？") == 1
                assert result["axes"]["fit"]["status"] == "unknown"
                assert "单价" in action["label"] + action["reason"] and "核价" in action["reason"]
            axes = result["axes"]
            progress = axes["progress"]
            if name == "ambiguous":
                assert axes["fit"]["status"] == "unknown", axes["fit"]
                assert progress["status"] in {"unknown", "proposed"}, progress
            if name == "project" and cut == 6:
                assert {"use", "problem", "deadline"} <= {f["kind"] for f in axes["project"]["findings"]}
                assert progress["status"] == "committed", progress
            if name == "color_sample" and cut >= 4:
                assert any(f["kind"] == "moq" and f["citations"][0]["speaker"] == "销售" for f in axes["fit"]["findings"])
                assert progress["status"] == "completed"
                done = [f for f in progress["findings"] if f["kind"] == "buyer_completed"]
                assert all(f["citations"][0]["line"] == 3 for f in done), done
                assert any("186 C" in f["value"] for f in done)
            if name == "incompatible" and cut == 6:
                assert "本次" in result["action"]["label"] and not result["action"]["followup_allowed"]
                assert {2, 3, 5} <= {c["line"] for c in result["action"]["citations"]}
            checks.append(kind)
            snapshots[name, cut] = decision_signature(result)
        print(name, " / ".join(checks), " | later:", " / ".join(labels(OUTCOMES[name])))

    # Both counterfactuals have the identical observable initial inquiry. Only
    # this harness sees the alternative retrospective evidence, after prediction.
    for outcome in (OUTCOMES["no_reply"], COUNTERFACTUAL):
        future_records = [evidence for _, evidence in outcome.values()]
        historical_record = cases["price"][:1] + future_records
        prefix_only = historical_record[:1]
        assert not set(prefix_only).intersection(future_records)
        result, source, _ = replay(prefix_only)
        validate(result, source, prefix_only)
        assert decision_signature(result) == snapshots["price", 1]
        print("counterfactual", " / ".join(labels(outcome)), "=>", result["action"]["kind"])
    assert labels(OUTCOMES["no_reply"])[1:] == ["unknown"] * 3

    lines = [
        "买家: SKU-A 这款多少钱一米？", "销售: SKU-A 还要核对单价。",
        "旁人: SKU-A 下一季再说，九月再联系。",
        "买家: SKU-B 只接受定制 50 米，不考虑现货。",
        "销售: SKU-B 最低起订量为 500 米。",
    ]
    result, source, _ = replay(lines, "SKU-A")
    assert validate(result, source, lines) == "clarify"
    assert all(c["line"] in {1, 2} for c in citations(result))
    print("Mixed speaker and SKU control: only selected SKU-A, lines 1–2.")
    for buyer, seller in (
        ("买家: 我们确认 SKU-A 定制 50 米。", "销售: 我们的最低起订量不是 500 米，具体还待核对。"),
        ("买家: 我们不是要定制 50 米，数量待确认。", "销售: SKU-A 定制最低起订量为 500 米。"),
    ):
        lines = [buyer, seller, "买家: 现货替代方案不能用，只接受这款定制。"]
        result, source, _ = replay(lines)
        assert validate(result, source, lines) != "stop_quote", (lines, result["action"])
    print("Explicitly negated buyer quantity and supplier MOQ both stay open.")



def browser(cases, channel):
    from threading import Thread
    from wsgiref.simple_server import make_server
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application
    from playwright.sync_api import expect, sync_playwright
    from workbench.models import Customer
    name = "Synthetic inquiry browser"
    customer = Customer.objects.create(display_name=name)
    with make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application())) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                chromium = p.chromium.launch(channel=channel)
                try:
                    page = chromium.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    base = f"http://127.0.0.1:{server.server_port}"
                    page.goto(base + "/customers")
                    page.get_by_role("link", name=name, exact=True).click()
                    for case in ("price", "season", "incompatible"):
                        lines = cases[case]
                        upload = page.get_by_test_id("profile-upload")
                        upload.locator("input").set_input_files({
                            "name": case + ".txt", "mimeType": "text/plain", "buffer": "\n".join(lines).encode(),
                        })
                        with page.expect_response(lambda r: r.url.endswith("/profile/sources") and r.request.method == "POST"):
                            upload.locator("button").click()
                        panel = page.locator("#customer-inquiry")
                        if not panel.get_attribute("open") == "":
                            panel.locator("summary").click()
                        expect(page.locator("#inquiry-lines")).to_contain_text(lines[-1])
                        page.locator("#inquiry-buyer").select_option("买家")
                        page.locator("#inquiry-staff input[value=销售]").check()
                        if case == "incompatible":
                            page.locator("#inquiry-end").fill("2")
                            page.locator("#inquiry-read").click()
                            expect(page.locator("#inquiry-lines")).not_to_contain_text(lines[-1])
                            page.locator("#inquiry-buyer").select_option("买家")
                            page.locator("#inquiry-staff input[value=销售]").check()
                            page.locator("#inquiry-assess").click()
                            page.get_by_role("button", name="建立内部跟进任务").click()
                            expect(page.get_by_role("button", name="已建立内部任务")).to_be_visible()
                            page.locator("#inquiry-end").fill(str(len(lines)))
                            page.locator("#inquiry-read").click()
                            expect(page.locator("#inquiry-lines")).to_contain_text(lines[-1])
                            page.locator("#inquiry-buyer").select_option("买家")
                            page.locator("#inquiry-staff input[value=销售]").check()
                        with page.expect_response(lambda r: r.url.endswith("/inquiries/assess")) as reply:
                            page.locator("#inquiry-assess").click()
                        data = reply.value.json()
                        assert data["action"]["kind"] == ACTIONS[case][-1], data
                        result = page.locator("#inquiry-result")
                        for heading in ("项目需求", "与书面供货条件的匹配", "双方推进情况", "下一步"):
                            expect(result.get_by_role("heading", name=heading, exact=False)).to_be_visible()
                        cite = data["action"]["citations"][0]
                        result.get_by_role("button", name=f'第 {cite["line"]} 行', exact=False).first.click()
                        expect(page.locator("#profile-lines")).to_contain_text(cite["quote"])
                        page.get_by_role("button", name="关闭", exact=True).click()
                        follow = result.get_by_role("button", name="建立内部跟进任务")
                        if case == "season":
                            follow.click()
                            expect(result.get_by_role("button", name="已建立内部任务")).to_be_visible()
                            profile = page.request.get(base + f"/api/customers/{customer.pk}/profile").json()
                            assert len(profile["tasks"]) == 1
                        elif case == "incompatible":
                            expect(follow).to_have_count(0)
                            tasks = page.request.get(base + f"/api/customers/{customer.pk}/profile").json()["tasks"]
                            assert sorted(t["status"] for t in tasks) == ["dismissed", "suggested"], tasks
                            assert next(t for t in tasks if t["status"] == "suggested")["due_on"] == "2026-09-01"
                    assert not errors, errors
                finally:
                    chromium.close()
        finally:
            server.shutdown()
            thread.join()
    print("PASS Chromium: imported 3 chats, staff selection, axes, original passages, September internal follow-up, quote-only stop.")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--channel")
    args = parser.parse_args()
    cases = json.loads(FIXTURES.read_text(encoding="utf-8-sig"))
    with tempfile.TemporaryDirectory(prefix="inquiry-replay-") as folder:
        support["configure"](Path(folder))
        from django.db import connections
        try:
            run(cases)
            if args.browser:
                browser(cases, args.channel)
        finally:
            connections.close_all()


if __name__ == "__main__":
    main()
