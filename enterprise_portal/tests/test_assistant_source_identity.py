"""An exact source name returned by the list must identify the same imported workbook."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import override_settings
from django.urls import reverse
from openpyxl import Workbook

from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_supplier_quotes as fixture
from .test_workbooks import initialize_test_store, uploaded


class AssistantSourceIdentityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixture.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = fixture.OwnerSupplierQuoteTests.verified_client

    def setUp(self):
        super().setUp()
        folder = self.enterContext(TemporaryDirectory())
        root = Path(folder).resolve()
        self.enterContext(override_settings(TRADELOOM_DATA_ROOT=root, TRADELOOM_INTAKE_ROOT=initialize_test_store(root)))
        self.client, self.csrf = self.verified_client()
        self.url = reverse("enterprise-assistant-records")
        self.headers = {"HTTP_X_TRADELOOM_REVISION": ui_policy_snapshot(self.owner)["ui_revision"]}

    def upload(self, name, value, owner=None):
        client, csrf = self.verified_client(owner) if owner else (self.client, self.csrf)
        workbook = Workbook()
        workbook.active["C6"] = value
        stream = BytesIO()
        workbook.save(stream)
        workbook.close()
        result = client.post(reverse("enterprise-workbench-sources"), {
            "workbook": uploaded(name, stream.getvalue()), "csrfmiddlewaretoken": csrf})
        self.assertEqual(result.status_code, 302)

    def source(self, **params):
        return self.client.get(self.url, dict(kind="source", **params), **self.headers).json()

    def test_listing_name_and_id_must_resolve_to_identical_cells(self):
        names = {"QA.xlsx": "ordinary", " QA.xlsx": "space", "  QA.xlsx": "two-spaces"}
        for name, marker in names.items():
            self.upload(name, marker)
        result = self.source()
        self.assertEqual({r["display_name"] for r in result["files"]}, set(names),
                         repr([r["display_name"] for r in result["files"]]))
        self.assertNotIn("cells", result)
        for row in result["files"]:
            name = row["display_name"]
            with self.subTest(name=name):
                by_id = self.source(key=row["id"], row=6, column=3)
                self.assertEqual(by_id["cells"]["C6"], names[name])
                by_name = self.source(key=name, row=6, column=3)
                self.assertEqual(by_name["cells"]["C6"], names[name])
                self.assertEqual(by_name["key"], row["id"])

    def test_padded_unknown_key_does_not_fall_back_to_another_file_or_the_list(self):
        self.upload("QA.xlsx", "ordinary")
        for key in (" QA.xlsx", "QA.xlsx ", "   ", "\tQA.xlsx", "\u3000QA.xlsx"):
            with self.subTest(key=key):
                result = self.source(key=key)
                self.assertNotIn("cells", result)
                self.assertNotIn("files", result)
        self.assertEqual(self.source(key="")["total"], 1)

    def test_non_printing_upload_character_does_not_become_a_filename_alias(self):
        self.upload("\u3000QA.xlsx", "normalized")
        listed, = self.source()["files"]
        self.assertEqual(listed["display_name"], "QA.xlsx")
        self.assertEqual(self.source(key=listed["display_name"])["cells"]["C6"], "normalized")
        self.assertNotIn("cells", self.source(key="\u3000QA.xlsx"))

    def test_duplicate_exact_names_require_an_id_and_stay_owner_scoped(self):
        self.upload("QA.xlsx", "ordinary")
        self.upload(" QA.xlsx", "first")
        self.upload(" QA.xlsx", "second")
        self.upload(" QA.xlsx", "foreign", self.other_owner)
        duplicate = self.source(key=" QA.xlsx")
        self.assertEqual(duplicate.get("status"), "ambiguous", repr([r["display_name"] for r in self.source()["files"]]))
        self.assertNotIn("cells", duplicate)
        self.assertEqual(len(duplicate["files"]), 2)
        self.assertEqual({self.source(key=r["id"])["cells"]["C6"] for r in duplicate["files"]},
                         {"first", "second"})
        self.assertEqual(self.source(key="QA.xlsx")["cells"]["C6"], "ordinary")

    def test_unavailable_original_cannot_supply_a_citable_window(self):
        from django.conf import settings
        from enterprise_portal.models import WorkbookImport

        self.upload("Quote.xlsx", "original")
        self.upload("Quote.xlsx", "replacement")
        records = list(WorkbookImport.objects.filter(owner=self.owner).order_by("created_at", "pk"))
        by_value = {self.source(key=str(item.pk), row=6, column=3)["cells"]["C6"]: item for item in records}
        record = by_value["original"]
        selected = {"kind": "source", "key": str(record.pk), "sheet": 1, "row": 6, "column": 3}
        path = Path(settings.TRADELOOM_INTAKE_ROOT) / "objects" / record.source.storage_key
        raw = path.read_bytes()
        for state in ("missing", "altered"):
            with self.subTest(state=state):
                if state == "missing":
                    path.unlink()
                else:
                    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
                try:
                    self.assertEqual(self.source(key="Quote.xlsx")["status"], "ambiguous")
                    response = self.client.get(self.url, selected, **self.headers)
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.json(), {"ok": False})
                    self.assertIn("no-store", response["Cache-Control"])
                    intact = self.source(key=str(by_value["replacement"].pk), row=6, column=3)
                    self.assertEqual(intact["cells"]["C6"], "replacement")
                finally:
                    path.write_bytes(raw)
                restored = self.client.get(self.url, selected, **self.headers).json()
                self.assertEqual(restored["cells"]["C6"], "original")
