"""Run a scripted native profile assistant against real local customer sources."""
import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
from urllib.request import Request, build_opener, HTTPCookieProcessor


def run(port, directory, companies):
    from django.conf import settings
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
    from workbench.customers import profile

    root = Path(__file__).resolve().parents[1]
    fixtures = json.loads((root / "workbench/tests/fixtures/profile_dimensions.json").read_text(encoding="utf8"))
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, "192.168.99.99"]
    (company, orders), (other, _) = companies
    contact = profile.add_contact(company, "林")["id"]
    foreign = profile.add_contact(other, "另一位买家")["id"]
    unrelated = profile.add_contact(company, "周")["id"]
    base = f"http://127.0.0.1:{port}"
    archive = base + f"/api/customers/{company}/profile"
    jar = http.cookiejar.CookieJar()
    client = build_opener(HTTPCookieProcessor(jar))
    with client.open(base + "/") as response:
        assert response.status == 200
    csrf = next(c.value for c in jar if c.name == "csrftoken")

    def post(url, data, mime="application/json"):
        req = Request(url, data=data, headers={"Content-Type":mime,"X-CSRFToken":csrf,"Origin":base})
        with client.open(req) as response:
            return json.load(response)

    def upload(lines):
        file = SimpleUploadedFile("synthetic-profile.txt", "\n".join(lines).encode(), content_type="text/plain")
        return post(archive+"/sources", encode_multipart(BOUNDARY,{"file":file}), MULTIPART_CONTENT)["source_id"]

    # Reviewed evidence, including an order recorded in the opposite sequence.
    for ref, reverse in (("SO-ONE",False),("SO-TWO",False),("SO-THREE",True)):
        lines = [f"林: {ref} 你先筛两款。",f"林: {ref} 把检测数据都给我。"]
        source = upload(list(reversed(lines)) if reverse else lines)
        for mark in profile.analysis_marks(company,source)["items"]:
            if mark["details"].get("signal") in ("shortlist","raw_data"):
                row = profile.propose_mark(company, source, mark["id"])
                profile.review(company,row["id"],{"status":"verified"})
    for ref in ("SO-ONE", "SO-TWO"):
        elsewhere = upload([f"周: {ref} 你先筛两款。", f"周: {ref} 把检测数据都给我。"])
        for mark in profile.analysis_marks(company, elsewhere)["items"]:
            if mark["details"].get("signal") in ("shortlist","raw_data"):
                row = profile.propose_mark(company, elsewhere, mark["id"])
                profile.review(company,row["id"],{"status":"verified"})
    assert any(seq["contact_id"] == unrelated for seq in profile.reviewed_sequences(company, elsewhere)["sequences"])
    lines = [*fixtures["statements"], *fixtures["constrained"],
             "林: SO-ONE 要含税含运的落地价，我没说过愿意加钱。",
             "林: SO-ONE 不是要你代替我拍板，别替我定。",
             "林: SO-ONE 这次整体七分。", "林: SO-ONE 上次你们提前提醒过，这次没有。",
             "林: SO-ONE 能给内部一页更新吗？明早开会用。"]
    source = upload(lines)
    anchor = profile.propose(company,source,{"kind":"explicit","aspect":"原文归属",
        "statement":"买家提供了其他报价的上下文。","citations":[{"start":1,"end":1,"speaker":"林","role":"buyer",
                                              "contact_id":contact,"order_id":orders["SO-ONE"]}]})
    profile.review(company,anchor["id"],{"status":"verified"})
    manifest = directory / "profile-dimensions.json"
    manifest.write_text(json.dumps({"customer":company,"source":source,"unrelated_contacts":[foreign, unrelated]}), encoding="utf8")
    env = {**os.environ, "TRADELOOM_TEST_DIMENSIONS":str(manifest),"TRADELOOM_DJANGO_PORT":str(port),
           "TRADELOOM_DSH_BIND_PORT":"3088"}
    if not env.get("TRADELOOM_TEST_DSH_MODULES"):
        raise RuntimeError("Set TRADELOOM_TEST_DSH_MODULES to packaged DSH node_modules")
    cmd = ["node","--test","--test-name-pattern=packaged five-dimension","packages/tradeloom-shell/tests/customer-analysis.test.mjs"]
    for _ in range(2):
        subprocess.run(cmd,cwd=root,env=env,check=True,timeout=120)
    with client.open(archive) as response:
        initial = json.load(response)
    got = [r for r in initial["observations"] if r["source_id"]==source and r["id"]!=anchor["id"]]
    assert len(got)==10 and all(r["status"]=="pending" for r in got)
    assert {r["dimension"] for r in got} == {"price","information","tradeoff","decision_evidence","experience"}
    assert {r["basis"] for r in got} == {"customer_stated","observed_choice","assistant_inferred"}
    for r in got:
        assert all(c["source_id"]==source and c["contact_id"]==contact for c in r["citations"])
        for m in r["marks"]:
            e=m["evidence"]
            assert lines[e["line"]-1][e["start"]:e["end"]] == e["quote"]
        post(archive+"/observations/"+r["id"], json.dumps({"status":"verified"}).encode())
    with client.open(archive) as response:
        staff = json.load(response)
    seen = {r["id"]:r for r in staff["observations"]}
    assert all(seen[r["id"]]["status"]=="verified" for r in got)
    inferred = next(r for r in got if r["basis"]=="assistant_inferred")
    assert not inferred["mark_ids"] and [c["signal"] for c in inferred["citations"]]==["supporting","supporting","contrary"]
    sequences = staff["profile_dimensions"]["sequences"]
    seq = next(s for s in sequences if s["contact_id"]==contact and s["steps"]==["委托初筛","索取检测数据"])
    assert seq["order_count"]>=2 and seq["contrary_count"]>=1
    assert all(example["citations"] for example in seq["support"]+seq["contrary"])
    print("PASS native five-dimension profile, ten deduplicated pending observations, raw unmarked passage, three evidence bases, confirmed and contrary order sequences, eligible-contact isolation, staff verification. Scripted model.")
