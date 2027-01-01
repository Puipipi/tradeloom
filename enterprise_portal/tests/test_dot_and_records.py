from datetime import timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from enterprise_portal.models import DotRule, DotRun, TradeOrder
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.dot_views import claim, record_mail
from workbench.models import OwnerSku
from . import test_owner_supplier_quotes as fixture
from .test_source_fields import source_book
from .test_workbooks import initialize_test_store, uploaded


class DesktopTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixture.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixture.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.h = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.owner)["ui_revision"]}
        self.records = reverse("enterprise-assistant-records")
        self.desktop = reverse("enterprise-dot-desktop")
        self.ui = reverse("enterprise-dot")

    def test_setup_help_follows_the_verified_desktop(self):
        from unittest.mock import patch
        from enterprise_portal.local_owner import LOCAL_OWNER

        personal = self.client.get(self.ui)
        self.assertContains(personal, "服务器与账号")
        self.assertContains(personal, "同一老板账号在服务端")
        self.assertNotContains(personal, "「服务器管理」")
        session = self.client.session
        session[LOCAL_OWNER] = "isolated-test"
        session.save()
        with patch("enterprise_portal.local_owner.verified", return_value=True):
            local = self.client.get(self.ui)
        self.assertContains(local, "「工作台工具」里的「服务器管理」")
        self.assertContains(local, "任务保存在这台电脑上")
        self.assertNotContains(local, "服务器与账号")
        for page in (local, personal):
            self.assertContains(page, "立即只读检查")
            self.assertContains(page, "提醒不会自动回信")
        with patch("enterprise_portal.local_owner.verified", return_value=False):
            self.assertNotContains(self.client.get(self.ui), "任务保存在这台电脑上", status_code=403)
        self.assertFalse(DotRule.objects.exists())

    def test_private_records_and_revision(self):
        OwnerSku.objects.create(owner=self.owner, sku="R1", name="丝带")
        OwnerSku.objects.create(owner=self.other_owner, sku="R1", name="不可见")
        order = TradeOrder.objects.create(owner=self.owner, number="Q-01", customer="样客", currency="CNY", due=timezone.localdate())
        def read(kind, key):
            return self.client.get(self.records, {"kind": kind, "key": key}, **self.h).json()
        self.assertEqual(read("sku", "R1")["item"]["name"], "丝带")
        self.assertEqual(read("order", "Q-01")["orders"][0]["number"], order.number)
        self.assertEqual(read("order", "Q-01")["orders"][0]["customer"], "样客")
        self.assertIn("客户简称取自原单", read("order", "Q-01")["scope"])
        self.assertNotIn("customer", read("overview", "")["orders"][0])
        self.assertEqual(read("order", "Q-0")["total"], 0)
        self.assertEqual(read("delivery", "")["pending_release"], 1)
        self.assertEqual(read("overview", "")["total"], 1)
        self.assertEqual(self.client.get(self.records, {"kind": "sku", "key": "R1"}).status_code, 403)
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(self.records, {"kind": "overview"}, **self.h).status_code, 403)
        self.assertEqual(self.client.get(self.records, {"kind": "source", "url": "bad"}, **self.h).status_code, 400)
        from django.contrib.auth.models import Group
        self.owner.groups.add(Group.objects.create(name="服务运维员"))
        elevated = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.owner)["ui_revision"]}
        self.assertEqual(self.client.get(self.records, {"kind": "overview"}, **elevated).status_code, 403)
        self.assertEqual(self.client.get(self.desktop, **elevated).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(self.records, {"kind": "overview"}, **self.h).status_code, 403)
        self.assertEqual(self.client.get(self.ui).status_code, 403)

    def test_release_status_and_delivery_totals(self):
        fields = dict(owner=self.owner, customer="样客", currency="CNY", due=timezone.localdate())
        TradeOrder.objects.create(number="OPEN", **fields)
        shipped = TradeOrder.objects.create(number="SHIPPED", **fields)
        shipped.steps.create(actor=self.owner, kind="ship", details={"stage": "已出运"})
        done = TradeOrder.objects.create(number="DONE", **fields)
        done.steps.create(actor=self.owner, kind="ship", details={"stage": "已交提单副本"})
        done.steps.create(actor=self.owner, kind="release", details={"copy_ref": "COPY", "copy_day": "2026-01-01"})

        def read(kind, **params):
            return self.client.get(self.records, {"kind": kind, **params}, **self.h).json()

        for kind in ("order", "overview", "delivery"):
            with self.subTest(kind=kind):
                opened = read(kind, key="OPEN")
                self.assertIs(opened["orders"][0]["released"], False)
                self.assertIs(read(kind, key="DONE")["orders"][0]["released"], True)
                for label in ("released", "true 为已登记放单", "false 为未放单"):
                    self.assertIn(label, opened["scope"])
        delivery = read("delivery")
        self.assertEqual((delivery["total"], delivery["pending_release"]), (3, 2))
        for number in ("OPEN", "SHIPPED"):
            one = read("delivery", key=number)
            self.assertEqual((one["total"], one["pending_release"]), (1, 1))
            self.assertIn("未出运和已出运的都计入", one["scope"])
            self.assertIn("按单号查询时只统计该单", one["scope"])
        self.assertEqual(read("delivery", key="DONE")["pending_release"], 0)
        self.assertIn("pending_release", delivery["scope"])

    def test_customer_names_and_aliases_resolve_once_without_merging_or_private_contacts(self):
        from enterprise_portal.models import OwnerCustomerProfile
        from workbench.models import Customer, CustomerAlias
        def lookup(name):
            return self.client.get(self.records, {"kind": "customer", "key": name}, **self.h).json()
        company = Customer.objects.create(display_name="Ribbon Co")
        former = Customer.objects.create(display_name="Old Name", merged_into=company)
        CustomerAlias.objects.create(customer=former, decision="confirmed", raw_text="Ribbon Buyer",
                                     normalized_text="ribbon buyer")
        CustomerAlias.objects.create(decision="suggested", raw_text="Other", normalized_text="other")
        OwnerCustomerProfile.objects.create(owner=self.owner, customer=former, grade="C")
        current = OwnerCustomerProfile.objects.create(owner=self.owner, customer=company, grade="A",
            details={"display_name": "客户甲", "normalized_name": "客户甲"}, contacts=[{"phone": "PRIVATE"}])
        OwnerCustomerProfile.objects.create(owner=self.other_owner, customer=company, grade="B")
        for name in ("客户甲", "ribbon co", "ＲＩＢＢＯＮ   Buyer"):
            answer = lookup(name)
            self.assertEqual(answer["profiles"], [
                {"customer__display_name":"Ribbon Co", "grade":"A", "status":"active"}])
            self.assertNotIn("PRIVATE", str(answer))
        for name in ("Other", "Ribbon", "Old Name"):
            self.assertEqual(lookup(name)["profiles"], [])
        duplicate = Customer.objects.create(display_name="Ribbon Co")
        OwnerCustomerProfile.objects.create(owner=self.owner, customer=duplicate, grade="B")
        self.assertEqual(lookup("Ribbon Co")["status"], "ambiguous")
        self.assertEqual(lookup("Ribbon Co")["profiles"], [])
        current.archived = True
        current.save()
        self.assertEqual(lookup("客户甲")["profiles"], [])
        self.assertEqual(lookup("Ribbon Buyer")["profiles"], [])

    def test_order_pages_preserve_total_and_only_show_authorized_orders(self):
        def lookup(kind, key="", user=None):
            client, headers = self.client, self.h
            if user:
                client, _ = self.verified_client(user)
                headers = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(user)["ui_revision"]}
            return client.get(self.records, {"kind":kind, "key":key}, **headers).json()
        from unittest.mock import patch
        for i in range(24):
            TradeOrder.objects.create(owner=self.owner if i < 23 else self.other_owner,
                number=f"next:{i}", customer="不应出现在列表", currency="CNY", due=timezone.localdate())
        TradeOrder.objects.all().update(updated=timezone.now())
        for kind in ("delivery", "overview"):
            first = lookup(kind)
            cursor = first["next_key"]
            self.assertLessEqual(len(cursor), 255)
            self.assertGreater(len(cursor), 80)
            second = lookup(kind, cursor)
            last = lookup(kind, second["next_key"])
            self.assertFalse(last["has_more"])
            self.assertNotIn("next_key", last)
            rows = []
            for page in (first, second, last):
                self.assertEqual(page["total"], 23)
                self.assertNotIn("不应出现在列表", str(page))
                if kind == "delivery":
                    self.assertEqual(page["pending_release"], 23)
                rows.extend(i["number"] for i in page["orders"])
            self.assertCountEqual(rows, [f"next:{i}" for i in range(23)])
            self.assertEqual(lookup(kind, "next:2")["total"], 1)
            self.assertEqual(lookup(kind, cursor, self.other_owner)["status"], "invalid_page")
            self.assertEqual(lookup(kind, cursor+"x")["status"], "invalid_page")
            with patch("django.core.signing.time.time", return_value=timezone.now().timestamp()+2000):
                self.assertEqual(lookup(kind, cursor)["status"], "invalid_page")
        self.assertEqual(lookup("delivery", cursor)["status"], "invalid_page")

    def test_inbox_describes_only_recent_scheduled_runs_without_inventing_completion(self):
        for user, role in [(self.owner, "center"), (self.owner, "delivery"), (self.other_owner, "center")]:
            rule = DotRule.objects.create(owner=user, kind="daily", role=role, prompt="PRIVATE_INSTRUCTION")
            count = 11 if user == self.owner and role == "center" else 1
            for i in range(count):
                DotRun.objects.create(rule=rule, event=(timezone.localdate() - timedelta(days=i)).isoformat(),
                                      summary="PRIVATE_CONTENT",
                                      status="queued" if count > 1 else "pending")
        center = self.client.get(self.records, {"kind": "inbox", "role": "center"}, **self.h).json()
        self.assertIn("定时任务", center["scope"])
        self.assertIn("最多 10 条", center["scope"])
        self.assertIn("queued 仅表示已加入助手队列", center["scope"])
        self.assertIn("不代表已完成", center["scope"])
        self.assertIn("执行结果未知", center["execution_status"])
        self.assertEqual(set(center["recent"][0]), {"created", "status"})
        self.assertEqual(center["pending"], 0)
        self.assertEqual([r["status"] for r in center["recent"]], ["queued"] * 10)
        self.assertNotIn("PRIVATE_", str(center))
        delivery = self.client.get(self.records, {"kind": "inbox", "role": "delivery"}, **self.h).json()
        self.assertEqual(delivery["pending"], 1)
        self.assertEqual([r["status"] for r in delivery["recent"]], ["pending"])
        self.assertNotIn("PRIVATE_", str(delivery))

    def test_inbox_excludes_expired_daily_work_without_altering_history(self):
        today = timezone.localdate()
        for role in ("center", "delivery"):
            rule = DotRule.objects.create(owner=self.owner, kind="daily", role=role, clock="00:00")
            states = ("not_sent", "not_sent", "pending", "unconfirmed", "queued")
            for days, state in enumerate(states):
                DotRun.objects.create(rule=rule, event=(today - timedelta(days=days)).isoformat(), status=state)
            response = self.client.get(self.records, {"kind": "inbox", "role": role}, **self.h).json()
            self.assertEqual(response["pending"], 1)
            self.assertEqual(response["needs_check"], 1)
            self.assertCountEqual([item["status"] for item in response["recent"]],
                                  ["not_sent", "expired", "expired", "unconfirmed", "queued"])
            self.assertTrue(all(set(item) == {"created", "status"} for item in response["recent"]))
            self.assertCountEqual(rule.runs.values_list("status", flat=True), states)

    def test_inbox_matches_waiting_and_timeout_without_touching_receipts(self):
        from enterprise_portal.dot_views import ACK_TIMEOUT
        now = timezone.now()
        today = timezone.localdate(now).isoformat()
        for enabled, status, claimed in (
            (False, "not_sent", None),
            (True, "sending", now),
            (True, "sending", now - ACK_TIMEOUT - timedelta(seconds=1)),
            (True, "sending", None),
        ):
            rule = DotRule.objects.create(owner=self.owner, kind="daily", role="center", clock="00:00",
                                          enabled=enabled)
            DotRun.objects.create(rule=rule, event=today, status=status, claimed=claimed)
        data = self.client.get(self.records, {"kind": "inbox", "role": "center"}, **self.h).json()
        self.assertEqual(data["pending"], 0)
        self.assertEqual(data["needs_check"], 2)
        self.assertCountEqual([row["status"] for row in data["recent"]],
                              ["not_sent", "sending", "unconfirmed", "unconfirmed"])
        self.assertTrue(all(set(row) == {"created", "status"} for row in data["recent"]))
        self.assertEqual(DotRun.objects.filter(rule__owner=self.owner, status="sending").count(), 3)

    def test_no_incoming_mail_to_assistant(self):
        rule = DotRule.objects.create(owner=self.owner, kind="mail", binding_id="a"*32, sender="buyer@example.test")
        record_mail(self.owner, rule.binding_id, rule.sender, "报价单 PRIVATE_SUBJECT", "b"*64)
        self.assertTrue(DotRun.objects.filter(rule=rule).exists())
        for role in ("center", "delivery"):
            response = self.client.get(self.records, {"kind":"inbox", "role": role}, **self.h)
            self.assertEqual(response.json()["recent"], [])
            self.assertEqual(response.json()["pending"], 0)
            self.assertNotIn(b"PRIVATE_SUBJECT", response.content)
            self.assertNotIn(b"buyer@", response.content)

    def test_actual_workbook(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with override_settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=initialize_test_store(root)):
                response = self.client.post(reverse("enterprise-workbench-sources"), {
                    "workbook": uploaded("指令.xlsx", source_book()), "csrfmiddlewaretoken": self.csrf})
                self.assertEqual(response.status_code, 302)
                records = self.client.get(self.records, {"kind":"source"}, **self.h).json()["files"]
                start = self.client.get(self.records, {"kind":"source", "key":records[0]["id"]}, **self.h).json()
                self.assertEqual((start["key"], start["window"], start["dimensions"]),
                                 (records[0]["id"], "A1:H10", "A1:M21"))
                self.assertEqual((start["sheet_count"], start["next_sheet"]), (2, 2))
                self.assertEqual(start["cell_notes"], {"D1": "公式，未取计算结果"})
                self.assertEqual(start["cells"]["D1"], "公式")
                self.assertIn("只是标记", start["scope"])
                self.assertIn("未提供公式表达式或计算结果", start["scope"])
                self.assertNotIn("2+3", str(start))
                follow = {"kind":"source", "key":start["key"], "row":start["next_row"],
                          "column":start["next_column"], "sheet":start["sheet_index"]}
                mid = self.client.get(self.records, follow, **self.h).json()
                self.assertEqual(mid["window"], "I11:P20")
                self.assertNotIn("公式表达式", mid["scope"])
                self.assertNotIn("next_column", mid)
                follow.update(row=mid["next_row"])
                end = self.client.get(self.records, follow, **self.h).json()
                self.assertEqual(end["cells"]["M21"], "窗格外坐标")
                self.assertNotIn("next_row", end)
                follow.update(row=1048576, column=16384)
                self.assertEqual(self.client.get(self.records, follow, **self.h).json()["window"], "XFD1048576:XFD1048576")
                follow.update(sheet=3)
                self.assertEqual(self.client.get(self.records, follow, **self.h).json()["available"], [1, 2])
                query = {"kind": "source", "key": records[0]["id"], "sheet": 2}
                self.assertEqual(self.client.get(self.records, query, **self.h).json()["cells"]["A1"], "蓝色样件")
                query.update(sheet=1, row=21, column=13, key="指令.xlsx")
                self.assertEqual(self.client.get(self.records, query, **self.h).json()["cells"]["M21"], "窗格外坐标")
                from enterprise_portal.models import WorkbookImport, WorkbookFieldMapping, WorkbookProductionCandidate
                book = WorkbookImport.objects.get(owner=self.owner)
                mapping = WorkbookFieldMapping.objects.create(
                    workbook=book, snapshot=book.source.snapshots.first(), revision=1, mapping={}, mapping_sha256="d" * 64)
                WorkbookProductionCandidate.objects.create(mapping=mapping, provenance={}, typed_payload={"fields":{
                    "source_order_reference":[{"state":"present", "type":"text", "value":"A-005"}]}})
                ref = {"kind":"order", "key":"A-005"}
                exact = self.client.get(self.records, ref, **self.h).json()
                self.assertEqual(exact["source_matches"]["production_instruction"], 1)
                self.assertEqual(exact["total"], 0)
                other, _ = self.verified_client(self.other_owner)
                headers = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.other_owner)["ui_revision"]}
                self.assertEqual(other.get(self.records, query, **headers).json()["status"], "not_found_or_ambiguous")
                WorkbookImport.objects.create(owner=self.other_owner, source=book.source, display_name="同一份表.xlsx")
                hidden = other.get(self.records, ref, **headers).json()
                self.assertEqual(hidden["source_matches"]["production_instruction"], 0)

    def test_dense_workbook_stays_readable_without_treating_literal_as_formula(self):
        from io import BytesIO
        from openpyxl import Workbook
        book = Workbook()
        for _ in range(10):
            book.active.append(["🎀" * 130] * 8)
        book.active["B1"] = "公式"
        data = BytesIO()
        book.save(data)
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with override_settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=initialize_test_store(root)):
                response = self.client.post(reverse("enterprise-workbench-sources"), {
                    "workbook": uploaded("密集.xlsx", data.getvalue()), "csrfmiddlewaretoken": self.csrf})
                self.assertEqual(response.status_code, 302)
                result = self.client.get(self.records, {"kind":"source", "key":"密集.xlsx"}, **self.h)
                self.assertLess(len(result.content), 65536)
                self.assertEqual(len(result.json()["cells"]), 80)
                self.assertEqual(len(result.json()["cell_notes"]), 79)
                self.assertNotIn("B1", result.json()["cell_notes"])
                self.assertNotIn("公式表达式", result.json()["scope"])
                self.assertEqual(result.json()["cells"]["H10"], "🎀" * 120 + "…")

    def test_source_pages_same_time_duplicates_and_private_cursor(self):
        from enterprise_portal.models import WorkbookImport
        from workbench.models import IntakeSourceVersion

        def lookup(key=""):
            return self.client.get(self.records, {"kind": "source", "key": key}, **self.h).json()

        for i in range(24):
            source = IntakeSourceVersion.objects.create(
                sha256=f"{i:064x}", storage_key=f"test/{i}", original_name="指令.xlsx",
                byte_size=1, mime_type="application/octet-stream")
            receipt = WorkbookImport.objects.create(
                owner=self.owner if i < 23 else self.other_owner, source=source,
                display_name="指令.xlsx" if i < 2 or i == 23 else f"清单{i}.xlsx")
        mine = WorkbookImport.objects.filter(owner=self.owner)
        mine.update(created_at=timezone.now())
        first = lookup()
        self.assertEqual((first["total"], len(first["files"]), first["has_more"]), (23, 20, True))
        last = lookup(first["next_key"])
        self.assertFalse(last["has_more"])
        self.assertNotIn("next_key", last)
        self.assertEqual([row["id"] for row in first["files"] + last["files"]],
                         [str(pk) for pk in mine.order_by("-pk").values_list("pk", flat=True)])
        matches = lookup("指令.xlsx")
        self.assertEqual(matches["status"], "ambiguous")
        self.assertEqual(len(matches["files"]), 2)
        self.assertTrue(all(row["created_at"] for row in matches["files"]))
        self.assertEqual(lookup(matches["files"][0]["id"])["status"], "sheet_unavailable")
        self.assertEqual(lookup("before:" + receipt.pk.hex)["status"], "not_found_or_ambiguous")

    def test_desktop_mail_claim_and_notification(self):
        from unittest.mock import patch
        from enterprise_portal.models import EnterpriseOwnerMailboxMonitor
        from .test_dot_mail import CONFIG, HeaderPOP, HEADERS, SENDER, mailbox
        monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="e"*32)
        created = self.client.post(self.ui, {"action":"mail", "sender":SENDER, "csrfmiddlewaretoken":self.csrf})
        self.assertEqual(created.status_code, 302)
        self.assertEqual(DotRule.objects.get(owner=self.owner).binding_id, monitor.binding_id)
        pop = HeaderPOP(["new-a", "new-b"], {1:HEADERS, 2:[b"From: unrelated@example.invalid", b"Subject: private", b""]})
        csrf = self.client.get(self.desktop, **self.h).json()["token"]
        def post(**values):
            return self.client.post(self.desktop, values, HTTP_X_CSRFTOKEN=csrf, **self.h).json()
        with (patch.object(mailbox.operations, "vault", return_value=object()),
              patch.object(mailbox, "_read_bundle", return_value=CONFIG),
              patch.object(mailbox, "_resolve_public", return_value="93.184.216.34"),
              patch.object(mailbox, "_PinnedPOP3SSL", return_value=pop)):
            job = post(action="claim")["job"]
            self.assertEqual(job["kind"], "mail")
            for value in (SENDER, "报价", "时限", "核对规格"):
                self.assertIn(value, job["text"])
            self.assertNotIn("unrelated", job["text"])
            self.assertFalse(pop.touched_messages)
            self.assertFalse(post(action="ack", id=job["id"], status="queued")["ok"])
            self.assertTrue(post(action="ack", id=job["id"], status="notified")["ok"])
            self.assertIsNone(post(action="claim")["job"])
            self.assertEqual(DotRun.objects.count(), 1)
            self.assertContains(self.client.get(self.ui), "已提醒")

    def test_center_mail_keeps_one_event_across_notification_attempts(self):
        from enterprise_portal.models import EnterpriseOwnerMailboxMonitor
        monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="b"*32)
        sender = "watch@example.invalid"
        rule = DotRule.objects.create(owner=self.owner, kind="mail", sender=sender, binding_id=monitor.binding_id)
        for _ in range(2):
            record_mail(self.owner, monitor.binding_id, sender, "shipping delay", "a"*64)
        token = self.client.get(self.desktop, **self.h).json()["token"]

        def post(**values):
            return self.client.post(self.desktop, values, HTTP_X_CSRFTOKEN=token, **self.h).json()

        first = post(action="claim")["job"]
        self.assertEqual(first["mail_id"], first["id"])
        self.assertEqual(first["role"], "center")
        for part in (sender, "shipping delay", "交期变化", "核对订单", "身份未核实"):
            self.assertIn(part, first["text"])
        self.assertTrue(post(action="ack", id=first["id"], status="not_sent")["ok"])
        self.assertContains(self.client.get(self.ui), "系统提醒未送达")
        self.assertEqual(self.client.post(self.ui, {"action":"retry", "id":rule.pk,
            "run":first["id"], "csrfmiddlewaretoken":self.csrf}).status_code, 302)
        again = post(action="claim")["job"]
        self.assertNotEqual(first["id"], again["id"])
        self.assertEqual(first["mail_id"], again["mail_id"])
        self.assertFalse(post(action="ack", id=first["id"], status="notified")["ok"])
        self.assertTrue(post(action="ack", id=again["id"], status="notified")["ok"])
        self.assertEqual(DotRun.objects.count(), 1)
        other, _ = self.verified_client(self.other_owner)
        self.assertNotContains(other.get(self.ui), sender)

    def test_mail_alert_prioritises_payment_even_when_subject_mentions_quote(self):
        from enterprise_portal.dot_views import mail_alert
        for subject in ("询价与收款账号", "shipping and payment", "quote new IBAN"):
            alert = mail_alert("test@example.invalid", subject)
            self.assertIn("独立核实", alert)
            self.assertIn("身份未核实", alert)

    def test_disconnected_watch_does_not_block_rules_or_allow_stale_retry(self):
        from enterprise_portal.models import EnterpriseOwnerMailboxMonitor
        monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="c"*32)
        stale = DotRule.objects.create(owner=self.owner, kind="mail", binding_id="d"*32, sender="old@example.test")
        old = DotRun.objects.create(rule=stale, event="event", status="not_sent")
        self.assertFalse(self.client.get(self.desktop, **self.h).json()["enabled"])
        self.assertNotContains(self.client.get(self.ui), "重试未送达任务")
        def post(action, **fields):
            return self.client.post(self.ui, {"action": action, "csrfmiddlewaretoken": self.csrf, **fields})
        self.assertContains(post("retry", id=stale.pk, run=old.pk), "邮箱已更换")
        DotRule.objects.bulk_create([DotRule(owner=self.owner, kind="mail", binding_id="d"*32,
                                            sender=f"old{i}@example.test") for i in range(39)])
        self.assertEqual(post("mail", sender="buyer@example.test").status_code, 302)
        active = DotRule.objects.get(binding_id=monitor.binding_id)
        self.assertEqual(post("pause", id=active.pk).status_code, 302)
        self.assertEqual(post("mail", sender="BUYER@example.test").status_code, 302)
        self.assertContains(post("resume", id=active.pk), "已在关注中")
        self.assertEqual(DotRule.objects.filter(binding_id=monitor.binding_id, enabled=True).count(), 1)

    def test_mail_wait_cannot_reserve_a_newly_due_task_after_permission_change(self):
        from unittest.mock import patch
        from django.contrib.auth.models import Group, Permission
        from enterprise_portal import owner_mailbox_monitor as mailbox
        from enterprise_portal.models import EnterpriseOwnerMailboxMonitor

        before = timezone.localtime().replace(hour=8, minute=59, second=58, microsecond=0)
        after = before + timedelta(seconds=4)
        rule = DotRule.objects.create(owner=self.owner, kind="daily", clock="09:00",
                                      activated=before, role="user-profile", prompt="Synthetic task")
        monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="a"*32)
        DotRule.objects.create(owner=self.owner, kind="mail", binding_id=monitor.binding_id,
                               sender="watch@example.invalid")
        owners = Group.objects.get(name="企业老板")
        grant = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_business_data")
        csrf = self.client.get(self.desktop, **self.h).json()["token"]

        def claim_once():
            return self.client.post(self.desktop, {"action": "claim"}, HTTP_X_CSRFTOKEN=csrf, **self.h)

        def interrupted(*args, **kwargs):
            owners.permissions.remove(grant)
            now.return_value = after
            raise mailbox.CheckFailure("mailbox_timeout")

        with (patch.object(timezone, "now", return_value=before) as now,
              patch.object(mailbox, "check", side_effect=interrupted) as check):
            response = claim_once()
            check.assert_called_once()
            self.assertEqual(response.status_code, 403)
            self.assertNotIn("job", response.json())
            self.assertFalse(rule.runs.exists())
            owners.permissions.add(grant)
            self.assertEqual(claim_once().json()["job"]["role"], "user-profile")
            self.assertIsNone(claim_once().json()["job"])
            self.assertEqual(rule.runs.count(), 1)

    def test_changed_role_during_header_check_preserves_unseen_uid(self):
        from unittest.mock import patch
        from django.contrib.auth.models import Group
        from enterprise_portal.models import EnterpriseOwnerMailboxMonitor
        from .test_dot_mail import HeaderPOP, HEADERS, SENDER, mailbox

        monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="a"*32)
        rule = DotRule.objects.create(owner=self.owner, kind="mail", binding_id=monitor.binding_id, sender=SENDER)
        registrar = Group.objects.get(name="工厂登记员")
        csrf = self.client.get(self.desktop, **self.h).json()["token"]
        first, second = (HeaderPOP(["watched"], {1: HEADERS}) for _ in range(2))

        def claim_once():
            return self.client.post(self.desktop, {"action": "claim"}, HTTP_X_CSRFTOKEN=csrf, **self.h)

        def connect(*args, **kwargs):
            if not first.closed:
                self.owner.groups.add(registrar)
                return first
            return second

        with (patch.object(mailbox.operations, "vault", return_value=object()),
              patch.object(mailbox, "_read_bundle", return_value=object()),
              patch.object(mailbox, "_connect", side_effect=connect)):
            response = claim_once()
            self.assertEqual(first.calls, [(1, 0)])
            monitor.refresh_from_db()
            self.assertEqual(monitor.uid_fingerprints, [])
            self.assertEqual(response.status_code, 403)
            self.assertFalse(rule.runs.exists())
            self.owner.groups.remove(registrar)
            self.assertIsNone(claim_once().json()["job"])
            with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=3)):
                job = claim_once().json()["job"]
                self.assertEqual((job["kind"], job["role"]), ("mail", "center"))
                self.assertIsNone(claim_once().json()["job"])
            self.assertEqual(second.calls, [(1, 0)])
            self.assertEqual(rule.runs.count(), 1)

    def test_daily_precedes_slow_mail_and_interrupted_receipt_never_replays(self):
        from unittest.mock import patch
        now = timezone.now()
        rule = DotRule.objects.create(owner=self.owner, kind="daily", role="center",
                                      clock="00:00", prompt="合成任务")
        DotRule.objects.filter(pk=rule.pk).update(activated=now - timedelta(days=1))
        DotRule.objects.create(owner=self.owner, kind="mail", sender="qa@example.invalid")
        token = self.client.get(self.desktop, **self.h).json()["token"]
        with patch("enterprise_portal.dot_views.check_mail") as check:
            job = self.client.post(self.desktop, {"action":"claim"}, HTTP_X_CSRFTOKEN=token, **self.h).json()["job"]
            check.assert_not_called()
        self.assertEqual(job["text"], "合成任务")
        DotRun.objects.filter(pk=job["id"]).update(claimed=now - timedelta(minutes=6))
        self.assertIsNone(claim(self.owner, now))
        self.assertEqual(DotRun.objects.get(pk=job["id"]).status, "unconfirmed")
        self.assertIsNone(claim(self.owner, now))

    def test_ack_hints_only_at_other_enabled_pending_work_of_the_same_owner(self):
        now = timezone.now()
        for user, role in [(self.owner, "center"), (self.owner, "product"), (self.other_owner, "center")]:
            rule = DotRule.objects.create(owner=user, kind="daily", role=role, clock="00:00", prompt="演示" + role)
            DotRule.objects.filter(pk=rule.pk).update(activated=now - timedelta(days=1))
        token = self.client.get(self.desktop, **self.h).json()["token"]
        def post(**fields):
            return self.client.post(self.desktop, fields, HTTP_X_CSRFTOKEN=token, **self.h).json()
        first = post(action="claim")["job"]
        self.assertTrue(post(action="ack", id=first["id"], status="queued")["more"])
        self.assertFalse(post(action="ack", id=first["id"], status="queued").get("more"))
        second = post(action="claim")["job"]
        self.assertCountEqual([first["role"], second["role"]], ["center", "product"])
        paused = DotRule.objects.create(owner=self.owner, kind="daily", role="center", enabled=False, clock="00:00")
        DotRun.objects.create(rule=paused, event="paused", summary="已停用")
        foreign = DotRule.objects.get(owner=self.other_owner)
        DotRun.objects.create(rule=foreign, event="foreign", summary="其他账号")
        final = post(action="ack", id=second["id"], status="queued")
        self.assertTrue(final["ok"])
        self.assertFalse(final["more"])

    def test_duplicate_rule_and_resume_do_not_cancel_or_repeat_task(self):
        def post(action="daily", **fields):
            return self.client.post(self.ui, {"action": action, "csrfmiddlewaretoken": self.csrf, **fields})
        daily = dict(role="user-profile", clock="00:00", prompt="列出工作簿")
        self.assertEqual(post(**daily).status_code, 302)
        self.assertContains(post(**daily), "已有相同任务")
        rule = DotRule.objects.get()
        self.assertEqual(post("pause", id=rule.pk).status_code, 302)
        self.assertEqual(post(**daily).status_code, 302)
        self.assertContains(post("resume", id=rule.pk), "已有相同任务")
        replacement = DotRule.objects.get(enabled=True)
        run = DotRun.objects.create(rule=replacement, event=timezone.localdate().isoformat())
        self.assertEqual(post("resume", id=replacement.pk).status_code, 302)
        run.refresh_from_db()
        self.assertEqual(run.status, "pending")
        self.assertEqual(post(**{**daily, "role": "center"}).status_code, 302)
        self.assertEqual(DotRule.objects.filter(enabled=True).count(), 2)

    def test_daily_backlog_expires_and_only_today_can_retry(self):
        now = timezone.now()
        rule = DotRule.objects.create(owner=self.owner, kind="daily", role="user-profile", clock="00:00",
                                      activated=now - timedelta(days=4), prompt="列出工作簿")
        today = timezone.localdate(now)
        old = DotRun.objects.create(rule=rule, event=(today-timedelta(days=2)).isoformat(), status="not_sent")
        pending = DotRun.objects.create(rule=rule, event=(today-timedelta(days=1)).isoformat())
        def retry(run):
            return self.client.post(self.ui, {"action": "retry", "csrfmiddlewaretoken": self.csrf,
                                              "id": rule.pk, "run": run.pk})
        self.assertContains(retry(old), "任务已过期")
        received = claim(self.owner, now)
        self.assertEqual(received["role"], "user-profile")
        pending.refresh_from_db()
        self.assertEqual(pending.status, "cancelled")
        current = DotRun.objects.get(pk=received["id"])
        self.assertEqual(current.event, today.isoformat())
        current.status = "not_sent"
        current.save()
        ui = self.client.get(self.ui)
        self.assertContains(ui, "资料助手（计划 00:00）")
        self.assertContains(ui, "重试未送达任务", count=1)
        self.assertEqual(retry(current).status_code, 302)
        self.assertNotEqual(claim(self.owner, now)["id"], current.pk)
        self.assertIsNone(claim(self.owner, now))

    def test_all_history_pages_and_lost_receipts_when_polling_is_paused(self):
        now = timezone.now()
        rule = DotRule.objects.create(owner=self.owner, kind="daily", role="center", clock="00:00", enabled=False)
        other = DotRule.objects.create(owner=self.other_owner, kind="daily", role="center", clock="00:00")
        DotRun.objects.create(rule=other, event="else", summary="其他账号记录")
        late = DotRun.objects.create(rule=rule, event="first", summary="早先领取",
                                     status="sending", claimed=now-timedelta(minutes=6))
        DotRun.objects.filter(pk=late.pk).update(created=now-timedelta(days=1))
        DotRun.objects.bulk_create([DotRun(rule=rule, event=str(i), status="queued") for i in range(29)])
        DotRun.objects.create(rule=rule, event="last", status="sending", claimed=now)
        first = self.client.get(self.ui, {"runs_page": "bad"})
        self.assertContains(first, "第 1 / 2 页 · 共 31 条")
        self.assertContains(first, "等待确认，请勿重复执行", count=1)
        self.assertNotContains(first, "其他账号记录")
        self.assertNotContains(first, "早先领取")
        second = self.client.get(self.ui, {"runs_page": "2"})
        self.assertContains(second, "早先领取")
        self.assertContains(second, "结果不确定，请先核对会话")
        self.assertNotContains(second, "重试未送达任务")
        self.assertContains(second, "?runs_page=1#runs")
        self.assertNotContains(second, "其他账号记录")
        late.refresh_from_db()
        self.assertEqual(late.status, "sending")

    def test_receipts_are_specific_to_each_manual_retry(self):
        rule = DotRule.objects.create(owner=self.owner, kind="daily", role="center", clock="00:00",
                                      activated=timezone.now()-timedelta(days=2), prompt="模拟复核")
        token = self.client.get(self.desktop, **self.h).json()["token"]

        def desktop(**data):
            return self.client.post(self.desktop, data, HTTP_X_CSRFTOKEN=token, **self.h).json()

        first = desktop(action="claim")["job"]
        self.assertNotIn("mail_id", first)
        self.assertTrue(desktop(action="ack", id=first["id"], status="not_sent")["ok"])
        form = {"action": "retry", "id": rule.pk, "run": first["id"], "csrfmiddlewaretoken": self.csrf}
        self.assertEqual(self.client.post(self.ui, form).status_code, 302)
        second = desktop(action="claim")["job"]
        self.assertFalse(desktop(action="ack", id=first["id"], status="queued")["ok"])
        self.assertFalse(desktop(action="ack", status="queued")["ok"])
        self.assertTrue(desktop(action="ack", id=second["id"], status="not_sent")["ok"])
        self.assertContains(self.client.post(self.ui, form), "状态已变")
        self.assertContains(self.client.get(self.ui), f'name="attempt" value="{second["id"]}"')
        self.assertContains(self.client.post(self.ui, {**form, "action": "cancel_once"}), "未撤回")
        self.assertEqual(self.client.post(self.ui, {**form, "attempt": second["id"]}).status_code, 302)
        last = desktop(action="claim")["job"]
        self.assertNotIn(last["id"], [first["id"], second["id"]])
        self.assertFalse(desktop(action="ack", id=second["id"], status="not_sent")["ok"])
        self.assertTrue(desktop(action="ack", id=last["id"], status="queued")["ok"])
        self.assertIsNone(desktop(action="claim")["job"])
        self.assertEqual(DotRun.objects.get().status, "queued")

    def test_cancel_once_after_midnight_preserves_expired_history_but_allows_mail(self):
        from unittest.mock import patch
        from enterprise_portal.models import EnterpriseOwnerMailboxMonitor

        before = timezone.localtime().replace(hour=23, minute=59, second=50, microsecond=0)
        rule = DotRule.objects.create(owner=self.owner, kind="daily", clock="00:00",
                                      activated=before - timedelta(days=2), prompt="检查模拟订单")
        run = DotRun.objects.create(rule=rule, event=before.date().isoformat(), status="not_sent")
        EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="a"*32)
        watch = DotRule.objects.create(owner=self.owner, kind="mail", binding_id="a"*32,
                                       sender="qa@example.invalid")
        mail = DotRun.objects.create(rule=watch, event="synthetic-event", status="pending")

        def cancel(item):
            return self.client.post(self.ui, {"action": "cancel_once", "id": item.rule_id,
                "run": item.pk, "csrfmiddlewaretoken": self.csrf})

        with patch("django.utils.timezone.now", return_value=before):
            self.assertContains(self.client.get(self.ui), 'value="cancel_once"', count=2)
        with patch("django.utils.timezone.now", return_value=before + timedelta(seconds=20)):
            page = self.client.get(self.ui)
            self.assertContains(page, "已过期，不再补发")
            self.assertContains(page, 'value="cancel_once"', count=1)
            self.assertContains(cancel(run), "未撤回")
            run.refresh_from_db()
            self.assertEqual(run.status, "not_sent")
            self.assertEqual(cancel(mail).status_code, 302)
            mail.refresh_from_db()
            self.assertEqual(mail.status, "cancelled")
            self.assertContains(self.client.get(self.ui), "已过期，不再补发")

    def test_old_skip_form_cannot_cancel_an_explicit_retry_on_another_desktop(self):
        now = timezone.now()
        rule = DotRule.objects.create(owner=self.owner, kind="daily", clock="00:00",
                                      activated=now - timedelta(days=1), prompt="核对模拟记录")
        self.assertContains(self.client.get(self.ui), 'value="skip_today"')
        stale = {"id": rule.pk, "action": "skip_today", "day": timezone.localdate(now).isoformat(),
                 "csrfmiddlewaretoken": self.csrf}
        second, csrf = self.verified_client()
        job = claim(self.owner, now)
        self.assertTrue(second.post(self.desktop, {"action": "ack", "id": job["id"], "status": "not_sent"},
                                    HTTP_X_CSRFTOKEN=csrf, **self.h).json()["ok"])
        form = {"id": rule.pk, "run": job["id"], "action": "retry", "csrfmiddlewaretoken": csrf}
        self.assertEqual(second.post(self.ui, form).status_code, 302)
        self.assertContains(self.client.post(self.ui, stale), "未撤回")
        run = rule.runs.get()
        self.assertEqual(run.status, "pending")
        self.assertTrue(run.retry_receipt)
        current = {**form, "action": "cancel_once", "attempt": run.retry_receipt}
        other, other_csrf = self.verified_client(self.other_owner)
        self.assertContains(other.post(self.ui, {**current, "csrfmiddlewaretoken": other_csrf}), "找不到")
        self.assertEqual(second.post(self.ui, current).status_code, 302)
        run.refresh_from_db()
        self.assertEqual(run.status, "cancelled")
        self.assertIsNone(claim(self.owner, now))
        self.assertEqual(claim(self.owner, now + timedelta(days=1))["role"], "center")

    def test_skip_today_is_scoped_and_cannot_retract_claimed_work(self):
        now = timezone.now()
        rule = DotRule.objects.create(owner=self.owner, kind="daily", role="product", clock="00:00",
                                      activated=now-timedelta(days=3), prompt="核对商品")
        def skip(day, rule_id=rule.pk):
            return self.client.post(self.ui, {"action": "skip_today", "day": day.isoformat(),
                "id": rule_id, "csrfmiddlewaretoken": self.csrf})
        today = timezone.localdate(now)
        self.assertContains(self.client.get(self.ui), 'value="skip_today"')
        self.assertContains(skip(today-timedelta(days=1)), "日期或计划已变化")
        foreign = DotRule.objects.create(owner=self.other_owner, kind="daily", clock="00:00")
        self.assertContains(skip(today, foreign.pk), "找不到")
        self.assertEqual(skip(today).status_code, 302)
        self.assertIsNone(claim(self.owner, now))
        self.assertNotContains(self.client.get(self.ui), 'value="skip_today"')
        run = rule.runs.get()
        self.assertEqual(run.status, "cancelled")
        run.status = "pending"
        run.save()
        def cancel():
            return self.client.post(self.ui, {"action": "cancel_once", "id": rule.pk,
                "run": run.pk, "csrfmiddlewaretoken": self.csrf})
        self.assertEqual(cancel().status_code, 302)
        self.assertIsNone(claim(self.owner, now))
        run.status = "pending"
        run.save()
        self.assertEqual(claim(self.owner, now)["id"], run.pk)
        self.assertContains(cancel(), "未撤回")
        self.assertContains(skip(today), "未撤回")
        claimed_page = self.client.get(self.ui)
        self.assertContains(claimed_page, "暂停会取消工作台尚未领取的任务")
        self.assertContains(claimed_page, "等待确认、已入队或结果不确定的任务无法在这里撤回")
        run.refresh_from_db()
        self.assertEqual(run.status, "sending")
        self.assertEqual(claim(self.owner, now+timedelta(days=1))["role"], "product")

    def test_timer_acceptance_and_isolation(self):
        self.assertContains(self.client.get(self.ui), "返回工作总览")
        self.assertEqual(self.client.post(self.ui, {"action":"daily"}).status_code, 403)
        for role in ("center", "product"):
            response = self.client.post(self.ui, {"action": "daily", "csrfmiddlewaretoken": self.csrf,
                "role": role, "clock":"00:00", "prompt":"合成检查" + role})
            self.assertEqual(response.status_code, 302)
        self.assertIsNone(claim(self.other_owner, timezone.now()))
        self.assertIsNone(claim(self.owner, timezone.now()))
        DotRule.objects.update(activated=timezone.now()-timedelta(days=1))
        token = self.client.get(self.desktop, **self.h).json()["token"]
        def post(**data):
            return self.client.post(self.desktop, data, HTTP_X_CSRFTOKEN=token, **self.h).json()
        jobs = [post(action="claim")["job"] for _ in range(2)]
        self.assertEqual({j["role"] for j in jobs}, {"center", "product"})
        for j in jobs:
            self.assertEqual(j["text"], "合成检查"+j["role"])
            self.assertTrue(post(action="ack", id=j["id"], status="queued")["ok"])
            self.assertFalse(post(action="ack", id=j["id"], status="queued")["ok"])
        self.assertIsNone(post(action="claim")["job"])
        self.assertContains(self.client.get(self.ui), "<strong>已加入助手队列</strong>", count=2)
        self.assertEqual(DotRun.objects.count(), 2)
        rule = DotRule.objects.get(role="product")
        self.client.post(self.ui, {"action":"pause", "id":rule.pk, "csrfmiddlewaretoken":self.csrf})
        self.assertEqual(claim(self.owner, timezone.now()+timedelta(days=1))["role"], "center")
        self.assertIsNone(claim(self.owner, timezone.now()+timedelta(days=1)))
