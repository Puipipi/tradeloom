"""Independent synthetic customer archive regression for the five evidence dimensions.

    python e2e/customer-dimensions.py [--browser --channel msedge]

Uses the production import, signed Django assistant bridge and staff review.
Model proposals are deterministic fixtures. Optional Chromium verifies staff DOM.
"""
import argparse
import json
import os
from pathlib import Path
import runpy
import secrets
import tempfile
from threading import Thread
from wsgiref.simple_server import make_server

ROOT = Path(__file__).resolve().parents[1]
support = runpy.run_path(str(ROOT / "e2e/customer-profile-smoke.py"))
ADVICE = "交期有变化时提前告知，并发一份可直接转发给老板的进度说明。"
DIMENSIONS = {"price", "information", "tradeoff", "decision_evidence", "experience"}


class Scenario:
    def __init__(self, customer):
        from django.test import Client
        self.client = Client(HTTP_HOST="127.0.0.1")
        self.customer = customer
        self.base = f"/api/customers/{customer}/profile"
        self.contacts = {name: self.post(self.base + "/contacts", {"name": name, "reference": name + "-qa"})["id"]
                         for name in ("林", "王")}

    def post(self, path, data, **headers):
        r = self.client.post(path, data, content_type="application/json", **headers)
        assert r.status_code == 200, (path, r.status_code, r.content)
        return r.json()

    def profile(self):
        return self.client.get(self.base).json()["profile_dimensions"]

    def import_lines(self, name, lines):
        from django.core.files.uploadedfile import SimpleUploadedFile
        raw = SimpleUploadedFile(name + ".txt", "\n".join(lines).encode("utf-8"))
        result = self.client.post(self.base + "/sources", {"file": raw})
        assert result.status_code == 200, result.content
        source = result.json()["source_id"]
        session = "tl-customer-" + secrets.token_hex(16)
        def bridge(action, payload):
            return self.post("/api/customer-analysis/native/" + action, {"session_id": session, **payload},
                             HTTP_X_TRADELOOM_NATIVE_BRIDGE=os.environ["TRADELOOM_NATIVE_BRIDGE_KEY"])
        grant = bridge("bind", {"source_id": source, "customer_id": self.customer})["grant"]
        def assigned(action, **fields):
            return bridge(action, {"grant": grant, **fields})
        assert [r["text"] for r in assigned("excerpt", start=1, end=len(lines))["lines"]] == lines
        marks = []
        offset = 0
        while offset is not None:
            page = assigned("marks", offset=offset)
            marks.extend(m for m in page["items"] if m["details"].get("dimension"))
            offset = page["next_offset"]
        for m in marks:
            e = m["evidence"]
            assert e["source_id"] == source and lines[e["line"]-1][e["start"]:e["end"]] == e["quote"]
        return marks, assigned

    def propose(self, m, assigned):
        e = m["evidence"]
        citation = {"source_id": e["source_id"], "start": e["line"], "end": e["line"], "speaker": m["speaker"],
                    "role": m["role"], "contact_id": m["contact_id"], "order_id": m["order_id"]}
        text = e["quote"]
        if m["decision_maker"] and m["decision_maker"] not in text:
            text = m["decision_maker"] + "：" + text
        data = {"kind": "explicit", "aspect": m["meaning"], "statement": text, "citations": [citation],
                "mark_ids": [m["id"]]}
        if e["line"] == 5 and m["details"]["dimension"] == "experience" and "老板" in text:
            data["recommendation"] = ADVICE
        return assigned("propose", observation=data)["id"]

    def review(self, observation):
        return self.post(self.base + "/observations/" + observation, {"status": "verified"})


def sequences(profile, contact):
    return [s for s in profile["sequences"] if s["contact_id"] == contact and s["steps"] == ["委托初筛", "索取检测数据"]]


def ordered_pair(name, order, reverse=False):
    actions = ["你先筛两款。", "把检测数据都给我。"]
    if reverse:
        actions.reverse()
    return [f"{name}: {order} {a}" for a in actions]


def run(case, fixtures):
    marks, assigned = case.import_lines("statements", fixtures["statements"])
    assert {m["details"]["dimension"] for m in marks} == DIMENSIONS, marks
    by_signal = {m["details"]["signal"]: m for m in marks}
    expected = {"single_quote", "compare_prices", "shortlist", "raw_data", "self_decides",
                "conditional_tradeoff", "personal_acceptance", "proof", "product_acceptance", "notice", "position"}
    assert expected <= set(by_signal), (expected - set(by_signal), marks)
    assert not set(by_signal).intersection({"value_premium", "delegate_decision", "overall_rating", "relationship"})
    assert by_signal["proof"]["details"]["owner"] == "质检" and by_signal["proof"]["details"]["reported"]
    assert by_signal["conditional_tradeoff"]["scope"] == "order_only"
    assert by_signal["product_acceptance"]["details"]["polarity"] == "positive"
    assert all(by_signal[k]["details"]["polarity"] == "negative" for k in ("notice", "position"))
    assert "提前" in by_signal["notice"]["details"]["recommendation"]
    assert "转发" in by_signal["position"]["details"]["recommendation"]
    observations = [(m, case.propose(m, assigned)) for m in marks if m["role"] == "buyer"]
    assert not case.profile()["findings"]
    for m, observation in observations:
        case.review(observation)
    findings = case.profile()["findings"]
    assert {f["dimension"] for f in findings} == DIMENSIONS, findings
    feedback = [f for f in findings if f["dimension"] == "experience"]
    assert any(f["recommendation"] == ADVICE for f in feedback), feedback
    print("statement marks:", [(m["details"]["signal"], m["details"]["basis"], m["decision_maker"]) for m in marks])

    observed = []
    for key in ("free_choice", "constrained", "ambiguous_choice"):
        choice_marks, agent = case.import_lines(key, fixtures[key])
        for m in choice_marks:
            if m["role"] == "buyer" and m["details"]["basis"] == "observed_choice":
                observed.append((key, m))
                case.review(case.propose(m, agent))
    assert any(key == "free_choice" and m["details"]["strength"] == "observed" for key, m in observed), observed
    assert any(key == "constrained" and m["details"]["strength"] == "weak"
               and m["details"]["confound"] for key, m in observed), observed
    assert any(key == "ambiguous_choice" and m["details"]["strength"] == "weak" and m["uncertainty"]
               for key, m in observed), observed
    assert all(m["details"]["basis"] == "observed_choice" for _, m in observed)
    print("observed choices:", [(k, m["details"]["signal"], m["uncertainty"]) for k, m in observed])

    contact = case.contacts["林"]
    for index, (ref, name, backwards, should_review) in enumerate([
        ("SO-ONE", "林", False, True), ("SO-ONE", "林", False, True),
        ("SO-THREE", "林", True, True), ("SO-TWO", "王", False, True),
        ("SO-TWO", "林", False, False),
    ]):
        rows = ordered_pair(name, ref, backwards)
        if index == 1:
            rows.insert(0, "销售: SO-ONE 请再核对一次要求。")
        marks, bound = case.import_lines("history", rows)
        selected = [m for m in marks if m["details"]["signal"] in {"shortlist", "raw_data"}]
        assert len(selected) == 2, (rows, marks)
        ids = [case.propose(m, bound) for m in selected]
        if should_review:
            for observation in ids:
                case.review(observation)
        else:
            pending = ids
    hypothetical = ["林: SO-TWO 如果项目启动，你先筛两款。", "林: SO-TWO 如果有需要，把检测数据都给我。"]
    maybe, bound = case.import_lines("hypothetical", hypothetical)
    for mark in maybe:
        if mark["details"].get("signal") in {"shortlist", "raw_data"}:
            case.review(case.propose(mark, bound))
    assert not sequences(case.profile(), contact)
    for observation in pending:
        case.review(observation)
    seq, = sequences(case.profile(), contact)
    assert seq["order_count"] == 2 and len(seq["support"]) == 2 and len(seq["contrary"]) == 1, seq
    assert not sequences(case.profile(), case.contacts["王"])
    print("reviewed sequence:", seq["steps"], "support", seq["order_count"], "contrary", len(seq["contrary"]))
    # An analyst's proposed explanation of the price request retains its inferred basis.
    m = by_signal["compare_prices"]
    e = m["evidence"]
    inference = assigned("propose", observation={"kind":"explicit","dimension":"price",
        "basis":"assistant_inferred","aspect":"待验证的比较方式","statement":"可能需要同口径报价，仍应向林核实。",
        "citations":[{"start":e["line"],"end":e["line"],"speaker":"林","role":"buyer",
                      "contact_id":contact,"order_id":m["order_id"]}]})
    case.review(inference["id"])
    assert {f["basis"] for f in case.profile()["findings"]} == {"customer_stated", "observed_choice", "assistant_inferred"}
    return seq



def browser(case, channel):
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application
    from playwright.sync_api import expect, sync_playwright
    contact = case.contacts["林"]
    with make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application())) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as p:
                chromium = p.chromium.launch(channel=channel)
                try:
                    page = chromium.new_page()
                    errors = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    base = f"http://127.0.0.1:{server.server_port}"
                    page.goto(base + "/customers")
                    page.get_by_role("link", name=support["COMPANY"], exact=True).click()
                    page.locator("#profile-filter-contact").select_option(contact)
                    plot = page.locator("#profile-dimension-findings")
                    expect(plot.locator("section[data-dimension]")).to_have_count(5)
                    rec = plot.locator("[data-profile-finding]").filter(has_text=ADVICE)
                    expect(rec).to_have_count(1)
                    rec.locator("button[data-source]").first.click()
                    expect(page.locator("#profile-lines")).to_contain_text("我在老板面前很被动")
                    page.get_by_role("button", name="关闭", exact=True).click()
                    seq = page.locator(f'[data-sequence-contact="{contact}"]').filter(has_text="委托初筛 → 索取检测数据")
                    expect(seq).to_have_count(1)
                    expect(seq).to_contain_text("2 笔独立订单")
                    contrary = seq.locator("details").filter(has=page.locator("summary", has_text="相反例证"))
                    contrary.locator("summary").click()
                    expect(contrary).to_contain_text("SO-THREE")
                    contrary.locator("button[data-source]").first.click()
                    expect(page.locator("#profile-lines")).to_contain_text("SO-THREE")
                    page.get_by_role("button", name="关闭", exact=True).click()
                    page.locator("#profile-filter-contact").select_option(case.contacts["王"])
                    expect(page.locator("[data-sequence-contact]")).to_have_count(0)
                    page.locator("#profile-filter-contact").select_option(contact)
                    upload = page.get_by_test_id("profile-upload")
                    lines = "林: SO-THREE 给我一次报到底，不要多轮议价。"
                    upload.locator("input").set_input_files({"name":"ui-price.txt", "mimeType":"text/plain", "buffer":lines.encode()})
                    with page.expect_response(lambda r: r.url.endswith("/profile/sources") and r.request.method == "POST"):
                        upload.locator("button").click()
                    page.locator("#profile-marks > summary").click()
                    mark = page.locator("#profile-mark-list article").filter(has=page.locator("strong",has_text="一次报底价"))
                    with page.expect_response(lambda r: r.request.method == "POST" and "/marks/" in r.url) as proposal:
                        mark.get_by_role("button", name="生成待复核观察").click()
                    oid = proposal.value.json()["id"]
                    form = page.get_by_test_id("profile-observation-" + oid)
                    form.locator("xpath=ancestor::details").locator("summary").first.click()
                    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/observations/" + oid)):
                        form.locator('[value="verified"]').click()
                    reviewed = plot.locator(f'[data-profile-finding="{oid}"]')
                    expect(reviewed).to_contain_text("给我一次报到底")
                    reviewed.get_by_role("button", name="核对与修正观察").click()
                    expect(form).to_be_visible()
                    assert not errors, errors
                finally:
                    chromium.close()
        finally:
            server.shutdown()
            thread.join()
    print("PASS Chromium: all five archive dimensions, cited forwardable advice, contrary order, contact isolation and real upload → marks → review.")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--channel")
    opts = parser.parse_args()
    fixture = json.loads((ROOT / "workbench/tests/fixtures/profile_dimensions.json").read_text(encoding="utf-8-sig"))
    with tempfile.TemporaryDirectory(prefix="profile-dimensions-") as folder:
        support["configure"](Path(folder))
        from django.db import connections
        from django.utils import timezone
        try:
            (customer, orders), _ = support["seed"](timezone.localdate())
            case = Scenario(customer)
            run(case, fixture)
            if opts.browser:
                browser(case, opts.channel)
        finally:
            connections.close_all()


if __name__ == "__main__":
    main()
