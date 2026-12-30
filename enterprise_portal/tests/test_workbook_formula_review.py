"""Review saved OOXML results without recalculating or changing the workbook."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from xml.etree import ElementTree
from zipfile import ZipFile

from django.test import override_settings

from enterprise_portal import workbook_plan_sources
from enterprise_portal.models import (
    WorkbookCustomerCandidate, WorkbookExecutionPlanRevision, WorkbookRequirementNote, WorkbookRequirementRevision,
)
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.source_fields import _candidate_rows
from . import test_workbook_customer_candidates as customers
from . import test_workbook_production_requirements as production
from .test_workbooks import initialize_test_store

NOTICE = "这是上次保存的公式结果，未重新计算。请核对原表。"
MISSING = "无公式缓存，请核对原表。"
EMPTY = "公式缓存为空，请核对原表。"


def formula_fixture(content, parts):
    """Set literal XML caches independently of a deliberately different formula."""
    output = BytesIO()
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(BytesIO(content)) as source, ZipFile(output, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name in parts:
                root = ElementTree.fromstring(data)
                for address, cached in parts[name].items():
                    cell = root.find(f".//{ns}c[@r='{address}']")
                    for child in list(cell):
                        cell.remove(child)
                    cell.set("t", "n")
                    ElementTree.SubElement(cell, ns + "f").text = "901+123"
                    if cached is not None:
                        ElementTree.SubElement(cell, ns + "v").text = cached
                data = ElementTree.tostring(root)
            target.writestr(name, data)
    return output.getvalue()


class ReviewFixture(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        data = Path(scratch.name).resolve()
        settings = override_settings(
            TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data),
            MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static",
        )
        settings.enable()
        self.addCleanup(settings.disable)
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)


class FormulaReviewTests(ReviewFixture):
    fixture = production.EnterpriseProductionRequirementTests
    setUpTestData = classmethod(fixture.setUpTestData.__func__)
    build_candidate = fixture.build_candidate
    create_draft = fixture.create_draft
    upload_reference = fixture.upload_reference
    reference_form = staticmethod(fixture.reference_form)
    add_reference = fixture.add_reference
    pane = fixture.pane
    plan_form = fixture.plan_form

    def references(self):
        self.reference_workbook_bytes = formula_fixture(self.fixture.reference_workbook(), {
            "xl/worksheets/sheet1.xml": {"A1": "0"},
            "xl/worksheets/sheet2.xml": {"B1": None, "B2": ""},
        })
        return self.upload_reference()

    def test_present_zero_literal_and_missing_caches_on_historical_candidate(self):
        source = self.references()
        candidate = self.add_reference(source, "commercial_source", unit_price="1:A1\n1:A2\n2:B1\n2:B2")
        url = source + "?tab=fields&type=commercial_source"
        newer = self.reference_form(self.client, "commercial_source", 1, unit_price="1:A2")
        self.assertEqual(self.client.post(url, newer).status_code, 302)
        page = self.client.get(url + "&mapping=1")
        self.assertContains(page, "历史映射 v1")
        self.assertNotContains(page, "901+123")
        prices = candidate.typed_payload["fields"]["unit_price"]
        self.assertEqual([item["state"] for item in prices], ["present", "present", "formula_cache_missing", "formula_cache_empty"])
        self.assertEqual(prices[0]["value"], "0")
        self.assertContains(page, "<td>0</td>")
        self.assertContains(page, NOTICE, count=1)
        self.assertContains(page, MISSING)
        self.assertContains(page, EMPTY)
        self.assertContains(page, "<td>有值</td>", count=1)
        self.client.force_login(self.peer)
        self.assertEqual(self.client.get(url + "&mapping=1").status_code, 404)

    def test_confirmation_and_history_follow_the_selected_evidence(self):
        self.content = formula_fixture(production.workbook_content(), {
            "xl/worksheets/sheet1.xml": {"E1": "100"},
        })
        url = self.build_candidate()
        original = self.create_draft(url)
        self.assertContains(original, NOTICE, count=1)
        self.assertContains(original, 'name="field_quantity" value="100"')
        first = WorkbookRequirementRevision.objects.get()
        self.client.post(url, self.fixture.note_form(self))
        note = WorkbookRequirementNote.objects.get()
        changes = self.fixture.revision_form(self, first)
        changes.update(field_quantity="120", evidence_quantity=f"note:{note.pk}", start_quantity="2", end_quantity="2")
        self.assertEqual(self.client.post(url, changes).status_code, 302)
        self.assertNotContains(self.client.get(url), NOTICE)
        self.assertContains(self.client.get(url + "&version=1"), NOTICE)

    def test_missing_cache_is_unresolved_in_production_review(self):
        self.content = formula_fixture(production.workbook_content(), {"xl/worksheets/sheet1.xml": {"E1": None}})
        page = self.create_draft(self.build_candidate())
        self.assertContains(page, MISSING)
        self.assertNotContains(page, NOTICE)
        self.assertIsNone(WorkbookRequirementRevision.objects.get().fields["quantity"])

    def test_legacy_reference_without_formula_metadata_keeps_its_previous_label(self):
        candidate = SimpleNamespace(
            typed_payload={"fields": {"quantity": [{"state": "present", "type": "decimal", "value": "0"}]}},
            provenance={"quantity": [{"coordinate": "E1", "sheet_index": 1}]},
        )
        value = _candidate_rows(candidate, "production_instruction")[0]["values"][0]
        self.assertEqual((value["state"], value["value"]), ("有值", "0"))

    def test_material_quantity_marks_only_the_saved_formula(self):
        self.fixture.seed_material_catalog()
        self.content = formula_fixture(production.workbook_content(), {"xl/worksheets/sheet2.xml": {"B1": "2"}})
        url = self.build_candidate()
        self.create_draft(url)
        page = self.client.post(self.pane(url, tab="materials"), {
            "action": "save", "expected": "0", "cells": "2:A1 2:B1 2:C1\n2:A2 2:B2 2:C2",
            "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value,
        }, follow=True)
        self.assertContains(page, NOTICE, count=1)
        self.assertContains(page, f"<td>2 <small>{NOTICE}</small></td>")
        self.assertContains(page, "<td>2</td>")

    def test_plan_recovers_original_source_state_without_editing_frozen_revisions(self):
        self.fixture.seed_material_catalog()
        self.content = production.workbook_content()
        req = self.build_candidate()
        self.create_draft(req)
        csrf = self.client.cookies["csrftoken"].value
        self.assertEqual(self.client.post(req, {"action": "confirm", "version": "1", "csrfmiddlewaretoken": csrf}).status_code, 302)
        source = self.references()
        quote = self.add_reference(source, "commercial_source", unit_price="1:A1\n1:A2")
        labor = self.add_reference(source, "labor_analysis", observed_seconds="2:B1\n2:B2")
        url = self.pane(req, tab="plans", version=2)
        data = self.plan_form()
        data.update(m_sources=[f"{quote.pk}:unit_price:1:A1,{quote.pk}:unit_price:1:A2", ""],
                    o_sources=[f"{labor.pk}:observed_seconds:2:B1,{labor.pk}:observed_seconds:2:B2"])
        self.assertEqual(self.client.post(url, data).status_code, 302)
        first = WorkbookExecutionPlanRevision.objects.get()
        before = first.materials, first.operations
        self.assertNotIn("formula_status", first.materials[0]["supporting_sources"][0])
        self.assertEqual(self.client.post(url, self.plan_form(expected=1)).status_code, 302)
        self.assertNotContains(self.client.get(url), NOTICE)
        history = self.client.get(url + "&plan=1")
        self.assertContains(history, NOTICE, count=1)
        self.assertContains(history, MISSING)
        self.assertContains(history, EMPTY)
        with self.assertNumQueries(1):
            self.assertEqual(workbook_plan_sources.cached_plan_tokens(first, self.peer.pk), set())
        first.refresh_from_db()
        self.assertEqual((first.materials, first.operations), before)
        self.client.force_login(self.peer)
        self.assertEqual(self.client.get(url + "&plan=1").status_code, 404)


class CustomerReviewTests(ReviewFixture):
    fixture = customers.EnterpriseWorkbookCustomerCandidateTests
    setUpTestData = classmethod(fixture.setUpTestData.__func__)
    post = fixture.post

    def check_document(self, cached, notice):
        content = formula_fixture(self.fixture.workbook(), {"xl/worksheets/sheet1.xml": {"B1": cached, "C1": "0"}})
        draft = self.fixture.source(self, self.client, content)
        url = self.fixture.generate(self, self.client, draft, commercial_role="sales_or_pricing")
        self.assertEqual(self.fixture.send(self, self.client, url).status_code, 302)
        candidate = WorkbookCustomerCandidate.objects.get().candidate
        for selected in (None, candidate):
            page = self.client.get(self.fixture.queue_url(self, selected))
            self.assertContains(page, notice, count=1)
            if notice != NOTICE:
                self.assertNotContains(page, NOTICE)
            self.assertNotContains(page, "901+123")
            self.assertNotContains(page, "仅来源可见的备注")

    def test_numeric_document_reference_retains_the_cached_warning_only(self):
        self.check_document("123", NOTICE)

    def test_missing_document_cache_does_not_reveal_an_unrelated_cached_price(self):
        self.check_document(None, MISSING)
