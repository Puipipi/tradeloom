from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from enterprise_portal.models import WorkbookCustomerCandidate, WorkbookImport, WorkbookPlanSourceCandidate
from enterprise_portal.workbook_customer_sources import can_send
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.intake.schemas import FIELD_SCHEMAS, SCHEMA_VERSION
from workbench.models import Customer, CustomerAlias, CustomerEvent, IntakeCandidate, IntakeMappingRevision

from .test_workbooks import initialize_test_store, uploaded


class EnterpriseWorkbookCustomerCandidateTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        extra = Permission.objects.filter(content_type__app_label="workbench",
                                          codename__in=("add_customerevent", "add_customeralias", "change_customeralias"))
        cls.owner, cls.peer, cls.readonly, cls.factory, cls.reader = [
            User.objects.create_user(f"customer-bridge-{role}") for role in ("owner", "peer", "readonly", "factory", "reader")
        ]
        for user in (cls.owner, cls.peer, cls.readonly, cls.factory):
            user.groups.add(owners)
        for user in (cls.owner, cls.peer, cls.factory):
            user.user_permissions.add(*extra)
        cls.reader.user_permissions.add(Permission.objects.get(content_type__app_label="workbench", codename="view_customer"))
        cls.factory.groups.add(Group.objects.create(name="工厂登记员"))

    def setUp(self):
        super().setUp()
        scratch = TemporaryDirectory(prefix="tl-customer-workbook-")
        self.addCleanup(scratch.cleanup)
        data = Path(scratch.name).resolve()
        staged = override_settings(TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data),
                                   MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static")
        staged.enable()
        self.addCleanup(staged.disable)
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)

    @staticmethod
    def workbook(party="客户甲"):
        book = Workbook()
        sheet = book.active
        sheet.title = "内部工作表"
        sheet.append([party, "QA-SECRET-REF", 1763.25, "CNY", "仅来源可见的备注"])
        sheet.append(["新客户名称", "NEW-REF"])
        output = BytesIO()
        book.save(output)
        return output.getvalue()

    def post(self, client, url, fields):
        return client.post(url, {**fields, "csrfmiddlewaretoken": client.cookies["csrftoken"].value})

    def source(self, client, content, name="客户业务表.xlsx"):
        listing = reverse("enterprise-workbench-sources")
        self.assertEqual(client.get(listing).status_code, 200)
        return self.post(client, listing, {"workbook": uploaded(name, content)}).url + "?tab=fields&type=commercial_source"

    def generate(self, client, url, previous=0, party="1:A1", commercial_role=None):
        if commercial_role is None:
            raise AssertionError("commercial_role must be explicit in the fixture")
        values = {"party_text": party, "document_reference": "1:B1",
                  "unit_price": "1:C1", "currency": "1:D1", "notes": "1:E1"}
        fields = {f"field_{field}": values.get(field, "") for field in FIELD_SCHEMAS["commercial_source"]}
        saved = self.post(client, url, {"action": "save", "revision": str(previous), **fields,
                                       "commercial_role": commercial_role, "price_nature": "unknown"})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.post(client, saved.url, {"action": "candidate", "revision": str(previous + 1)}).status_code, 302)
        return saved.url

    def send(self, client, url, revision="1", confirm="yes"):
        return self.post(client, url, {"action": "send_customer", "revision": revision, "confirm_customer": confirm})

    def queue_url(self, candidate=None):
        url = reverse("enterprise-workbench-customer-candidates")
        return url + f"?candidate={candidate.pk}" if candidate else url

    def test_explicit_send_then_confirm_alias_and_record_without_leaking_workbook_details(self):
        url = self.generate(self.client, self.source(self.client, self.workbook()), commercial_role="sales_or_pricing")
        self.assertContains(self.client.get(url), 'data-testid="workbook-send-customer"')
        self.assertNotContains(self.client.get(self.queue_url()), "QA-SECRET-REF")
        self.assertEqual(self.client.post(url, {"action": "send_customer", "revision": "1", "confirm_customer": "yes"}).status_code, 403)
        self.assertEqual(self.send(self.client, url, confirm="no").status_code, 400)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())
        response = self.send(self.client, url)
        self.assertEqual(response.url, url)
        self.assertContains(self.client.get(response.url), 'data-testid="workbook-customer-sent"')
        self.assertEqual(self.send(self.client, url).url, url)
        handoff = WorkbookCustomerCandidate.objects.get()
        candidate = handoff.candidate
        self.assertEqual(IntakeCandidate.objects.count(), 1)
        self.assertEqual(IntakeMappingRevision.objects.count(), 1)
        self.assertEqual(candidate.candidate_type, IntakeCandidate.ENTERPRISE_CUSTOMER_SOURCE)
        self.assertEqual(candidate.typed_payload, handoff.source.typed_payload)
        self.assertEqual(candidate.provenance, handoff.source.provenance)
        self.assertFalse(Customer.objects.exists())
        self.assertFalse(CustomerAlias.objects.exists())
        self.assertFalse(CustomerEvent.objects.exists())

        review = self.client.get(self.queue_url(candidate))
        self.assertContains(review, "QA-SECRET-REF")
        self.assertContains(review, "返回工作簿来源")
        for secret in ("1763.25", "内部工作表", "仅来源可见的备注", "客户业务表.xlsx"):
            self.assertNotContains(review, secret)
        existing = Customer.objects.create(display_name="已有客户")
        event_url = reverse("enterprise-workbench-customer-record-event", args=[candidate.pk])
        event = {"event_type": "quotation", "occurred_on": timezone.localdate().isoformat()}
        self.assertEqual(self.post(self.client, event_url, event).status_code, 302)
        pending = CustomerAlias.objects.get()
        self.assertEqual(pending.decision, CustomerAlias.Decision.SUGGESTED)
        self.assertFalse(CustomerEvent.objects.exists())
        with override_settings(ROOT_URLCONF="config.urls"):
            legacy = Client()
            denied = legacy.post(f"/api/customer-aliases/{pending.pk}/decision",
                                 data={"decision": "confirm", "customer_id": existing.pk},
                                 content_type="application/json")
            self.assertEqual(denied.status_code, 404)
        alias_url = reverse("enterprise-workbench-customer-decide-alias", args=[candidate.pk])
        self.assertEqual(self.post(self.client, alias_url, {"alias_id": pending.pk, "decision": "confirm", "customer_id": existing.pk}).status_code, 302)
        self.assertFalse(CustomerEvent.objects.exists())
        self.assertEqual(self.post(self.client, event_url, event).status_code, 302)
        self.assertEqual(self.post(self.client, event_url, event).status_code, 302)
        recorded = CustomerEvent.objects.get()
        self.assertEqual(recorded.customer_id, existing.pk)
        self.assertEqual(recorded.source_candidate_id, candidate.pk)

        detail = reverse("enterprise-workbench-customer-detail", args=[existing.pk])
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        page = peer.get(detail)
        self.assertContains(page, "已有客户")
        self.assertEqual([row["event_type"] for row in page.context["events"]], ["quotation"])
        for secret in ("QA-SECRET-REF", "1763.25", "内部工作表", "仅来源可见的备注", candidate.pk):
            self.assertNotContains(page, secret)
        reader = EmailVerifiedClient()
        reader.force_login(self.reader)
        self.assertEqual(reader.get(detail).status_code, 403)
        directory = reader.get(reverse("enterprise-workbench-customers"))
        self.assertContains(directory, "已有客户")
        self.assertNotContains(directory, "QA-SECRET-REF")
        with override_settings(ROOT_URLCONF="config.urls"):
            legacy = Client()
            saved = legacy.get(f"/api/customers/{existing.pk}").json()["customer"]["events"][0]
            self.assertEqual(saved["event_type"], "quotation")
            self.assertEqual(saved["payload"], {})
            self.assertEqual(saved["source_refs"], {})
            self.assertIsNone(saved["source_candidate_id"])
            self.assertNotContains(legacy.get(f"/customers/{existing.pk}"), candidate.pk)
            self.assertNotContains(legacy.get("/api/intake/candidates"), candidate.pk)
            self.assertFalse(legacy.get(f"/api/intake/candidates/{candidate.pk}").json()["ok"])
            self.assertFalse(legacy.post("/api/customer-events/from-candidate", data={**event, "candidate_id": candidate.pk},
                                        content_type="application/json").json()["ok"])

    def test_changed_source_bytes_do_not_create_a_bridge(self):
        url = self.generate(self.client, self.source(self.client, self.workbook()), commercial_role="sales_or_pricing")
        from django.conf import settings
        source = WorkbookImport.objects.get().source
        original = settings.TRADELOOM_INTAKE_ROOT / "objects" / source.storage_key
        content = original.read_bytes()
        original.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
        self.assertEqual(self.send(self.client, url).status_code, 503)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())
        self.assertFalse(IntakeCandidate.objects.exists())

    def test_shared_snapshot_workbooks_remain_private_and_legacy_latest_is_unchanged(self):
        data = self.workbook()
        first = self.generate(self.client, self.source(self.client, data), commercial_role="sales_or_pricing")
        self.assertEqual(self.send(self.client, first).status_code, 302)
        original = WorkbookCustomerCandidate.objects.get().candidate
        peer = EmailVerifiedClient(enforce_csrf_checks=True)
        peer.force_login(self.peer)
        second = self.generate(peer, self.source(peer, data, "另一个工作簿.xlsx"), party="1:A2",
                               commercial_role="sales_or_pricing")
        self.assertEqual(self.send(peer, second).status_code, 302)
        peer_candidate = WorkbookCustomerCandidate.objects.get(source__mapping__workbook__owner=self.peer).candidate
        self.assertNotEqual(original.pk, peer_candidate.pk)
        self.assertEqual(original.mapping_revision.snapshot_id, peer_candidate.mapping_revision.snapshot_id)
        self.assertEqual(WorkbookImport.objects.count(), 2)
        self.assertEqual(self.send(peer, first).status_code, 404)
        self.assertEqual(peer.get(self.queue_url(original)).status_code, 404)
        self.assertEqual(self.client.get(self.queue_url(peer_candidate)).status_code, 404)
        event = {"event_type": "quotation", "occurred_on": timezone.localdate().isoformat()}
        url = reverse("enterprise-workbench-customer-record-event", args=[original.pk])
        self.assertEqual(self.post(peer, url, event).status_code, 404)
        self.assertEqual(self.post(peer, reverse("enterprise-workbench-customer-decide-alias", args=[original.pk]), {
            "alias_id": uuid4().hex, "decision": "reject",
        }).status_code, 404)

        old_payload = {**original.typed_payload, "fields": {"party_text": [
            {"state": "present", "type": "text", "value": "独立旧版客户"},
        ]}}
        legacy = IntakeMappingRevision.objects.create(
            snapshot=original.mapping_revision.snapshot, source_sha256=original.source_sha256,
            schema_version=1, candidate_type="commercial_source", revision=1, mapping={}, mapping_sha256="0" * 64,
            idempotency_key=uuid4().hex,
        )
        IntakeCandidate.objects.create(mapping_revision=legacy, source_sha256=original.source_sha256,
                                       schema_version=1, candidate_type="commercial_source", typed_payload=old_payload,
                                       idempotency_key=uuid4().hex)
        self.assertContains(self.client.get(self.queue_url()), "独立旧版客户")
        self.assertContains(self.client.get(self.queue_url(original)), "客户甲")
        self.assertContains(peer.get(self.queue_url(peer_candidate)), "新客户名称")

        next_url = self.generate(self.client, first, previous=1, party="1:A2", commercial_role="sales_or_pricing")
        self.assertEqual(self.send(self.client, first).status_code, 409)
        self.assertNotContains(self.client.get(first), 'data-testid="workbook-send-customer"')
        self.assertEqual(self.client.get(self.queue_url(original)).status_code, 404)
        self.assertEqual(self.post(self.client, url, event).status_code, 409)
        self.assertEqual(self.send(self.client, next_url, revision="2").status_code, 302)
        self.assertContains(self.client.get(self.queue_url()), "独立旧版客户")
        self.assertContains(peer.get(self.queue_url(peer_candidate)), "新客户名称")
        self.assertFalse(CustomerAlias.objects.exists())

    def test_factory_readonly_and_unclassified_supplier_cannot_queue(self):
        for user in (self.factory, self.reader):
            client = EmailVerifiedClient()
            client.force_login(user)
            endpoint = reverse("enterprise-workbench-source-detail", args=[uuid4()]) + "?tab=fields&type=commercial_source"
            self.assertEqual(client.post(endpoint, {"action": "send_customer", "revision": "1", "confirm_customer": "yes"}).status_code, 403)
        readonly = EmailVerifiedClient(enforce_csrf_checks=True)
        readonly.force_login(self.readonly)
        url = self.generate(readonly, self.source(readonly, self.workbook("供应商乙")), commercial_role="unknown")
        readonly_page = readonly.get(url)
        self.assertNotContains(readonly_page, 'data-testid="workbook-send-customer"')
        self.assertNotContains(readonly_page, 'data-testid="workbook-customer-role-required"')
        self.assertEqual(self.send(readonly, url).status_code, 403)
        unknown = self.generate(self.client, self.source(self.client, self.workbook("未判定供应商")), commercial_role="unknown")
        unknown_page = self.client.get(unknown)
        self.assertNotContains(unknown_page, 'data-testid="workbook-send-customer"')
        self.assertContains(unknown_page, 'data-testid="workbook-customer-role-required"')
        unknown_candidate = WorkbookPlanSourceCandidate.objects.order_by("-pk").first()
        self.assertNotIn("semantics", unknown_candidate.mapping.mapping)
        denied = self.send(self.client, unknown)
        self.assertEqual(denied.status_code, 422)
        self.assertContains(denied, "角色设为销售或报价业务", status_code=422)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())
        self.assertFalse(IntakeCandidate.objects.exists())
        self.assertFalse(can_send(SimpleNamespace(typed_payload={"fields": {"party_text": [
            {"state": "present", "type": "text", "value": "往来方甲"},
        ]}})))

        procurement = self.generate(self.client, self.source(self.client, self.workbook("供应商乙")),
                                    commercial_role="procurement")
        self.assertNotContains(self.client.get(procurement), 'data-testid="workbook-send-customer"')
        procurement_denied = self.send(self.client, procurement)
        self.assertEqual(procurement_denied.status_code, 422)
        self.assertContains(procurement_denied, "已确认属于采购单据", status_code=422)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())
        self.assertFalse(Customer.objects.exists())
        self.assertFalse(CustomerAlias.objects.exists())
        self.assertFalse(CustomerEvent.objects.exists())

    def test_existing_unknown_handoff_remains_readable_and_idempotent(self):
        url = self.generate(self.client, self.source(self.client, self.workbook()), commercial_role="unknown")
        source = WorkbookPlanSourceCandidate.objects.get()
        key = f"enterprise:customer-source:{source.pk}"
        private_revision = IntakeMappingRevision.objects.create(
            snapshot=source.mapping.snapshot, source_sha256=source.mapping.snapshot.source.sha256,
            schema_version=SCHEMA_VERSION, candidate_type=IntakeCandidate.ENTERPRISE_CUSTOMER_SOURCE,
            revision=1, mapping=source.mapping.mapping, mapping_sha256=source.mapping.mapping_sha256,
            idempotency_key=key, actor=IntakeCandidate.ENTERPRISE_CUSTOMER_SOURCE,
        )
        existing = IntakeCandidate.objects.create(
            mapping_revision=private_revision, source_sha256=source.mapping.snapshot.source.sha256,
            candidate_type=IntakeCandidate.ENTERPRISE_CUSTOMER_SOURCE, schema_version=SCHEMA_VERSION,
            typed_payload=source.typed_payload, provenance=source.provenance,
            idempotency_key=key, actor=IntakeCandidate.ENTERPRISE_CUSTOMER_SOURCE,
        )
        WorkbookCustomerCandidate.objects.create(source=source, candidate=existing)

        page = self.client.get(url)
        self.assertContains(page, 'data-testid="workbook-customer-sent"')
        self.assertNotContains(page, 'data-testid="workbook-send-customer"')
        self.assertContains(self.client.get(self.queue_url(existing)), "客户甲")
        response = self.send(self.client, url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, url)
        self.assertEqual(WorkbookCustomerCandidate.objects.count(), 1)
        self.assertEqual(IntakeCandidate.objects.count(), 1)
