"""Synthetic desktop customer acceptance. Run with Django and Playwright installed.

python e2e/customer-profile-smoke.py [--channel msedge]
The desktop renderer runs in browser-preview mode, using a local Django test server.
The browser run fixtures model submission; the scoped Django endpoints execute over HTTP.
Use --native with TRADELOOM_TEST_DSH_MODULES to exercise the real packaged runtime and
production bridge against temporary Django storage with a scripted local model.
"""
import argparse
from datetime import timedelta
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from unittest import TestCase
from urllib.parse import urlsplit
from wsgiref.simple_server import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CHAT = [
    "Ada: For SO-TWO, send the final landed price and compare three products side by side.",
    "Sam: I think Ada only wants the lowest unit price.",
    "Ada: Quality on SO-TWO was excellent, but delivery was late. Please explain the delay.",
    "Bo: SO-ONE arrived early. I would buy it again.",
    "Ada: Please follow up on SO-TWO on {due}.",
]
COMPANY = "Synthetic Ribbon Buyer"
ADVICE = "Send a three-product comparison with final landed prices."


def configure(path):
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    os.environ["TRADELOOM_NATIVE_BRIDGE_KEY"] = secrets.token_hex(32)
    os.environ["TRADELOOM_DSH_EMBED"] = "0"
    from django.conf import settings
    for key in ("MEDIA_ROOT", "STATIC_ROOT", "TRADELOOM_ARTIFACT_ROOT"):
        setattr(settings, key, path / key.lower())
    settings.ALLOWED_HOSTS = ['127.0.0.1', 'testserver']
    settings.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": path / "test.sqlite3"}}
    import django
    django.setup()
    from django.core.management import call_command
    from workbench.intake.storage import INTAKE_MARKER, INTAKE_MARKER_CONTENT
    settings.TRADELOOM_DATA_ROOT = path
    settings.TRADELOOM_INTAKE_ROOT = path / "private" / "intake"
    settings.TRADELOOM_INTAKE_ROOT.mkdir(parents=True)
    (settings.TRADELOOM_INTAKE_ROOT / INTAKE_MARKER).write_text(INTAKE_MARKER_CONTENT, encoding="utf-8")
    call_command("migrate", verbosity=0, interactive=False)


def seed(today):
    from workbench.tests.test_customer_knowledge import CustomerFixtureMixin
    class Fixtures(CustomerFixtureMixin, TestCase):
        pass
    fixtures = Fixtures()
    fixtures.setUp()
    def company(name, offsets):
        orders = {}
        for ref, offset in zip(("SO-ONE", "SO-TWO", "SO-THREE"), offsets):
            candidate = fixtures.create_candidate(name, ref)
            date = (today - timedelta(days=offset)).isoformat()
            reply = fixtures.post_event(candidate, date)
            if reply.status_code == 202:
                alias = fixtures.confirm_alias(reply.json()["alias"]["id"], name)
                assert alias.status_code == 200, alias.content
                reply = fixtures.post_event(candidate, date)
            assert reply.status_code == 201, reply.content
            event = reply.json()["event"]
            orders[ref] = event["id"]
        return event["customer_id"], orders
    return company(COMPANY, [36, 26, 16]), company(COMPANY + " Ltd", [35, 25, 15])


def exercise(page, base, today, companies):
    from playwright.sync_api import expect
    (customer, orders), (other, _) = companies
    due = (today + timedelta(days=10)).isoformat()
    lines = [s.format(due=due) for s in CHAT]
    path = f"/api/customers/{customer}/profile"
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    shell = ROOT / "apps/tradeloom-launcher/stage5-source06/asar/renderer/source-shell/replica-ui/index.html"
    page.goto(shell.as_uri())
    tab = page.locator('#scenario-tabs [data-sc-id="customers"]').first
    tab.click()
    expect(tab).to_have_class(re.compile(r"\bactive\b"))
    # Chromium previews the real renderer. The Electron business-panel host is
    # substituted by the disposable loopback WSGI server for this test.
    route = page.evaluate("""() => window.__SCENES__.scenes.find(s => s.id === 'customers')
        .panels.find(p => p.id === 'customers-main').path""")
    assert route == "/customers"
    page.goto(base + route)
    page.get_by_role("link", name=COMPANY, exact=True).click()
    expect(page).to_have_url(base + "/customers/" + customer)
    def state():
        return page.request.get(base + path).json()
    def submitted(control, suffix):
        with page.expect_response(lambda r: urlsplit(r.url).path == path + suffix and r.request.method == "POST") as reply:
            control.click()
        return reply.value
    def saved(control, suffix):
        with page.expect_response(lambda r: urlsplit(r.url).path == path and r.request.method == "GET") as refreshed:
            response = submitted(control, suffix)
        refreshed.value.finished()
        assert response.ok, response.text()
    contact_form = page.get_by_test_id("profile-contact")
    for person in ("Ada", "Bo"):
        contact_form.locator('[name=name]').fill(person)
        contact_form.locator('[name=reference]').fill(person + "-synthetic")
        saved(contact_form.get_by_role("button"), "/contacts")
        expect(page.locator("#profile-contacts")).to_contain_text(person + "-synthetic")
    contacts = {row["name"]: row["id"] for row in state()["contacts"]}
    upload = page.get_by_test_id("profile-upload")
    for _ in range(2):
        upload.locator("input").set_input_files({"name":"synthetic.txt","mimeType":"text/plain","buffer":"\n".join(lines).encode()})
        saved(upload.locator("button"), "/sources")
    expect(page.get_by_test_id("profile-source").locator("option")).to_have_count(1)
    src = state()["sources"][0]["id"]
    csrf = page.locator('meta[name="csrf-token"]').get_attribute("content")
    def native(action, payload):
        return page.request.post(base + "/api/customer-analysis/native/" + action, data=payload,
            headers={"X-CSRFToken":csrf, "X-TradeLoom-Native-Bridge":os.environ["TRADELOOM_NATIVE_BRIDGE_KEY"]})
    other_profile = page.request.get(base + f"/api/customers/{other}/profile").json()
    assert not other_profile["sources"] and not other_profile["tasks"]
    assert not page.request.get(base + f"/api/customers/{other}/profile/sources/{src}/excerpt?start=1&end=1").ok
    assert not native("bind", {"customer_id":other,"source_id":src,"session_id":"tl-customer-" + "0" * 32}).ok
    def citation(index, speaker="Ada", role="buyer"):
        return {"source_id":src,"start":index,"end":index,"speaker":speaker,"role":role}
    proposals = [
        ("terms", "explicit", "neutral", 1, "Wants final landed prices and a three-product comparison.", ADVICE, {}),
        ("quality", "order_feedback", "positive", 3, "Quality was excellent.", "", {}),
        ("delivery", "order_feedback", "negative", 3, "Delivery was late.", "Explain the delay on SO-TWO.", {"outstanding":True}),
        ("schedule", "commitment", "neutral", 5, "Ada requested a dated follow-up.", "Prepare the follow-up.", {"due_on":due}),
        ("sales opinion", "explicit", "neutral", 2, "Lowest unit price matters.", "", {}),
        ("other order", "order_feedback", "positive", 4, "SO-ONE arrived early.", "", {}),
    ]
    received = []
    def submission(route):
        received.append(route.request.post_data_json)
        route.fulfill(json={"status":"submitted","sessionId":"tl-customer-" + f"{len(received):032x}"})
    page.route("**/tradeloom/customer-analysis", submission)
    completed_sessions = set()
    def poll(route):
        from urllib.parse import parse_qs
        query = parse_qs(urlsplit(route.request.url).query)
        assert query["customer_id"] == [customer] and query["source_id"] == [src]
        sid = query["session_id"][0]
        status = "completed" if sid in completed_sessions else "running"
        route.fulfill(json={"sessionId":sid,"status":status,"proposals":len(proposals) if status == "completed" else 0})
    page.route("**/tradeloom/customer-analysis?*", poll)
    for attempt in (1, 2):
        page.get_by_test_id("profile-analyze").click()
        sid = f"tl-customer-{attempt:032x}"
        expect(page.locator("#profile-run")).to_contain_text(sid)
        assert received[-1] == {"customer_id":customer,"source_id":src}
        bound = native("bind", {**received[-1], "session_id":sid})
        assert bound.ok, bound.text()
        scope = {"session_id":sid, "grant":bound.json()["grant"]}
        read = native("excerpt", {**scope, "start":1, "end":5})
        assert read.ok and lines[0] in read.text(), read.text()
        for aspect, kind, sentiment, index, statement, recommendation, extra in proposals:
            speaker = {2:"Sam", 4:"Bo"}.get(index, "Ada")
            observation = dict(kind=kind, aspect=aspect, sentiment=sentiment, statement=statement,
                recommendation=recommendation, citations=[citation(index,speaker)], **extra)
            response = native("propose", {**scope, "observation":observation})
            assert response.ok, response.text()
        completed_sessions.add(sid)
    assert len(state()["observations"]) == len(proposals)
    expect(page.locator("#profile-run")).to_contain_text("分析完成")
    expect(page.locator("#profile-observations article")).to_have_count(len(proposals))
    for row in state()["observations"]:
        aspect = row["aspect"]
        form = page.get_by_test_id("profile-observation-" + row["id"])
        card = form.locator("xpath=ancestor::article")
        card.locator("summary").click()
        if aspect == "sales opinion":
            status = "rejected"
        else:
            status = "verified"
            buyer, order = ("Bo", "SO-ONE") if aspect == "other order" else ("Ada", "SO-TWO")
            form.locator('[name=contact_id]').select_option(contacts[buyer])
            order_select = form.locator('[name=order_id]')
            if aspect == "quality":
                order_select.select_option(orders["SO-ONE"])
                failure = submitted(form.locator('[value=verified]'), "/observations/" + row["id"])
                assert failure.json()["error_code"] == "contradictory_order_reference", failure.text()
            order_select.select_option(orders[order])
            if aspect == "delivery":
                card.locator("button[data-source]").click()
                expect(page.locator("#profile-lines")).to_have_text("3  " + lines[2])
                page.get_by_role("button",name="关闭",exact=True).click()
        saved(form.locator(f'[value={status}]'), "/observations/" + row["id"])
        expect(card.locator(".status-pill")).to_have_text("已驳回" if status == "rejected" else "已核实")
    current = state()
    approved = {r["aspect"]:r for r in current["observations"] if r["status"] == "verified"}
    assert approved["terms"]["recommendation"] == ADVICE
    assert "sales opinion" not in approved
    assert (approved["quality"]["sentiment"], approved["delivery"]["sentiment"]) == ("positive","negative")
    for aspect, row in approved.items():
        buyer, order = ("Bo", "SO-ONE") if aspect == "other order" else ("Ada", "SO-TWO")
        cite = row["citations"][0]
        assert (cite["contact_id"],cite["order_id"]) == (contacts[buyer],orders[order])
    page.locator("#profile-filter-contact").select_option(contacts["Ada"])
    page.locator("#profile-filter-order").select_option(orders["SO-TWO"])
    results = page.locator("#profile-observations")
    expect(results.locator("article")).to_have_count(4)
    expect(results).to_contain_text(ADVICE)
    assert all("SO-ONE" not in line for line in results.locator("article > p").all_text_contents())
    expect(results).not_to_contain_text("Lowest unit price")
    assert len(current["tasks"]) == 3, current["tasks"]
    for row in current["tasks"]:
        if not row["observation_id"]:
            continue
        form = page.get_by_test_id("profile-task-" + row["id"])
        form.locator('[name=owner]').fill("Test operator")
        status = "dismissed" if row["due_on"] == due else "accepted"
        form.locator('[name=status]').select_option(status)
        form.locator('[name=outcome]').fill("Synthetic outcome")
        saved(form.get_by_role("button"), "/tasks/" + row["id"])
        if status == "accepted":
            form.locator('[name=status]').select_option("completed")
            saved(form.get_by_role("button"), "/tasks/" + row["id"])
    final_statuses = sorted(t["status"] for t in state()["tasks"])
    assert final_statuses == ["completed", "dismissed", "suggested"], final_statuses
    assert all(t["owner"] == "Test operator" and t["outcome"] == "Synthetic outcome" for t in state()["tasks"] if t["observation_id"])
    def day(customer_id):
        from unittest.mock import patch
        with patch("django.utils.timezone.localdate", return_value=today + timedelta(days=1)):
            return page.request.get(base + f"/api/customers/{customer_id}/profile").json()["tasks"]
    assert len(day(customer)) == 3 and len(day(other)) == 1
    assert not errors, errors
    print("PASS browser import/reimport, scoped tool proposal replay, review, contact/order attribution, mixed feedback, evidence, two task outcomes and 15/16-day silence boundary. Model submission fixture.")


def joined_native(port):
    import json
    import http.cookiejar
    from urllib.request import Request, build_opener, HTTPCookieProcessor
    from django.conf import settings
    from django.core.files.uploadedfile import SimpleUploadedFile
    from workbench.customers.profile import add_contact, import_chat
    from workbench.models import Customer

    if not os.environ.get("TRADELOOM_TEST_DSH_MODULES"):
        raise RuntimeError("Set TRADELOOM_TEST_DSH_MODULES to a packaged DSH node_modules directory")
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, "192.168.99.99"]
    company = Customer.objects.create(display_name="Synthetic native bridge buyer")
    contact = add_contact(company.pk, "Lin")["id"]
    src = import_chat(company.pk, SimpleUploadedFile("synthetic-native.txt", b"Lin: Please send the final landed price."))["source_id"]
    env = {**os.environ, "TRADELOOM_TEST_CUSTOMER_ID":company.pk, "TRADELOOM_TEST_CUSTOMER_SOURCE":src,
           "TRADELOOM_DJANGO_PORT":str(port), "TRADELOOM_DSH_BIND_PORT":"3088"}
    subprocess.run(["node", "--test", "--test-name-pattern=packaged DSH",
                    "packages/tradeloom-shell/tests/customer-analysis.test.mjs"], cwd=ROOT, env=env, check=True, timeout=60)
    cookies = http.cookiejar.CookieJar()
    client = build_opener(HTTPCookieProcessor(cookies))
    base = f"http://127.0.0.1:{port}"
    with client.open(base + "/") as response:
        assert response.status == 200
    token = next(cookie.value for cookie in cookies if cookie.name == "csrftoken")
    profile_url = base + f"/api/customers/{company.pk}/profile"
    with client.open(profile_url) as response:
        observations = json.load(response)["observations"]
    assert len(observations) == 1, observations
    row = observations[0]
    assert row["status"] == "pending" and row["statement"] == "Requests landed price"
    citation, = row["citations"]
    assert (citation["source_id"], citation["start"], citation["end"], citation["speaker"]) == (src, 1, 1, "Lin")
    data = json.dumps({"status":"verified","citations":[{**citation, "contact_id":contact}]}).encode()
    review = Request(profile_url + "/observations/" + row["id"], data=data,
                     headers={"Content-Type":"application/json","X-CSRFToken":token,"Origin":base})
    with client.open(review) as response:
        assert json.load(response)["status"] == "verified"
    with client.open(profile_url) as response:
        stored, = json.load(response)["observations"]
    assert stored["status"] == "verified" and stored["citations"][0]["contact_id"] == contact
    print("PASS packaged DSH agent loop -> production authenticated HTTP bridge -> scoped pending observation -> staff verification. Synthetic model.")


def joined_native_marks(port):
    import json
    import http.cookiejar
    from urllib.request import Request, build_opener, HTTPCookieProcessor
    from django.conf import settings
    from django.core.files.uploadedfile import SimpleUploadedFile
    from workbench.customers.profile import add_contact
    from workbench.models import Customer

    if not os.environ.get("TRADELOOM_TEST_DSH_MODULES"):
        raise RuntimeError("Set TRADELOOM_TEST_DSH_MODULES to a packaged DSH node_modules directory")
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, "192.168.99.99"]
    from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
    from workbench.customers.profile import analysis_marks

    company = Customer.objects.create(display_name="Synthetic native bridge buyer")
    contact = add_contact(company.pk, "林")["id"]
    cookies = http.cookiejar.CookieJar()
    client = build_opener(HTTPCookieProcessor(cookies))
    base = f"http://127.0.0.1:{port}"
    with client.open(base + "/") as response:
        assert response.status == 200
    token = next(cookie.value for cookie in cookies if cookie.name == "csrftoken")
    profile_url = base + f"/api/customers/{company.pk}/profile"
    def upload(name, lines):
        file = SimpleUploadedFile(name, "\n".join(lines).encode("utf8"), content_type="text/plain")
        request = Request(profile_url + "/sources", data=encode_multipart(BOUNDARY, {"file": file}),
                          headers={"Content-Type": MULTIPART_CONTENT, "X-CSRFToken": token, "Origin": base})
        with client.open(request) as response:
            return json.load(response)["source_id"]

    # Force the meaningful statements onto later pages of deterministic hints.
    lines = [f"林：你按耐洗程度挑两款给我就行。第{i}轮。" for i in range(24)]
    lines += ["林：晚两天可以，别给我换面料。", "林：你按耐洗程度挑两款给我就行。",
              "销售：A快/B便宜/C可定制。", "林：就按 C 打样。"]
    src = upload("synthetic-native.txt", lines)
    foreign = upload("other-synthetic-order.txt", ["林：晚两天可以，别给我换面料。"])
    foreign_mark = analysis_marks(company.pk, foreign)["items"][0]["id"]
    from unittest.mock import patch
    from workbench.customers import chinese_evidence
    with patch.object(chinese_evidence, "VERSION", chinese_evidence.VERSION - 1):
        old_mark = next(m["id"] for m in chinese_evidence.extract(src, lines, {"林": [contact]}, {})
                        if m["evidence"]["line"] == 25 and m["category"] == "trade_off")
    current_ids, offset = set(), 0
    while offset is not None:
        page = analysis_marks(company.pk, src, offset=offset)
        current_ids.update(m["id"] for m in page["items"])
        offset = page["next_offset"]
    assert old_mark not in current_ids
    env = {**os.environ, "TRADELOOM_TEST_CUSTOMER_ID":company.pk, "TRADELOOM_TEST_CUSTOMER_SOURCE":src,
           "TRADELOOM_TEST_CHINESE_MARKS":"1", "TRADELOOM_TEST_FOREIGN_MARK_ID":foreign_mark,
           "TRADELOOM_TEST_STALE_MARK_ID":old_mark,
           "TRADELOOM_DJANGO_PORT":str(port), "TRADELOOM_DSH_BIND_PORT":"3088"}
    cmd = ["node", "--test", "--test-name-pattern=packaged DSH", "packages/tradeloom-shell/tests/customer-analysis.test.mjs"]
    for _ in range(2):
        assert upload("synthetic-native.txt", lines) == src
        subprocess.run(cmd, cwd=ROOT, env=env, check=True, timeout=60)
    with client.open(profile_url) as response:
        observations = json.load(response)["observations"]
    assert len(observations) == 3 and all(o["status"] == "pending" for o in observations)
    for row in observations:
        citation, = row["citations"]
        assert citation["source_id"] == src and citation["start"] in (25, 26, 28)
        assert citation["speaker"] == "林" and citation["contact_id"] == contact
        assert row["mark_ids"] and foreign_mark not in row["mark_ids"]
        if citation["start"] == 28:
            from urllib.error import HTTPError
            forged = {**citation, "start": 27, "end": 27}
            mistaken = Request(profile_url + "/observations/" + row["id"],
                               data=json.dumps({"status":"verified","citations":[forged]}).encode(),
                               headers={"Content-Type":"application/json","X-CSRFToken":token,"Origin":base})
            try:
                client.open(mistaken)
            except HTTPError as error:
                assert error.code == 422
            else:
                raise AssertionError("A salesperson's options were attributed to the buyer")
        data = json.dumps({"status":"verified","citations":[citation]}).encode()
        review = Request(profile_url + "/observations/" + row["id"], data=data,
                         headers={"Content-Type":"application/json","X-CSRFToken":token,"Origin":base})
        with client.open(review) as response:
            assert json.load(response)["status"] == "verified"
    with client.open(profile_url) as response:
        rows = json.load(response)["observations"]
    assert len(rows) == 3 and all(o["status"] == "verified" for o in rows)
    print("PASS Chinese HTTP import, paged real marks, original spans, scoped DSH turn, mixed constraints and staff/buyer reply links, replay, and human verification. Scripted model.")



def main():
    args = argparse.ArgumentParser()
    args.add_argument("--channel", help="Installed Chromium channel, e.g. msedge")
    args.add_argument("--native", action="store_true", help="Run the packaged DSH loop with the real Django HTTP bridge")
    args.add_argument("--native-inquiry", action="store_true", help="Run first-inquiry native sessions against real scoped Django reads")
    args.add_argument("--native-dimensions", action="store_true", help="Exercise native customer profiling and reviewed cross-order history")
    options = args.parse_args()
    with tempfile.TemporaryDirectory(prefix="tradeloom-customer-e2e-") as folder:
        configure(Path(folder))
        from django.contrib.staticfiles.handlers import StaticFilesHandler
        from django.core.wsgi import get_wsgi_application
        from django.db import connections
        from django.utils import timezone
        today = timezone.localdate()
        companies = seed(today)
        with make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application())) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                if options.native_dimensions:
                    from customer_dimensions_native import run
                    run(server.server_port, Path(folder), companies)
                    return
                if options.native_inquiry:
                    from customer_inquiry_native import run
                    run(server.server_port, Path(folder))
                    return
                if options.native:
                    joined_native(server.server_port)
                    joined_native_marks(server.server_port)
                    return
                from playwright.sync_api import sync_playwright
                with sync_playwright() as p:
                    browser = p.chromium.launch(channel=options.channel, headless=True)
                    try:
                        page = browser.new_page()
                        exercise(page, f"http://127.0.0.1:{server.server_port}", today, companies)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join()
                connections.close_all()


if __name__ == "__main__":
    main()
