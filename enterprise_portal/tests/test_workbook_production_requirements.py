from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.models import (
    WorkbookExecutionPlanRevision, WorkbookFieldMapping, WorkbookImport, WorkbookMaterialRevision,
    WorkbookPlanSourceCandidate, WorkbookProductionCandidate,
    WorkbookRequirementDraft, WorkbookRequirementNote, WorkbookRequirementRevision,
)
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.intake.schemas import FIELD_SCHEMAS
from workbench.models import ExecutionPlanRevision, IntakeCandidate, MaterialItem, ProductVariant, ProductionRequirementDraft, WorkbookSnapshot
from workbench.requirements.schemas import REQUIREMENT_FIELDS

from .test_workbooks import initialize_test_store, uploaded


CELLS = {
    "source_order_reference": "合成-001", "description": "样品描述", "specification": "小规格",
    "color": "红", "quantity": 100, "unit": "条", "packing": "装箱", "carton_count": 12,
    "barcode_requirement": "独立条码", "due_date": date(2026, 12, 1), "requirement_text": "合成要求",
    "pack_quantity": 10, "pack_unit": "箱",
}
SOURCE_COORDINATES = {name: chr(ord("A") + index) + "1" for index, name in enumerate(CELLS)}


def workbook_content(*, unit_value="条", material_code="QA-MAT-01"):
    book = Workbook()
    sheet = book.active
    sheet.title = "合成生产要求"
    for field, value in CELLS.items():
        if field != "unit" or unit_value is not None:
            sheet[SOURCE_COORDINATES[field]] = unit_value if field == "unit" else value
    sheet["E2"] = 200
    materials = book.create_sheet("物料")
    for row in [
        (material_code, 2, "件"), ("缺少目录的物料", 2, "件"), ("QA-MAT-01", 0, "件"),
        ("QA-MAT-01", "bad", "件"), ("QA-OFF-01", 2, "件"),
    ]:
        materials.append(row)
    result = BytesIO()
    book.save(result)
    return result.getvalue()


class EnterpriseProductionRequirementTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        group = Group.objects.get(name="企业老板")
        cls.owner, cls.peer, cls.registrar = [
            User.objects.create_user(f"req-test-{name}") for name in ("owner", "peer", "registrar")
        ]
        for user in (cls.owner, cls.peer, cls.registrar):
            user.groups.add(group)
        cls.registrar.groups.add(Group.objects.get(name="工厂登记员"))
        cls.group = group

    def setUp(self):
        super().setUp()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = Path(directory.name).resolve()
        root = initialize_test_store(data)
        settings = override_settings(
            TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=root,
            MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static",
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.content = workbook_content()
        self.client.force_login(self.owner)

    def build_candidate(self, client=None, *, multi_quantity=False, missing_unit=False, material_code="QA-MAT-01"):
        client = client or self.client
        endpoint = reverse("enterprise-workbench-sources")
        csrftoken = client.get(endpoint).cookies["csrftoken"].value
        content = self.content if not missing_unit and material_code == "QA-MAT-01" else workbook_content(
            unit_value=" " if missing_unit else "条", material_code=material_code,
        )
        record_url = client.post(endpoint, {
            "workbook": uploaded("生产.xlsx", content), "csrfmiddlewaretoken": csrftoken,
        }).url
        mapping_form = {
            "action": "save", "revision": "0", "csrfmiddlewaretoken": csrftoken,
            **{f"field_{name}": f"1:{SOURCE_COORDINATES[name]}"
               for name in FIELD_SCHEMAS["production_instruction"]},
        }
        if multi_quantity:
            mapping_form["field_quantity"] += "\n1:E2"
        fields_url = record_url + "?tab=fields"
        self.assertEqual(client.post(fields_url, mapping_form).status_code, 302)
        candidate = client.post(fields_url, {"action": "candidate", "revision": "1", "csrfmiddlewaretoken": csrftoken}, follow=True)
        self.assertContains(candidate, 'data-testid="intake-open-production-requirements"')
        return record_url + "?tab=requirements&mapping=1"

    def create_draft(self, endpoint, client=None, kind="new_demand"):
        client = client or self.client
        return client.post(endpoint, {
            "action": "draft", "record_kind": kind,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }, follow=True)

    def note_form(self, client=None):
        client = client or self.client
        return {
            "action": "note", "statement": SimpleUploadedFile("更正说明.txt", "说明\n核对后数量为120条\n样品改蓝\n".encode()),
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }

    def revision_form(self, revision, client=None):
        client = client or self.client
        return {
            "action": "save", "version": str(revision.revision),
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            **{f"field_{key}": value.get("name") if isinstance(value, dict) else value or ""
               for key, value in revision.fields.items()},
            **{f"{part}_{key}": "" for key in REQUIREMENT_FIELDS for part in ("evidence", "start", "end")},
        }

    def test_new_demand_typed_seed_note_corrections_version_history_and_confirm(self):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        url = self.build_candidate(client)
        self.assertContains(client.get(url), 'data-testid="intake-create-requirement"')
        self.assertEqual(client.post(url, {"action": "draft", "record_kind": "new_demand"}).status_code, 403)
        page = self.create_draft(url, client)
        self.assertContains(page, "新需求 · 版本 1")
        self.assertContains(page, 'list="material-reference-items"')
        self.assertContains(page, 'value="主控制器"')
        self.assertContains(page, '已停用')
        self.assertContains(page, '可选择物料或手工填写')
        self.assertContains(self.create_draft(url, client), "草稿已存在")
        self.assertEqual(self.create_draft(url, client, "historical_reference").status_code, 409)
        draft = WorkbookRequirementDraft.objects.get()
        first = draft.revisions.get(revision=1)
        self.assertEqual(first.fields["quantity"], "100")
        self.assertEqual(first.fields["due_date"], "2026-12-01")
        self.assertEqual(first.unresolved_fields, {})
        self.assertEqual(first.evidence["quantity"]["coordinate"], "E1")
        self.assertContains(client.post(url, self.note_form(client), follow=True), "文字依据已保存")
        self.assertContains(client.post(url, self.note_form(client), follow=True), "文字依据已存在")
        note = WorkbookRequirementNote.objects.get()
        changes = self.revision_form(first, client)
        changes.update(
            field_quantity="120", evidence_quantity=f"note:{note.pk}", start_quantity="2", end_quantity="2",
            field_color="蓝", evidence_color=f"note:{note.pk}", start_color="3", end_color="3",
        )
        self.assertContains(client.post(url, changes, follow=True), "已保存为新版本")
        update = draft.revisions.get(revision=2)
        self.assertEqual(update.fields["quantity"], "120")
        self.assertEqual(update.fields["color"], "蓝")
        self.assertEqual(update.unresolved_fields, {})
        self.assertEqual(update.evidence["quantity"], {
            "kind": "operator_statement", "note_id": note.pk, "line_start": 2, "line_end": 2,
        })
        self.assertEqual(update.evidence["due_date"], first.evidence["due_date"])
        self.assertContains(client.post(url, changes, follow=True), "该操作已保存")
        self.assertEqual(draft.revisions.count(), 2)
        old = client.get(url + "&version=1")
        self.assertContains(old, 'name="field_quantity" value="100"')
        self.assertNotContains(old, "保存为新版本")
        self.assertContains(client.get(url + f"&version=2&note={note.pk}&line=2"), "核对后数量为120条")
        confirm = {"action": "confirm", "version": "2", "unit_pair": "1",
                   "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        self.assertContains(client.post(url, confirm, follow=True), "此版本已确认（本地）")
        saved = draft.revisions.get(revision=3)
        self.assertEqual(saved.confirmed_unit_pair, {"unit": "条", "pack_unit": "箱"})
        self.assertEqual(saved.evidence, update.evidence)
        self.assertContains(client.get(url), "已按人工确认的单位对核验")
        self.assertContains(client.post(url, confirm, follow=True), "该操作已保存")
        self.assertEqual(draft.revisions.count(), 3)
        self.assertEqual(ProductionRequirementDraft.objects.count(), 0)
        self.assertEqual(IntakeCandidate.objects.count(), 0)

    def test_historical_unresolved_stale_and_exact_source_restoration(self):
        url = self.build_candidate()
        self.assertContains(self.create_draft(url, kind="historical_reference"), "历史参考 · 版本 1")
        draft = WorkbookRequirementDraft.objects.get()
        first = draft.revisions.get(revision=1)
        change = self.revision_form(first)
        self.assertEqual(self.client.post(url, {**change, "field_quantity": "-20"}).status_code, 422)
        self.assertContains(self.client.post(url, {**change, "field_quantity": "120"}, follow=True), "修改依据待补充")
        second = draft.revisions.get(revision=2)
        self.assertNotIn("quantity", second.evidence)
        self.assertEqual(self.client.post(url, {"action": "confirm", "version": "2"}).status_code, 409)
        self.assertEqual(self.client.post(url, {**change, "field_quantity": "130"}).status_code, 409)
        change = self.revision_form(second)
        missing = self.client.post(url, {**change, "evidence_quantity": "source"})
        self.assertContains(missing, "唯一有效的原始单元格值不一致", status_code=422)
        restored = self.client.post(url, {**change, "field_quantity": "100", "evidence_quantity": "source"}, follow=True)
        self.assertContains(restored, "已保存为新版本")
        third = draft.revisions.get(revision=3)
        self.assertEqual(third.unresolved_fields, {})
        self.assertEqual(third.evidence["quantity"], first.evidence["quantity"])
        self.assertContains(self.client.post(url, {"action": "confirm", "version": "3"}, follow=True), "历史参考 · 版本 4")
        self.assertIsNone(draft.revisions.get(revision=4).confirmed_unit_pair)

    def test_identical_workbooks_keep_each_draft_and_note_private(self):
        own_url = self.build_candidate(multi_quantity=True)
        self.assertContains(self.create_draft(own_url), "生产需求草稿已建立")
        owner_candidate = WorkbookProductionCandidate.objects.get()
        first = owner_candidate.requirement.revisions.get(revision=1)
        bad = self.client.post(own_url, {
            **self.revision_form(first), "field_quantity": "100", "evidence_quantity": "source",
        })
        self.assertContains(bad, "唯一有效的原始单元格值不一致", status_code=422)
        self.client.post(own_url, self.note_form())
        note = WorkbookRequirementNote.objects.get()
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        peer_url = self.build_candidate(peer)
        self.assertNotEqual(own_url, peer_url)
        self.assertEqual(peer.get(own_url).status_code, 404)
        self.assertEqual(peer.post(own_url, {"action": "confirm", "version": "1"}).status_code, 404)
        self.assertContains(self.create_draft(peer_url, peer), "生产需求草稿已建立")
        self.assertEqual(WorkbookSnapshot.objects.count(), 1)
        self.assertEqual(WorkbookRequirementDraft.objects.count(), 2)
        self.assertEqual(peer.get(peer_url + f"&note={note.pk}").status_code, 404)
        peer_revision = WorkbookRequirementRevision.objects.get(draft__candidate__mapping__workbook__owner=self.peer)
        bad = peer.post(peer_url, {
            **self.revision_form(peer_revision, peer), "field_quantity": "120",
            "evidence_quantity": f"note:{note.pk}", "start_quantity": "1", "end_quantity": "1",
        })
        self.assertContains(bad, "修改依据或行范围无效", status_code=422)
        self.assertEqual(WorkbookRequirementRevision.objects.count(), 2)

    def test_verified_owner_and_distinct_revocable_permissions(self):
        url = self.build_candidate()
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.get(url).status_code, 302)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.owner)
        self.assertContains(self.create_draft(url), "生产需求草稿已建立")
        confirm_perm = Permission.objects.get(content_type__app_label="enterprise_portal", codename="confirm_workbook_requirement")
        self.group.permissions.remove(confirm_perm)
        self.assertNotContains(self.client.get(url), "确认此版本")
        self.assertEqual(self.client.post(url, {"action": "confirm", "version": "1"}).status_code, 403)
        self.assertContains(self.client.get(url), "保存为新版本")
        edit_perm = Permission.objects.get(content_type__app_label="enterprise_portal", codename="edit_workbook_requirement")
        self.group.permissions.remove(edit_perm)
        self.assertNotContains(self.client.get(url), "保存为新版本")
        self.assertEqual(self.client.post(url, self.note_form()).status_code, 403)


    def pane(self, endpoint, *, tab, version=1):
        return endpoint.replace("tab=requirements", f"tab={tab}") + f"&version={version}"

    @staticmethod
    def seed_material_catalog():
        for code, disabled in (("QA-MAT-01", False), ("QA-OFF-01", True)):
            MaterialItem.objects.create(
                item_code=code, item_name=code, item_group="合成核料", stock_uom="件", disabled=disabled,
            )

    def plan_form(self, *, client=None, expected=0, code="QA-MAT-01"):
        client = client or self.client
        return {
            "action": "save", "expected": str(expected), "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            "requirement_refs": ["description", "quantity"], "m_description": [code, "合成材料二"],
            "m_quantity": ["2", "0"], "m_unit": ["件", "件"], "m_date": ["2026-12-01", ""],
            "m_refs": ["description,quantity", ""], "o_description": ["合成装配"], "o_sequence": ["1"],
            "o_refs": ["description"],
        }

    def test_confirmation_uses_material_version_seen_in_same_window(self):
        self.seed_material_catalog()
        self.client.force_login(self.owner)
        req = self.build_candidate()
        self.create_draft(req)
        url = self.pane(req, tab="materials")
        self.assertContains(self.client.get(req), 'name="material_version" value="0"')
        confirm = {"action": "confirm", "version": "1", "material_version": "0"}
        lines = {"action": "save", "expected": "0", "cells": "2:A1 2:B1 2:C1"}
        self.assertEqual(self.client.post(url, lines).status_code, 302)
        self.assertContains(self.client.post(req, confirm), "物料明细已更新", status_code=409)
        self.assertContains(self.client.get(req), 'name="material_version" value="1"')
        self.assertEqual(self.client.post(url, {**lines, "expected": "1", "cells": ""}).status_code, 302)
        self.assertContains(self.client.post(req, {**confirm, "material_version": "1"}),
                            "物料明细已更新", status_code=409)
        self.assertEqual(self.client.post(req, {**confirm, "material_version": "-1"}).status_code, 400)
        self.assertContains(self.client.get(req), 'name="material_version" value="2"')
        fresh = {**confirm, "material_version": "2"}
        self.assertEqual(self.client.post(req, fresh).status_code, 302)
        self.assertContains(self.client.post(req, fresh, follow=True), "该操作已保存")
        self.assertEqual(WorkbookRequirementRevision.objects.count(), 2)
        self.assertEqual(WorkbookRequirementRevision.objects.get(revision=2).material_revision.revision, 2)

    def test_confirm_rechecks_material_alias_disabled_status_and_units(self):
        self.seed_material_catalog()
        original = MaterialItem.objects.filter(item_code="QA-MAT-01")
        alternate = MaterialItem.objects.filter(item_code="QA-OFF-01")
        original.update(aliases=["样带"])
        req = self.build_candidate(material_code="样带")
        self.create_draft(req)
        url = self.pane(req, tab="materials")
        lines = {"action": "save", "expected": "0", "cells": "2:A1 2:B1 2:C1"}
        self.assertEqual(self.client.post(url, lines).status_code, 302)
        confirm = {"action": "confirm", "version": "1", "material_version": "1"}
        original.update(disabled=True)
        self.assertContains(self.client.post(req, confirm), "明细中的物料已停用", status_code=409)
        original.update(disabled=False, stock_uom="米")
        self.assertContains(self.client.post(req, {**confirm, "confirm_line_prompts": "1"}),
                            "物料匹配结果或单位已变化", status_code=409)
        original.update(stock_uom="件", aliases=[])
        alternate.update(disabled=False, aliases=["样带"])
        self.assertContains(self.client.post(req, confirm), "物料匹配结果或单位已变化", status_code=409)
        self.assertEqual(self.client.post(url, {**lines, "expected": "1"}).status_code, 302)
        self.assertEqual(self.client.post(req, {**confirm, "material_version": "2"}).status_code, 302)
        saved = WorkbookRequirementRevision.objects.get(revision=2)
        self.assertEqual(saved.material_revision.lines[0]["item_ref"]["name"], "QA-OFF-01")
        self.assertEqual(WorkbookMaterialRevision.objects.get(revision=1).lines[0]["item_ref"]["name"], "QA-MAT-01")

    def test_material_stored_workbook_evidence_and_authoritative_confirmation_gate(self):
        self.seed_material_catalog()
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        req = self.build_candidate(client)
        self.assertContains(self.create_draft(req, client), "生产需求草稿已建立")
        url = self.pane(req, tab="materials")
        self.assertContains(client.get(req), 'data-testid="intake-open-material-lines"')
        data = {"action": "save", "expected": "0", "cells": "2:A2 2:B2 2:C2"}
        self.assertEqual(client.post(url, data).status_code, 403)
        data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        self.assertContains(client.post(url, data, follow=True), "阻断 1 行")
        self.assertContains(client.post(url, data, follow=True), "该物料明细已保存")
        self.assertContains(client.get(req), "物料明细仍有阻断问题")
        confirm = {"action": "confirm", "version": "1", "csrfmiddlewaretoken": data["csrfmiddlewaretoken"]}
        self.assertContains(client.post(req, confirm), "物料明细仍有阻断问题", status_code=409)
        self.assertEqual(client.post(url, {**data, "cells": "2:A1 2:B1 2:C1"}).status_code, 409)
        self.assertEqual(client.post(url, {**data, "expected": "1", "cells": "2:A4 2:B4 2:C4"}).status_code, 422)
        ready = {**data, "expected": "1", "cells": "2:A1 2:B1 2:C1"}
        self.assertContains(client.post(url, ready, follow=True), "阻断 0 行")
        revision = WorkbookMaterialRevision.objects.get(revision=2)
        row = revision.lines[0]
        self.assertEqual((row["material"], row["quantity"], row["unit"]), ("QA-MAT-01", "2", "件"))
        self.assertEqual([row["source"][name]["coordinate"] for name in ("material", "quantity", "unit")], ["A1", "B1", "C1"])
        self.assertEqual(row["source"]["quantity"]["sheet_index"], 2)
        self.assertContains(client.post(req, confirm, follow=True), "此版本已确认（本地）")
        frozen = WorkbookRequirementRevision.objects.get(revision=2)
        self.assertEqual(frozen.material_revision_id, revision.pk)
        confirmed_materials = self.pane(req, tab="materials", version=2)
        self.assertContains(client.get(confirmed_materials), "明细版本 2")
        self.assertNotContains(client.get(confirmed_materials), "保存物料明细")
        self.assertEqual(client.post(confirmed_materials, {**ready, "expected": "2"}).status_code, 409)
        self.assertEqual(WorkbookMaterialRevision.objects.count(), 2)

    def test_confirmed_version_plan_proposals_resolution_history_and_repeat(self):
        self.seed_material_catalog()
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        req = self.build_candidate(client)
        self.create_draft(req, client, "historical_reference")
        pending_plan = self.pane(req, tab="plans")
        self.assertNotContains(client.get(pending_plan), "追加保存计划草稿")
        self.assertEqual(client.post(pending_plan, self.plan_form(client=client)).status_code, 409)
        confirm = {"action": "confirm", "version": "1", "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        self.assertContains(client.post(req, confirm, follow=True), "历史参考 · 版本 2")
        url = self.pane(req, tab="plans", version=2)
        page = client.get(url)
        self.assertContains(page, "追加保存计划草稿")
        self.assertContains(page, "实际到料和产量未记录")
        data = self.plan_form(client=client)
        no_csrf = {key: value for key, value in data.items() if key != "csrfmiddlewaretoken"}
        self.assertEqual(client.post(url, no_csrf).status_code, 403)
        self.assertEqual(client.post(url, {**data, "requirement_refs": ["item_ref"]}).status_code, 422)
        result = client.post(url, data, follow=True)
        self.assertContains(result, "计划 v1 · 草稿")
        self.assertContains(result, "合成装配")
        self.assertContains(result, "实际到料/产量未记录")
        self.assertContains(client.post(url, data, follow=True), "该计划操作已保存")
        plan = WorkbookExecutionPlanRevision.objects.get(revision=1)
        self.assertEqual(plan.requirement_revision.revision, 2)
        self.assertEqual(plan.materials[0]["resolution"], "unresolved")
        self.assertIsNone(plan.materials[0]["item_ref"])
        self.assertEqual(plan.operations[0]["proposal"]["sequence"], 1)
        self.assertEqual(plan.materials[0]["supporting_requirement_inputs"][0]["evidence"]["coordinate"], "B1")
        self.assertEqual(plan.operations[0]["resolution"], "unresolved")
        stale = client.post(url, {**data, "m_description": ["另一个提议", "x"]})
        self.assertContains(stale, "另一个提议", status_code=409)
        resolve = {"action": "resolve", "expected": "1", "csrfmiddlewaretoken": data["csrfmiddlewaretoken"]}
        self.assertContains(client.post(url, resolve, follow=True), "已识别物料 QA-MAT-01")
        self.assertContains(client.post(url, resolve, follow=True), "该计划操作已保存")
        resolved = WorkbookExecutionPlanRevision.objects.get(revision=2)
        self.assertEqual(resolved.materials[0]["item_ref"], {"doctype": "Item", "name": "QA-MAT-01"})
        self.assertEqual(resolved.materials[1]["resolution"], "unresolved")
        self.assertEqual(resolved.operations, plan.operations)
        self.assertContains(client.get(url + "&plan=1"), "计划 v1 · 草稿")
        self.assertNotContains(client.get(url + "&plan=1"), "追加保存计划草稿")
        confirmed = WorkbookRequirementRevision.objects.get(revision=2)
        edit = {**self.revision_form(confirmed, client), "field_color": "新色"}
        self.assertContains(client.post(req, edit, follow=True), "版本 3")
        self.assertContains(client.get(url), "追加保存计划草稿")
        self.assertEqual(client.post(self.pane(req, tab="plans", version=3), self.plan_form(client=client)).status_code, 409)
        self.assertEqual(ExecutionPlanRevision.objects.count(), 0)

    def test_private_variant_material_gate_and_unit_delegation(self):
        self.seed_material_catalog()
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        req = self.build_candidate(client, missing_unit=True, material_code="QA-VAR-01")
        self.create_draft(req, client)
        materials_url = self.pane(req, tab="materials")
        csrf = client.cookies["csrftoken"].value
        variant_form = {
            "action": "variant_save", "expected": "0", "variant_code": "QA-VAR-01",
            "name": "测试机型", "components": "QA-MAT-01 1 main", "csrfmiddlewaretoken": csrf,
        }
        saved_variant = client.post(materials_url, variant_form, follow=True)
        self.assertContains(saved_variant, "机型主数据已保存")
        variant = ProductVariant.objects.get(owner=self.owner, variant_code="QA-VAR-01")
        self.assertEqual(variant.components.count(), 1)
        self.assertContains(client.get(materials_url), "QA-VAR-01")

        line_form = {
            "action": "save", "expected": "0", "cells": "2:A1 2:B1 2:C1", "csrfmiddlewaretoken": csrf,
        }
        self.assertEqual(client.post(materials_url, line_form).status_code, 302)
        material_revision = WorkbookMaterialRevision.objects.get()
        row = material_revision.lines[0]
        self.assertEqual(row["variant_ref"], {"doctype": "ProductVariant", "name": "QA-VAR-01"})
        self.assertEqual(row["item_ref"], row["variant_ref"])
        self.assertEqual(row["issues"], [])
        self.assertEqual(row["variant_snapshot"]["components"], [
            {"position": 1, "item_ref": "QA-MAT-01", "quantity": "1", "role": "main"},
        ])

        confirmed = client.post(req, {"action": "confirm", "version": "1", "csrfmiddlewaretoken": csrf}, follow=True)
        self.assertContains(confirmed, "此版本已确认（本地）")
        revision = WorkbookRequirementRevision.objects.get(revision=2)
        self.assertEqual(revision.material_revision_id, material_revision.pk)
        self.assertEqual(revision.delegated_fields["unit"]["state"], "delegated_to_lines")
        self.assertEqual(revision.delegated_fields["unit"]["line_count"], 1)
        self.assertContains(client.get(req), "包装单位未从表头推定")

        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        peer_req = self.build_candidate(peer)
        self.create_draft(peer_req, peer)
        peer_page = peer.get(self.pane(peer_req, tab="materials"))
        self.assertNotContains(peer_page, "QA-VAR-01")
        self.assertFalse(ProductVariant.objects.filter(owner=self.peer).exists())

        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.post(materials_url, variant_form).status_code, 403)

    def test_confirm_rechecks_variant_status_and_preserves_old_component_amounts(self):
        self.seed_material_catalog()
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        req = self.build_candidate(client, missing_unit=True, material_code="QA-VAR-01")
        self.create_draft(req, client)
        materials = self.pane(req, tab="materials")
        csrf = client.cookies["csrftoken"].value
        variant = {
            "action": "variant_save", "expected": "0", "variant_code": "QA-VAR-01",
            "name": "测试机型", "components": "QA-MAT-01 1 main", "csrfmiddlewaretoken": csrf,
        }
        lines = {"action": "save", "expected": "0", "cells": "2:A1 2:B1 2:C1", "csrfmiddlewaretoken": csrf}
        confirm = {"action": "confirm", "version": "1", "csrfmiddlewaretoken": csrf}
        self.assertEqual(client.post(materials, variant).status_code, 302)
        self.assertEqual(client.post(materials, lines).status_code, 302)
        current = ProductVariant.objects.filter(owner=self.owner, variant_code="QA-VAR-01")
        current.update(disabled=True)
        self.assertContains(client.post(req, confirm), "机型已停用", status_code=409)
        current.update(disabled=False)
        self.assertEqual(client.post(materials, {
            **variant, "expected": "1", "components": "QA-MAT-01 2 main",
        }).status_code, 302)
        self.assertContains(client.post(req, confirm), "组件清单已变化", status_code=409)
        self.assertFalse(WorkbookRequirementRevision.objects.filter(revision=2).exists())
        self.assertEqual(client.post(materials, {**lines, "expected": "1"}).status_code, 302)
        self.assertEqual(client.post(req, confirm).status_code, 302)
        confirmed = WorkbookRequirementRevision.objects.get(revision=2)
        self.assertEqual(confirmed.material_revision.lines[0]["variant_snapshot"]["components"][0]["quantity"], "2")
        old = WorkbookMaterialRevision.objects.get(revision=1)
        self.assertEqual(old.lines[0]["variant_snapshot"]["components"][0]["quantity"], "1")

    def test_missing_variant_bom_requires_explicit_confirmation_and_bad_bom_blocks(self):
        self.seed_material_catalog()
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        req = self.build_candidate(client, material_code="QA-VAR-EMPTY")
        self.create_draft(req, client)
        materials_url = self.pane(req, tab="materials")
        csrf = client.cookies["csrftoken"].value
        variant_form = {
            "action": "variant_save", "expected": "0", "variant_code": "qa-var-empty",
            "name": "无清单机型", "components": "", "csrfmiddlewaretoken": csrf,
        }
        client.post(materials_url, variant_form)
        variant = ProductVariant.objects.get(owner=self.owner, variant_code="QA-VAR-EMPTY")
        client.post(materials_url, {**variant_form, "variant_code": "QA-VAR-EMPTY", "name": "更新机型"})
        self.assertEqual(ProductVariant.objects.filter(owner=self.owner, variant_code="QA-VAR-EMPTY").count(), 1)
        variant.refresh_from_db()
        self.assertEqual(variant.name, "更新机型")
        self.assertContains(client.get(materials_url), "QA-VAR-EMPTY")
        lines = {"action": "save", "expected": "0", "cells": "2:A1 2:B1 2:C1", "csrfmiddlewaretoken": csrf}
        client.post(materials_url, lines)
        revision = WorkbookMaterialRevision.objects.get()
        self.assertEqual(revision.lines[0]["variant_snapshot"]["components"], [])
        self.assertContains(client.get(req), "请阅读物料明细中的问题")
        confirm = {"action": "confirm", "version": "1", "csrfmiddlewaretoken": csrf}
        self.assertContains(client.post(req, confirm), "请逐项核对并明确确认", status_code=409)
        self.assertEqual(client.post(req, {**confirm, "confirm_line_prompts": "1"}).status_code, 302)
        frozen = WorkbookRequirementRevision.objects.get(revision=2)
        self.assertEqual(frozen.material_revision_id, revision.pk)
        self.assertEqual(frozen.material_revision.lines[0]["variant_snapshot"]["components"], [])

        bad_req = self.build_candidate(client, material_code="QA-VAR-BAD")
        self.create_draft(bad_req, client)
        bad_materials = self.pane(bad_req, tab="materials")
        client.post(bad_materials, {
            "action": "variant_save", "expected": "0", "variant_code": "QA-VAR-BAD",
            "name": "无效组件机型", "components": "NOT-IN-CATALOG 1 main", "csrfmiddlewaretoken": csrf,
        })
        client.post(bad_materials, {**lines, "csrfmiddlewaretoken": csrf})
        bad_confirm = client.post(bad_req, {**confirm, "version": "1"})
        self.assertContains(bad_confirm, "物料明细仍有阻断问题", status_code=409)

    def test_numeric_variant_code_and_optional_line_unit_are_retained_as_unknown(self):
        self.seed_material_catalog()
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        req = self.build_candidate(client, material_code=12345)
        self.create_draft(req, client)
        materials_url = self.pane(req, tab="materials")
        csrf = client.cookies["csrftoken"].value
        client.post(materials_url, {
            "action": "variant_save", "expected": "0", "variant_code": "12345",
            "name": "数字编码机型", "components": "QA-MAT-01 1 main", "csrfmiddlewaretoken": csrf,
        })
        self.assertEqual(client.post(materials_url, {
            "action": "save", "expected": "0", "cells": "2:A1 2:B1", "csrfmiddlewaretoken": csrf,
        }).status_code, 302)
        saved = WorkbookMaterialRevision.objects.get()
        row = saved.lines[0]
        self.assertEqual(row["material"], "12345")
        self.assertEqual(row["variant_ref"]["name"], "12345")
        self.assertEqual(row["unit"], "")
        self.assertIsNone(row["source"]["unit"])
        self.assertEqual(row["issues"], [])
        self.assertEqual(client.post(req, {
            "action": "confirm", "version": "1", "csrfmiddlewaretoken": csrf,
        }).status_code, 302)
        confirmed = WorkbookRequirementRevision.objects.get(revision=2)
        self.assertEqual(confirmed.material_revision_id, saved.pk)
        self.assertEqual(confirmed.delegated_fields, {})

    def test_two_owner_same_source_materials_and_plans_remain_private(self):
        self.seed_material_catalog()
        req = self.build_candidate()
        self.create_draft(req)
        url = self.pane(req, tab="materials")
        self.client.post(url, {"action": "save", "expected": "0", "cells": "2:A1 2:B1 2:C1"})
        self.client.post(req, {"action": "confirm", "version": "1"})
        plan = self.pane(req, tab="plans", version=2)
        self.assertEqual(self.client.post(plan, self.plan_form()).status_code, 302)
        other = EmailVerifiedClient()
        other.force_login(self.peer)
        peer_req = self.build_candidate(other)
        self.create_draft(peer_req, other)
        self.assertEqual(other.get(url).status_code, 404)
        self.assertEqual(other.post(plan, self.plan_form(client=other)).status_code, 404)
        self.assertNotContains(other.get(self.pane(peer_req, tab="materials")), "QA-MAT-01")
        self.assertEqual(WorkbookSnapshot.objects.count(), 1)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(plan).status_code, 403)
        self.client.force_login(self.owner)
        permission = Permission.objects.get(content_type__app_label="enterprise_portal", codename="edit_workbook_execution_plan")
        self.group.permissions.remove(permission)
        self.assertNotContains(self.client.get(plan), 'data-testid="intake-save-execution-plan"')
        self.assertEqual(self.client.post(plan, self.plan_form(expected=1)).status_code, 403)


    @staticmethod
    def reference_workbook():
        book = Workbook()
        book.active.title = "报价表"
        book.active["A1"] = 12.50
        book.active["A2"] = 14.25
        production = book.create_sheet("观察表")
        production["B1"] = 90
        production["B2"] = "=10+20"
        buffer = BytesIO()
        book.save(buffer)
        return buffer.getvalue()

    def upload_reference(self, client=None):
        client = client or self.client
        path = reverse("enterprise-workbench-sources")
        csrf = client.get(path).cookies["csrftoken"].value
        response = client.post(path, {
            "workbook": uploaded("报价及观察.xlsx", self.reference_workbook_bytes),
            "csrfmiddlewaretoken": csrf,
        })
        return response.url

    @staticmethod
    def reference_form(client, kind, revision=0, **fields):
        return {
            "action": "save", "revision": str(revision),
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
            **{f"field_{field}": fields.get(field, "") for field in FIELD_SCHEMAS[kind]},
        }

    def add_reference(self, source_url, kind, client=None, **fields):
        client = client or self.client
        page = source_url + f"?tab=fields&type={kind}"
        self.assertEqual(client.post(page, self.reference_form(client, kind, **fields)).status_code, 302)
        submitted = client.post(page, {
            "action": "candidate", "revision": "1", "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        }, follow=True)
        self.assertContains(submitted, 'data-testid="intake-plan-source-candidate"')
        self.assertNotContains(submitted, 'data-testid="intake-open-production-requirements"')
        return WorkbookPlanSourceCandidate.objects.get(
            mapping__workbook__owner_id=client.session["_auth_user_id"], mapping__candidate_type=kind,
        )

    def test_plan_reference_sources_pin_typed_cells_and_survive_resolution(self):
        self.seed_material_catalog()
        self.reference_workbook_bytes = self.reference_workbook()
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        req = self.build_candidate(client)
        self.create_draft(req, client)
        csrf = client.cookies["csrftoken"].value
        self.assertEqual(client.post(req, {"action": "confirm", "version": "1", "csrfmiddlewaretoken": csrf}).status_code, 302)
        source_url = self.upload_reference(client)
        self.assertContains(client.get(source_url + "?tab=fields"), 'data-testid="intake-type-commercial_source"')
        self.assertContains(client.get(source_url + "?tab=fields"), 'data-testid="intake-type-labor_analysis"')
        commercial_url = source_url + "?tab=fields&type=commercial_source"
        form = self.reference_form(client, "commercial_source", unit_price="1:A1")
        self.assertEqual(client.post(commercial_url, {key: value for key, value in form.items()
                                                      if key != "csrfmiddlewaretoken"}).status_code, 403)
        quote = self.add_reference(source_url, "commercial_source", client, unit_price="1:A1")
        labor = self.add_reference(source_url, "labor_analysis", client, observed_seconds="2:B1\n2:B2")
        self.assertEqual(quote.mapping.revision, 1)
        self.assertEqual(labor.mapping.revision, 1)
        self.assertEqual(quote.typed_payload["semantics"]["price_nature"], "unknown")
        self.assertEqual(labor.typed_payload["semantics"]["labor_basis"], "unconfirmed")
        latest_mapping = self.reference_form(client, "commercial_source", 1, unit_price="1:A2")
        self.assertEqual(client.post(commercial_url, latest_mapping).status_code, 302)
        self.assertContains(client.get(commercial_url + "&mapping=1"), "历史映射 v1")
        self.assertEqual(WorkbookFieldMapping.objects.filter(workbook=quote.mapping.workbook).count(), 3)

        plan_url = self.pane(req, tab="plans", version=2)
        page = client.get(plan_url)
        self.assertContains(page, "enterprise-plan-source-choices")
        self.assertContains(page, quote.pk)
        self.assertContains(page, labor.pk)
        self.assertContains(page, 'data-plan-source-cell')
        plan_form = self.plan_form(client=client)
        quote_token = f"{quote.pk}:unit_price:1:A1"
        labor_token = f"{labor.pk}:observed_seconds:2:B1"
        empty_cache = f"{labor.pk}:observed_seconds:2:B2"
        plan_form.update(m_sources=[f"{quote_token},{labor_token}", ""], o_sources=[f"{labor_token},{empty_cache},{quote_token}"])
        self.assertEqual(client.post(plan_url, {**plan_form, "expected": "1"}).status_code, 409)
        saved = client.post(plan_url, plan_form, follow=True)
        self.assertContains(saved, "来源参考 · 未核实", count=5)
        self.assertContains(saved, "观察表!B1")
        self.assertContains(saved, "公式缓存为空")
        first = WorkbookExecutionPlanRevision.objects.get(revision=1)
        stored_quote = first.materials[0]["supporting_sources"][0]
        self.assertEqual(stored_quote["mapping_revision"], 1)
        self.assertEqual(stored_quote["source_sha256"], quote.mapping.workbook.source.sha256)
        self.assertEqual(stored_quote["typed_value"], {"type": "decimal", "state": "present", "value": "12.5"})
        self.assertEqual(stored_quote["evidence_status"], "unverified")
        self.assertEqual(first.operations[0]["supporting_sources"][0]["typed_value"]["value"], "90")
        self.assertNotIn("supporting_sources", first.materials[1])
        self.assertContains(client.get(stored_quote["source_url"]), "历史映射 v1")
        self.assertContains(client.post(plan_url, plan_form, follow=True), "该计划操作已保存")

        resolved = client.post(plan_url, {"action": "resolve", "expected": "1", "csrfmiddlewaretoken": csrf}, follow=True)
        self.assertContains(resolved, "已识别物料 QA-MAT-01")
        second = WorkbookExecutionPlanRevision.objects.get(revision=2)
        self.assertEqual(second.materials[0]["supporting_sources"], first.materials[0]["supporting_sources"])
        self.assertEqual(second.operations[0]["supporting_source_inputs"], first.operations[0]["supporting_source_inputs"])
        self.assertContains(client.get(plan_url + "&plan=1"), "来源参考 · 未核实", count=5)
        self.assertFalse(IntakeCandidate.objects.exists())

    def test_plan_sources_reject_foreign_type_field_cell_and_tampered_bytes(self):
        self.reference_workbook_bytes = self.reference_workbook()
        owner_source_url = self.upload_reference()
        owner_quote = self.add_reference(owner_source_url, "commercial_source", unit_price="1:A1")
        peer = EmailVerifiedClient()
        peer.force_login(self.peer)
        peer_source_url = self.upload_reference(peer)
        peer_quote = self.add_reference(peer_source_url, "commercial_source", peer, unit_price="1:A2")
        self.assertNotEqual(owner_source_url, peer_source_url)
        self.assertEqual(owner_quote.mapping.snapshot_id, peer_quote.mapping.snapshot_id)
        self.assertEqual(peer.get(owner_source_url + "?tab=fields&type=commercial_source").status_code, 404)
        self.assertEqual(peer.post(owner_source_url + "?tab=fields&type=labor_analysis", self.reference_form(
            peer, "labor_analysis", observed_seconds="2:B1",
        )).status_code, 404)
        self.assertEqual(peer.get(peer_source_url + "?tab=fields&type=production_instruction_line").status_code, 400)

        req = self.build_candidate(peer)
        self.create_draft(req, peer)
        plan_url = self.pane(req, tab="plans", version=2)
        self.assertEqual(peer.post(req, {"action": "confirm", "version": "1"}).status_code, 302)
        page = peer.get(plan_url)
        self.assertContains(page, peer_quote.pk)
        self.assertNotContains(page, owner_quote.pk)
        production = WorkbookProductionCandidate.objects.get()
        payload = self.plan_form(client=peer)
        for token in (
            f"{owner_quote.pk}:unit_price:1:A1", f"{peer_quote.pk}:observed_seconds:1:A2",
            f"{peer_quote.pk}:unit_price:1:A1", f"{peer_quote.pk}:unit_price:2:B1",
            f"{int(production.pk):032x}:quantity:1:E1",
        ):
            failure = peer.post(plan_url, {**payload, "m_sources": [token, ""]})
            self.assertContains(failure, "计划参考来源无效", status_code=422)
        self.assertFalse(WorkbookExecutionPlanRevision.objects.exists())
        token = f"{peer_quote.pk}:unit_price:1:A2"
        self.assertEqual(peer.post(plan_url, {**payload, "m_sources": [f"{token},{token}", ""]}).status_code, 422)
        self.assertEqual(peer.post(plan_url, {**payload, "m_sources": [token, ""]}).status_code, 302)
        reference = WorkbookImport.objects.get(pk=peer_quote.mapping.workbook_id)
        from django.conf import settings
        path = Path(settings.TRADELOOM_INTAKE_ROOT) / "objects" / reference.source.storage_key
        path.write_bytes(b"x" * len(self.reference_workbook_bytes))
        self.assertContains(peer.get(plan_url), "14.25")
        self.assertEqual(peer.post(plan_url, {**payload, "expected": "1", "m_sources": [token, ""]}).status_code, 422)
        self.assertEqual(WorkbookExecutionPlanRevision.objects.count(), 1)
