from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import uuid4

from django.contrib.auth.models import Group, Permission, User
from django.db import connections
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.models import (
    WorkbookCandidateLink, WorkbookCustomerCandidate, WorkbookFieldMapping, WorkbookImport,
    WorkbookPlanSourceCandidate, WorkbookProductionCandidate,
)
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.workbook_plan_sources import plan_source_choices
from workbench.intake.mapping import build_mapping
from workbench.intake.schemas import FIELD_SCHEMAS, MappingError
from workbench.models import (
    ErpNextDraftOperation, IntakeCandidate, IntakeMappingRevision, IntakeSourceVersion, Product, ProductRevision,
    ProductionRequirementDraft, PurchasePlan, WorkbookSnapshot,
)

from .test_workbooks import initialize_test_store, uploaded


def source_book(order_reference="合成来源单号"):
    book = Workbook()
    sheet = book.active
    sheet.title = "生产订单"
    sheet["A1"] = order_reference
    sheet["B1"] = 12.5
    sheet["C1"] = date(2026, 11, 30)
    sheet["D1"] = "=2+3"
    sheet["M21"] = "窗格外坐标"
    book.create_sheet("规格")["A1"] = "蓝色样件"
    content = BytesIO()
    book.save(content)
    return content.getvalue()


class EnterpriseCandidateLinkConcurrencyTests(TransactionTestCase):
    def test_opposite_retries_from_one_workbook_create_one_decision(self):
        owner = User.objects.create_user("concurrent-links-owner")
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        owner.groups.add(owners)
        source = IntakeSourceVersion.objects.create(
            sha256="a" * 64, storage_key="fixture", original_name="并发.xlsx", byte_size=1,
        )
        workbook = WorkbookImport.objects.create(owner=owner, source=source, display_name="并发.xlsx")
        snapshot = WorkbookSnapshot.objects.create(source=source, parser_version="fixture", status="ready")
        ids = []
        for revision in (1, 2):
            mapping = WorkbookFieldMapping.objects.create(
                workbook=workbook, snapshot=snapshot, revision=revision, mapping={}, mapping_sha256="b" * 64,
            )
            WorkbookProductionCandidate.objects.create(mapping=mapping, typed_payload={}, provenance={})
            ids.append(mapping.pk)
        url = reverse("enterprise-workbench-source-detail", args=[workbook.pk]) + "?tab=links"
        barrier = Barrier(2, timeout=15)
        request_id = uuid4()

        def submit(pair):
            try:
                client = EmailVerifiedClient()
                client.force_login(owner)
                barrier.wait()
                return client.post(url, {
                    "left": pair[0], "right": pair[1], "request_id": request_id,
                    "decision": "confirmed", "reason": "并发判断",
                }).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(submit, (ids, ids[::-1]))), [302, 302])
        self.assertEqual(list(WorkbookCandidateLink.objects.values_list("left_id", "right_id")), [tuple(ids)])


class EnterpriseSourceFieldTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        cls.owner, cls.peer, cls.registrar, cls.ops = [
            User.objects.create_user(f"source-field-{name}") for name in ("owner", "peer", "registrar", "ops")
        ]
        for user in (cls.owner, cls.peer, cls.registrar, cls.ops):
            user.groups.add(owners)
        cls.registrar.groups.add(Group.objects.create(name="工厂登记员"))
        cls.ops.groups.add(Group.objects.create(name="服务运维员"))

    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name).resolve()
        self.root = initialize_test_store(self.data)
        settings = override_settings(
            TRADELOOM_DATA_ROOT=self.data, TRADELOOM_INTAKE_ROOT=self.root,
            MEDIA_ROOT=self.data / "media", STATIC_ROOT=self.data / "static",
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.client.force_login(self.owner)
        self.source_list = reverse("enterprise-workbench-sources")
        self.content = source_book()

    def upload(self, client=None, name="生产指令.xlsx"):
        client = client or self.client
        listing = client.get(self.source_list)
        return client.post(self.source_list, {
            "workbook": uploaded(name, self.content), "csrfmiddlewaretoken": listing.cookies["csrftoken"].value,
        }).url

    def mapping_form(self, revision=0, *, candidate_type="production_instruction", **fields):
        return {
            "action": "save", "revision": str(revision),
            **{f"field_{name}": fields.get(name, "") for name in FIELD_SCHEMAS[candidate_type]},
        }

    def test_mapping_reads_once_per_selected_sheet_and_preserves_reference_order(self):
        self.upload()
        snapshot = WorkbookSnapshot.objects.select_related("source").get(status="ready")
        first = {"sheet_index": 1, "coordinate": "a1"}
        second = {"sheet_index": 2, "coordinate": "A1"}
        payload = {
            "schema_version": 1, "candidate_type": "production_instruction",
            "source_sha256": snapshot.source.sha256, "expected_revision": 0,
            "fields": {
                "description": {"cells": [second, first, second]},
                "color": {"cells": [second]},
                "quantity": {"cells": [{"sheet_index": 1, "coordinate": "B1"}]},
            },
        }
        # One sheet list, one image list and one cell query per selected sheet.
        with self.assertNumQueries(4):
            candidate, sources = build_mapping(snapshot, payload)
        self.assertEqual([v["value"] for v in candidate["fields"]["description"]],
                         ["蓝色样件", "合成来源单号", "蓝色样件"])
        self.assertEqual(candidate["fields"]["color"][0]["value"], "蓝色样件")
        self.assertEqual(candidate["fields"]["quantity"][0]["value"], "12.5")
        self.assertEqual([(r["sheet_index"], r["coordinate"]) for r in sources["description"]],
                         [(2, "A1"), (1, "A1"), (2, "A1")])
        payload["fields"] = {"description": {"cells": [first] * 50}}
        with self.assertNumQueries(3):
            candidate, sources = build_mapping(snapshot, payload)
        self.assertEqual(len(sources["description"]), 50)
        missing = {"sheet_index": 1, "coordinate": "Z99"}
        invalid = {"sheet_index": 1, "coordinate": "A0"}
        for points, code in (([missing, invalid], "source_cell_not_found"), ([invalid, missing], "invalid_source_cell")):
            with self.subTest(code=code), self.assertRaises(MappingError) as error:
                payload["fields"] = {"description": {"cells": points}}
                build_mapping(snapshot, payload)
            self.assertEqual(error.exception.code, code)

    def test_link_saved_workbook_candidates_privately_with_append_only_history(self):
        def candidate(client, name):
            path = self.upload(client, name)
            fields = path + "?tab=fields"
            self.assertEqual(client.post(fields, self.mapping_form(source_order_reference="1:A1")).status_code, 302)
            self.assertEqual(client.post(fields, {"action": "candidate", "revision": "1"}).status_code, 302)
            return path, WorkbookProductionCandidate.objects.latest("pk").mapping_id

        path, left = candidate(self.client, "来源.xlsx")
        self.assertContains(self.client.get(path), "核对与关联")
        self.content = source_book() + b"second"
        target_path, right = candidate(self.client, "对照.xlsx")
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        _, private = candidate(peer, "另一账号.xlsx")
        url = path + "?tab=links"
        reverse_url = target_path + "?tab=links"
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(url)
        self.assertContains(page, "对照.xlsx")
        self.assertContains(page, 'data-business-iframe="true"')
        self.assertNotContains(page, 'class="sidebar"')
        self.assertNotContains(page, "产品资料整理由本地程序执行")
        self.assertNotContains(page, "另一账号.xlsx")
        self.assertNotContains(page, "合成来源单号")
        post = {"left": left, "right": right, "decision": "suggested", "reason": "对照理由", "request_id": uuid4()}
        self.assertEqual(client.post(url, post).status_code, 403)
        post["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        self.assertEqual(client.post(url, {**post, "right": private}).status_code, 404)
        self.assertEqual(client.post(url, {**post, "right": left}).status_code, 400)
        self.assertEqual(client.post(url, {**post, "decision": "merged"}).status_code, 400)
        self.assertEqual(client.post(url, {**post, "reason": " "}).status_code, 400)
        self.assertEqual(client.post(url, {**post, "left": right, "right": left}).status_code, 404)
        self.assertRedirects(client.post(url, post), url)
        self.assertRedirects(client.post(reverse_url, {**post, "left": right, "right": left}), reverse_url)
        self.assertEqual(WorkbookCandidateLink.objects.count(), 1)
        changed = {**post, "decision": "confirmed", "reason": "复核理由"}
        self.assertEqual(client.post(url, changed).status_code, 409)
        self.assertRedirects(client.post(url, {**changed, "request_id": uuid4()}), url)
        for audit_url in (url, reverse_url):
            rendered = client.get(audit_url)
            self.assertContains(rendered, "对照理由")
            self.assertContains(rendered, "复核理由")
            self.assertLess(rendered.content.index("复核理由".encode()), rendered.content.index("对照理由".encode()))
        self.assertEqual(peer.get(url).status_code, 404)
        self.assertEqual(peer.post(url, post).status_code, 404)
        self.assertEqual(Client().get(url).status_code, 302)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.get(url).status_code, 302)
        self.assertEqual(unverified.post(url, post).status_code, 302)
        for name in ("registrar", "ops"):
            forbidden = EmailVerifiedClient()
            forbidden.force_login(getattr(self, name))
            self.assertEqual(forbidden.get(url).status_code, 403)
            self.assertEqual(forbidden.post(url, post).status_code, 403)
        self.assertEqual(client.get(url + "&history_page=1&history_page=2").status_code, 400)
        for number in range(20):
            self.assertEqual(client.post(url, {
                **post, "decision": "rejected", "reason": f"历史记录 {number}", "request_id": uuid4(),
            }).status_code, 302)
        self.assertNotContains(client.get(url), "对照理由")
        self.assertContains(client.get(url + "&history_page=2"), "对照理由")
        self.assertNotContains(client.get(url + "&history_page=2"), "重新核对这两条候选")
        review = client.get(reverse_url)
        self.assertContains(review, "本组最新判断 · 否决此关联", count=1)
        self.assertContains(review, "重新核对这两条候选", count=1)
        latest = review.context["history"][0]
        self.assertEqual((latest["source"].pk, latest["target"].pk), (right, left))
        for path in (latest["source_url"], latest["target_url"]):
            self.assertContains(client.get(path), "A1")
        recheck = {**post, "left": right, "right": left, "request_id": latest["request_id"],
                   "decision": "confirmed", "reason": "已核对双方原表"}
        for attempt in range(2):
            self.assertRedirects(client.post(reverse_url, recheck), reverse_url)
        self.assertEqual(WorkbookCandidateLink.objects.count(), 23)
        reopened = client.get(url)
        self.assertContains(reopened, "本组最新判断 · 确认关联判断", count=1)
        self.assertContains(reopened, "已核对双方原表", count=1)
        self.assertContains(reopened, "历史判断 · 否决此关联", count=19)
        self.assertContains(reopened, "历史记录 19", count=1)

    def test_owner_upload_choose_cells_save_reload_generate_and_reopen(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        overview = client.get(reverse("enterprise-workbench-overview"))
        self.assertContains(overview, "核对来源与生产要求")
        self.assertContains(overview, f'href="{self.source_list}"')
        path = self.upload(client)
        self.assertContains(client.get(path), "字段核对")
        self.assertNotContains(client.get(path), "窗格外坐标")
        fields_path = path + "?tab=fields"
        review = client.get(fields_path)
        self.assertContains(review, 'data-intake-map-cell="1:A1"')
        self.assertContains(review, "enterprise-source-fields.js")
        for action in ("start", "apply", "cancel"):
            self.assertContains(review, f"data-intake-range-{action}", count=1)
        self.assertContains(client.get(fields_path + "&sheet=2"), "蓝色样件")
        self.assertContains(client.get(fields_path + "&row=21&column=13"), 'data-intake-map-cell="1:M21"')
        self.assertNotContains(review, "/api/intake/")
        data = self.mapping_form(
            source_order_reference="1:a1", quantity="1:B1\n1:D1", due_date="1:C1", description="2:A1",
        )
        self.assertEqual(client.post(fields_path, data).status_code, 403)
        csrf = client.cookies["csrftoken"].value
        data["csrfmiddlewaretoken"] = csrf
        saved = client.post(fields_path, data)
        revision_url = fields_path + "&mapping=1"
        self.assertEqual(saved.url, revision_url)
        self.assertContains(client.get(revision_url), "生成待确认候选")
        self.assertContains(client.get(revision_url), "1:A1")
        self.assertEqual(client.post(fields_path, data).url, revision_url)
        self.assertEqual(WorkbookFieldMapping.objects.count(), 1)
        candidate_form = {"action": "candidate", "revision": "1"}
        self.assertEqual(client.post(revision_url, candidate_form).status_code, 403)
        candidate_form["csrfmiddlewaretoken"] = csrf
        result = client.post(revision_url, candidate_form, follow=True)
        self.assertContains(result, "待确认的生产指令候选已生成")
        self.assertContains(result, "公式缓存为空")
        self.assertContains(result, "12.5")
        self.assertContains(result, "2026-11-30")
        self.assertNotContains(result, "生成待确认候选")
        reopened = client.get(revision_url)
        self.assertContains(reopened, 'data-testid="intake-production-candidate"')
        self.assertContains(reopened, "蓝色样件")
        payload = WorkbookProductionCandidate.objects.get()
        self.assertEqual(payload.typed_payload["fields"]["quantity"], [
            {"state": "present", "type": "decimal", "value": "12.5"},
            {"state": "formula_cache_empty", "type": "decimal", "value": None},
        ])
        self.assertEqual(payload.typed_payload["semantics"]["historical_or_reference"], "unconfirmed")
        source = payload.provenance["description"][0]
        self.assertEqual((source["sheet_index"], source["sheet_title"], source["coordinate"]), (2, "规格", "A1"))
        self.assertEqual(source["snapshot_id"], payload.mapping.snapshot_id)
        self.assertEqual(source["source_sha256"], payload.mapping.workbook.source.sha256)
        self.assertEqual(client.post(revision_url, candidate_form).url, revision_url)
        self.assertEqual(WorkbookProductionCandidate.objects.count(), 1)
        self.assertEqual(IntakeMappingRevision.objects.count(), 0)
        self.assertEqual(IntakeCandidate.objects.count(), 0)

    def test_product_identity_stays_in_private_workbook_staging(self):
        path = self.upload(name="合成产品.xlsx")
        self.assertContains(self.client.get(path + "?tab=fields"), 'data-testid="intake-type-product_identity"')
        url = path + "?tab=fields&type=product_identity"
        staged = self.client.get(url)
        for field, label in {
            "style_number": "款号", "description": "品名描述", "customer_item_code": "客户货号",
            "width": "幅宽", "width_unit": "幅宽单位", "color": "颜色", "roll_length": "卷长",
            "roll_length_unit": "卷长单位", "packing": "包装说明", "barcode": "条码",
        }.items():
            self.assertContains(staged, f'name="field_{field}"')
            self.assertContains(staged, f"<span>{label}（")

        form = self.mapping_form(candidate_type="product_identity", style_number="1:A1", width="1:B1", color="2:A1")
        saved = path + "?tab=fields&mapping=1&type=product_identity"
        self.assertRedirects(self.client.post(url, form), saved)
        self.assertRedirects(self.client.post(url, form), saved)
        generate = {"action": "candidate", "revision": "1"}
        self.assertRedirects(self.client.post(saved, generate), saved)
        self.assertRedirects(self.client.post(saved, generate), saved)
        product = WorkbookPlanSourceCandidate.objects.get()
        self.assertEqual(product.mapping.candidate_type, "product_identity")
        self.assertEqual(product.typed_payload["candidate_type"], "product_identity")
        self.assertEqual(product.typed_payload["fields"]["width"], [
            {"state": "present", "type": "decimal", "value": "12.5"},
        ])
        source = product.provenance["color"][0]
        self.assertEqual((source["sheet_index"], source["sheet_title"], source["coordinate"]), (2, "规格", "A1"))
        self.assertEqual(source["snapshot_id"], product.mapping.snapshot_id)
        self.assertEqual(source["source_sha256"], product.mapping.workbook.source.sha256)
        reopened = self.client.get(saved)
        self.assertContains(reopened, "产品身份候选")
        self.assertContains(reopened, "蓝色样件")
        self.assertNotContains(reopened, "送往客户候选")
        self.assertEqual(self.client.post(saved, {
            "action": "send_customer", "revision": "1", "confirm_customer": "yes",
        }).status_code, 403)

        self.assertEqual(plan_source_choices(self.owner.pk), [])
        self.content = source_book(order_reference="第二份合成单号")
        target = self.upload(name="合成生产参考.xlsx") + "?tab=fields"
        self.assertEqual(self.client.post(target, self.mapping_form(description="2:A1")).status_code, 302)
        self.assertEqual(self.client.post(target, generate).status_code, 302)
        production = WorkbookProductionCandidate.objects.get()
        links = path + "?tab=links"
        self.assertContains(self.client.get(links), "产品身份候选")
        self.assertContains(self.client.get(links), "合成生产参考.xlsx")
        link = {"left": product.mapping_id, "right": production.mapping_id, "decision": "suggested",
                "reason": "合成核对记录", "request_id": uuid4()}
        self.assertFalse(WorkbookCandidateLink.objects.exists())
        self.assertRedirects(self.client.post(links, link), links)
        self.assertContains(self.client.get(links), "合成核对记录")
        self.assertEqual(WorkbookCandidateLink.objects.get().owner, self.owner)
        for user, status in ((self.peer, 404), (self.registrar, 403)):
            client = EmailVerifiedClient()
            client.force_login(user)
            self.assertEqual(client.get(saved).status_code, status)
            self.assertEqual(client.post(saved, generate).status_code, status)
            self.assertEqual(client.get(links).status_code, status)
            self.assertEqual(client.post(links, link).status_code, status)

        self.assertEqual(WorkbookFieldMapping.objects.count(), 2)
        for model in (
            WorkbookCustomerCandidate, IntakeMappingRevision, IntakeCandidate, Product, ProductRevision,
            ProductionRequirementDraft, PurchasePlan, ErpNextDraftOperation,
        ):
            self.assertFalse(model.objects.exists(), model.__name__)

    def test_uploads_with_identical_bytes_do_not_share_owner_mapping_or_candidate(self):
        owner_path = self.upload()
        owner_fields = owner_path + "?tab=fields"
        self.assertEqual(self.client.post(owner_fields, self.mapping_form(description="1:A1")).status_code, 302)
        self.assertEqual(self.client.post(owner_fields, {"action": "candidate", "revision": "1"}).status_code, 302)
        peer_client = EmailVerifiedClient()
        peer_client.force_login(self.peer)
        peer_path = self.upload(peer_client, name="另一老板资料.xlsx")
        peer_fields = peer_path + "?tab=fields"
        self.assertNotEqual(peer_path, owner_path)
        self.assertEqual(peer_client.get(owner_fields + "&mapping=1").status_code, 404)
        self.assertEqual(peer_client.post(owner_fields, self.mapping_form(1, description="2:A1")).status_code, 404)
        self.assertEqual(peer_client.post(owner_fields, {"action": "candidate", "revision": "1"}).status_code, 404)
        self.assertNotContains(peer_client.get(peer_fields), "映射 v1")
        self.assertEqual(peer_client.post(peer_fields, self.mapping_form(description="2:A1")).status_code, 302)
        self.assertEqual(peer_client.post(peer_fields, {"action": "candidate", "revision": "1"}).status_code, 302)
        self.assertEqual(WorkbookImport.objects.values("source_id").distinct().count(), 1)
        self.assertEqual(WorkbookSnapshot.objects.count(), 1)
        self.assertEqual(list(WorkbookFieldMapping.objects.order_by("revision").values_list("revision", flat=True)), [1, 1])
        typed = {
            row.mapping.workbook.owner_id: row.typed_payload["fields"]["description"][0]["value"]
            for row in WorkbookProductionCandidate.objects.select_related("mapping__workbook")
        }
        self.assertEqual(typed, {self.owner.pk: "合成来源单号", self.peer.pk: "蓝色样件"})

    def test_source_version_input_failures_and_old_mapping_stays_readable(self):
        fields = self.upload() + "?tab=fields"
        for coordinate in ("not a cell", "1:A1\n1:a1", "1:XFD1048576", "3:A1", ""):
            self.assertEqual(self.client.post(fields, self.mapping_form(description=coordinate)).status_code, 422)
        self.assertEqual(WorkbookFieldMapping.objects.count(), 0)
        self.assertEqual(self.client.post(fields, self.mapping_form(description="1:A1")).status_code, 302)
        stale = self.client.post(fields, self.mapping_form(description="2:A1"))
        self.assertContains(stale, "字段映射已更新", status_code=409)
        self.assertEqual(self.client.post(fields, self.mapping_form(1, description="2:A1")).status_code, 302)
        old = self.client.get(fields + "&mapping=1")
        self.assertContains(old, "正在查看历史映射 v1")
        self.assertNotContains(old, "保存字段映射")
        self.assertNotContains(old, "data-intake-range-")
        self.assertNotContains(old, "data-intake-map-cell")
        self.assertEqual(self.client.post(fields, {"action": "candidate", "revision": "1"}).status_code, 409)
        self.assertEqual(self.client.post(fields, {"action": "candidate", "revision": "2"}).status_code, 302)
        self.assertEqual(WorkbookProductionCandidate.objects.count(), 1)

    def test_role_session_and_private_source_integrity(self):
        path = self.upload()
        fields = path + "?tab=fields"
        self.assertEqual(self.client.post(fields, self.mapping_form(description="1:A1")).status_code, 302)
        for user in (self.registrar, self.ops):
            self.client.force_login(user)
            self.assertEqual(self.client.get(fields).status_code, 403)
            self.assertEqual(self.client.post(fields, {"action": "candidate", "revision": "1"}).status_code, 403)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.get(fields).status_code, 302)
        self.client.force_login(self.owner)
        record = WorkbookImport.objects.get()
        file = self.root / "objects" / record.source.storage_key
        file.write_bytes(b"x" * len(self.content))
        self.assertEqual(self.client.get(fields).status_code, 503)
        self.assertEqual(self.client.post(fields, {"action": "candidate", "revision": "1"}).status_code, 503)
        self.assertFalse(WorkbookProductionCandidate.objects.exists())

    def test_commercial_source_reviewer_semantics_and_procurement_customer_guard(self):
        self.owner.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="workbench",
            codename__in=("add_customerevent", "add_customeralias", "change_customeralias"),
        ))
        path = self.upload(name="商业来源核对.xlsx")
        url = path + "?tab=fields&type=commercial_source"
        page = self.client.get(url)
        self.assertContains(page, 'data-testid="intake-commercial-semantics"')

        # 1. Default omitted/unknown preserves legacy mapping body and unknown semantics
        form_v1 = self.mapping_form(candidate_type="commercial_source", party_text="1:A1", unit_price="1:B1")
        self.assertRedirects(self.client.post(url, form_v1), path + "?tab=fields&mapping=1&type=commercial_source")
        m1 = WorkbookFieldMapping.objects.get(revision=1)
        self.assertNotIn("semantics", m1.mapping)
        self.assertEqual(self.client.post(url, {"action": "candidate", "revision": "1"}).status_code, 302)
        c1 = WorkbookPlanSourceCandidate.objects.get(mapping=m1)
        self.assertEqual(c1.typed_payload["semantics"]["commercial_role"], "unknown")
        self.assertEqual(c1.typed_payload["semantics"]["price_nature"], "unknown")
        unknown_role_page = self.client.get(url + "&mapping=1")
        self.assertNotContains(unknown_role_page, 'data-testid="workbook-send-customer"')
        self.assertContains(unknown_role_page, 'data-testid="workbook-customer-role-required"')

        # 2. Invalid semantics values and semantics on non-commercial types are rejected
        bad_sem = {**self.mapping_form(1, candidate_type="commercial_source", party_text="1:A1"), "commercial_role": "bogus"}
        self.assertEqual(self.client.post(url, bad_sem).status_code, 400)
        non_commercial = {**self.mapping_form(source_order_reference="1:A1"), "commercial_role": "procurement"}
        self.assertEqual(self.client.post(path + "?tab=fields", non_commercial).status_code, 400)

        # 3. Reviewer confirms procurement + purchase_cost -> persisted, displayed, and blocked from customer handoff
        form_v2 = {
            **self.mapping_form(1, candidate_type="commercial_source", party_text="1:A1", unit_price="1:B1"),
            "commercial_role": "procurement",
            "price_nature": "purchase_cost",
        }
        v2_url = path + "?tab=fields&mapping=2&type=commercial_source"
        self.assertRedirects(self.client.post(url, form_v2), v2_url)
        self.assertRedirects(self.client.post(v2_url, {"action": "candidate", "revision": "2"}), v2_url)
        c2 = WorkbookPlanSourceCandidate.objects.get(mapping__revision=2)
        self.assertEqual(c2.typed_payload["semantics"]["commercial_role"], "procurement")
        self.assertEqual(c2.typed_payload["semantics"]["price_nature"], "purchase_cost")
        rendered_v2 = self.client.get(v2_url)
        self.assertContains(rendered_v2, "单据角色：采购单据（供应商侧） · 价格性质：采购入库价")
        self.assertNotContains(rendered_v2, 'data-testid="workbook-send-customer"')
        denied_send = self.client.post(v2_url, {"action": "send_customer", "revision": "2", "confirm_customer": "yes"})
        self.assertContains(denied_send, "已确认属于采购单据（供应商侧），不能送往客户候选。", status_code=422)
        self.assertFalse(WorkbookCustomerCandidate.objects.exists())

        # 4. Reviewer confirms sales_or_pricing + reference_price -> persisted and eligible for customer handoff
        form_v3 = {
            **self.mapping_form(2, candidate_type="commercial_source", party_text="1:A1", unit_price="1:B1"),
            "commercial_role": "sales_or_pricing",
            "price_nature": "reference_price",
        }
        v3_url = path + "?tab=fields&mapping=3&type=commercial_source"
        self.assertRedirects(self.client.post(url, form_v3), v3_url)
        self.assertRedirects(self.client.post(v3_url, {"action": "candidate", "revision": "3"}), v3_url)
        c3 = WorkbookPlanSourceCandidate.objects.get(mapping__revision=3)
        self.assertEqual(c3.typed_payload["semantics"]["commercial_role"], "sales_or_pricing")
        self.assertEqual(c3.typed_payload["semantics"]["price_nature"], "reference_price")
        rendered_v3 = self.client.get(v3_url)
        self.assertContains(rendered_v3, "单据角色：销售/报价参考（客户侧） · 价格性质：参考售价")
        self.assertContains(rendered_v3, 'data-testid="workbook-send-customer"')
        self.assertRedirects(
            self.client.post(v3_url, {"action": "send_customer", "revision": "3", "confirm_customer": "yes"}),
            v3_url,
        )
        self.assertEqual(WorkbookCustomerCandidate.objects.get().source_id, c3.pk)
