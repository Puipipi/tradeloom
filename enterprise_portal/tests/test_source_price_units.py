"""Only saved commercial mappings can describe the price and unit source counts."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.models import WorkbookFieldMapping, WorkbookPlanSourceCandidate
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.intake.schemas import FIELD_SCHEMAS

from .test_workbooks import initialize_test_store, uploaded


class SavedPriceUnitNoticeTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data = Path(temporary.name).resolve()
        settings = override_settings(
            TRADELOOM_DATA_ROOT=data, TRADELOOM_INTAKE_ROOT=initialize_test_store(data),
            MEDIA_ROOT=data / "media", STATIC_ROOT=data / "static",
        )
        settings.enable()
        self.addCleanup(settings.disable)
        owners = Group.objects.create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        owner = User.objects.create_user("synthetic-price-unit-owner")
        owner.groups.add(owners)
        self.client.force_login(owner)
        book = Workbook()
        book.active.append([12.5, "yd", "first"])
        book.active.append([12.5, "pc", "second"])  # Equal values still occupy distinct cells.
        stream = BytesIO()
        book.save(stream)
        listing = reverse("enterprise-workbench-sources")
        self.path = self.client.post(listing, {"workbook": uploaded("synthetic.xlsx", stream.getvalue())}).url
        self.url = self.path + "?tab=fields&type=commercial_source"

    def save(self, revision, prices, units, **options):
        fields = {"unit_price": prices, "unit": units, "notes": "1:C1 1:C2"}
        return self.client.post(self.url, {
            "action": "save", "revision": str(revision), **options,
            **{f"field_{key}": fields.get(key, "") for key in FIELD_SCHEMAS["commercial_source"]},
        })

    def test_saved_counts_precede_generation_and_do_not_block_grouped_references(self):
        for version, (prices, units) in enumerate((
            ("1:A1 1:A2", "1:B2 1:B1"), ("1:A1 1:A2", "1:B1"), ("1:A1", "1:B1 1:B2"),
        ), start=1):
            with self.subTest(version=version):
                saved = self.save(version - 1, prices, units, commercial_role="sales_or_pricing",
                                  price_nature="reference_price")
                page = self.client.get(saved.url)
                text = f"已保存的映射 v{version} 中，单价取自 {len(prices.split())} 个单元格，单位取自 {len(units.split())} 个单元格。"
                self.assertContains(page, text, count=1)
                self.assertContains(page, 'id="intake-price-unit-notice"', count=1)
                self.assertContains(page, 'aria-describedby="intake-price-unit-notice"')
                html = page.content.decode()
                self.assertLess(html.index(text), html.index("生成待确认候选"))
                response = self.client.post(saved.url, {"action": "candidate", "revision": str(version)})
                self.assertEqual(response.status_code, 302)
                self.assertContains(self.client.get(response.url), "单价与单位未逐项配对")
                candidate = WorkbookPlanSourceCandidate.objects.get(mapping__revision=version)
                for key, entries in (("unit_price", prices), ("unit", units)):
                    self.assertEqual([ref["coordinate"] for ref in candidate.provenance[key]],
                                     [entry.split(":")[1] for entry in entries.split()])

    def test_single_pair_missing_fields_and_repeated_notes_are_quiet(self):
        self.assertNotContains(self.client.get(self.url), "intake-price-unit-notice")
        rejected = self.save(0, "1:A1 1:A2", "1:B1 invalid")
        self.assertNotContains(rejected, "intake-price-unit-notice", status_code=422)
        for revision, (prices, units) in enumerate((
            ("1:A1", "1:B1"), ("1:A1 1:A2", ""), ("", "1:B1 1:B2"), ("", ""),
        )):
            page = self.client.get(self.save(revision, prices, units).url)
            self.assertNotContains(page, "intake-price-unit-notice")
            self.assertContains(page, "生成待确认候选")

    def test_historical_legacy_mapping_and_invalid_redisplay_use_only_the_saved_revision(self):
        first = self.save(0, "1:A1 1:A2", "1:B1")
        self.assertNotIn("semantics", WorkbookFieldMapping.objects.get().mapping)
        self.assertNotContains(self.client.get(self.path + "?tab=fields&type=labor_analysis"), "intake-price-unit-notice")
        failed = self.save(1, "1:A1", "invalid")
        self.assertContains(failed, ">invalid</textarea>", status_code=422)
        self.assertContains(failed, "已保存的映射 v1 中，单价取自 2 个单元格，单位取自 1 个单元格。", status_code=422)
        second = self.save(1, "1:A1", "1:B1")
        self.assertNotContains(self.client.get(second.url), "intake-price-unit-notice")
        failed = self.save(2, "1:A1 1:A2", "1:B1 invalid")
        self.assertNotContains(failed, "intake-price-unit-notice", status_code=422)
        history = self.client.get(first.url)
        self.assertContains(history, "已保存的映射 v1 中")
        self.assertNotContains(history, "生成待确认候选")
        self.assertEqual(WorkbookFieldMapping.objects.count(), 2)
        self.assertFalse(WorkbookPlanSourceCandidate.objects.exists())
