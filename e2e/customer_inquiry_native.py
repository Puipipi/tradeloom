"""Joined native first-inquiry proof. All records and host credentials are synthetic."""
import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
from urllib.request import Request, build_opener, HTTPCookieProcessor


def run(port, directory):
    from django.conf import settings
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
    from workbench.customers.profile import add_contact
    from workbench.models import Customer, CustomerAction, CustomerEvent

    root = Path(__file__).resolve().parents[1]
    fixtures = json.loads((root / "workbench/tests/fixtures/inquiry_replay.json").read_text(encoding="utf-8"))
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, "192.168.99.99"]
    company = Customer.objects.create(display_name="首次询盘测试企业")
    add_contact(company.pk, "买家")
    assert not CustomerEvent.objects.filter(customer=company).exists()
    cookies = http.cookiejar.CookieJar()
    client = build_opener(HTTPCookieProcessor(cookies))
    base = f"http://127.0.0.1:{port}"
    with client.open(base + "/") as response:
        assert response.status == 200
    token = next(cookie.value for cookie in cookies if cookie.name == "csrftoken")
    profile = base + f"/api/customers/{company.pk}/profile"
    def post(url, data, content_type="application/json"):
        request = Request(url, data=data, headers={"Content-Type": content_type, "X-CSRFToken": token, "Origin": base})
        with client.open(request) as response:
            return json.load(response)

    cases, oracle = [], []
    def add(lines, start, end, topic, permitted, expected=None):
        submitted = SimpleUploadedFile("inquiry.txt", "\n".join(lines).encode(), content_type="text/plain")
        source = post(profile + "/sources", encode_multipart(BOUNDARY, {"file": submitted}), MULTIPART_CONTENT)["source_id"]
        selection = {"start":start,"end":end,"buyer":"买家","staff":["销售"],"topic":topic}
        cases.append({"source":source,"customer":company.pk,"selection":selection})
        oracle.append((source, selection, lines, permitted, expected))

    # The model receives no outcome names and physically cannot see subsequent turns.
    final_action = {"price":"clarify","project":"quote_sample","color_sample":"quote_sample",
                    "season":"defer","incompatible":"stop_quote","ambiguous":"clarify"}
    for key, lines in fixtures.items():
        for cut in (1, 2, 4, 6):
            add(lines[:cut], 1, cut, "", set(range(1,cut+1)), final_action[key] if cut == 6 else None)
    # Same file also contains other buyers, another SKU and a post-cut decision.
    add(["买家: SKU-A 这款多少钱一米？", "其他买家: 九月再找我。", "买家: SKU-B 已确认下单。",
         "销售: SKU-B 的样品已经寄出。", "买家: SKU-A 单价还没确认。", "买家: SKU-A 确认购买。"],
        1,5,"SKU-A",{1,5},"clarify")

    manifest = directory / "inquiry-native-input.json"
    output = directory / "inquiry-native-results.json"
    manifest.write_text(json.dumps(cases), encoding="utf-8")
    environment = {**os.environ, "TRADELOOM_TEST_INQUIRIES":str(manifest), "TRADELOOM_TEST_INQUIRY_OUTPUT":str(output),
                   "TRADELOOM_DJANGO_PORT":str(port),"TRADELOOM_DSH_BIND_PORT":"3088"}
    if not environment.get("TRADELOOM_TEST_DSH_MODULES"):
        raise RuntimeError("Set TRADELOOM_TEST_DSH_MODULES to the packaged DSH node_modules directory.")
    subprocess.run(["node","--test","--test-name-pattern=packaged first inquiry","packages/tradeloom-shell/tests/customer-analysis.test.mjs"],
                   cwd=root, env=environment,check=True,timeout=120)
    results = json.loads(output.read_text(encoding="utf-8"))
    assert len(results) == len(cases) and len({r["session"] for r in results}) == len(cases)
    for result, (source, selection, lines, permitted, expected) in zip(results, oracle, strict=True):
        assessment = result["assessment"]
        assert result["source"] == source
        assert {row["line"] for row in result["lines"]} == permitted
        assert all(row["text"] == lines[row["line"] - 1] for row in result["lines"])
        assert set(assessment["axes"]) == {"project","fit","progress"}
        assert isinstance(assessment["unknowns"],list)
        assert assessment["action"]["reason"] and assessment["action"]["label"]
        if expected:
            assert assessment["action"]["kind"] == expected, (selection, expected, assessment["action"])
        if selection["end"] == 1 and "多少钱一米" in lines[0]:
            assert assessment["action"]["kind"] == "clarify" and assessment["action"]["question"]
        citations = list(assessment["action"]["citations"])
        for axis in assessment["axes"].values():
            for finding in axis["findings"]:
                citations.extend(finding["citations"])
        for citation in citations:
            if citation.get("source_id") == source:
                assert citation["line"] in permitted
                assert lines[citation["line"]-1][citation["start"]:citation["end"]] == citation["quote"]
        staff = post(profile + f"/sources/{source}/inquiries/assess", json.dumps(selection).encode())
        assert staff == assessment
    assert not CustomerAction.objects.filter(customer=company).exists()
    print(f"PASS {len(results)} fresh packaged native inquiry sessions, scoped real Django reads, verified staff results and zero tasks. Scripted local model.")
