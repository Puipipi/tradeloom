"""Synthetic order. The month-end hyperlink resolves within the export, not to the upload."""
from datetime import datetime, time, timedelta
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_month_end_sources as monthly
from . import test_sheet_review_context as sheets
from . import test_sheet_source_return as origins
from . import test_spreadsheet_input as intake


def revision(index, row, quantity):
    book = load_workbook(BytesIO(intake.instruction(corrected=index > 0)))
    ws = book.active
    if index == 0:
        ws["B13"], ws["B13"].number_format = 7, "0000"
    else:
        ws["B16"] = "0021"
    ws[f"B{row}"], ws[f"L{row}"] = "0009", quantity
    data = BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


class IntakeMonthHistory(EmailVerifiedTestCase):
    base = sheets.SheetReviewTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step
    select = base.select
    save = base.save
    export = monthly.MonthEndSources.export

    def test_two_corrections_require_current_review_before_the_month_end_report(self):
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        last = timezone.localdate().replace(day=1)
        dates = [last - timedelta(days=n) for n in (2, 1, 0)]
        months = [day.isoformat()[:7] for day in dates[1:]]
        self.assertNotEqual(*months)

        def clock(day):
            return patch.object(timezone, "now", return_value=timezone.make_aware(datetime.combine(day, time(12))))

        with clock(dates[0]):
            self.client, self.csrf = self.verified_client()
            self.order = TradeOrder.objects.create(owner=self.owner, number="Fixture-9", customer="Example",
                                                    currency="CNY", due=last + timedelta(days=14))
        url = self.step_url("design")
        plan = dict(item="0009", station="Bench", operator="Team", machines=1, workers=1,
                    process="Work", rate=100, sequence=1, task_sample="Fixture")
        history, decisions, stages = [], [], []
        for index, (day, row, qty) in enumerate(zip(dates, (16, 14, 17), (12, 24, 36))):
            with clock(day):
                raw = revision(index, row, qty)
                prior = self.order.steps.count()
                page = self.client.post(url, dict(action="preview", sheet=intake.file(raw),
                                                  csrfmiddlewaretoken=self.csrf))
                self.assertEqual(page.status_code, 200)
                offered = sheets.SheetForms(page).rows
                if index == 0:
                    first_rows = list(offered)
                self.assertEqual((offered[row]["item"], offered[row]["qty"]), ("0009", str(qty)))
                chosen = self.select("design", offered[row])
                self.assertEqual(self.order.steps.count(), prior)
                if index:
                    self.assertTrue(self.client.get(self.step_url("review")).context["approved"])
                values = dict(item="0009", qty=qty, name="Ribbon", spec=f"Manual-{index}",
                              request="Reviewed", sample="Synthetic", color="Amber", per_box=6)
                result = self.save("design", chosen, **values)
                self.assertEqual(result.status_code, 302)
                step = self.order.steps.last()
                self.assertEqual((step.kind, timezone.localdate(step.created)), ("design", day))
                self.assertNotEqual(self.save("design", chosen, **values).status_code, 302)
                self.assertEqual(self.order.steps.count(), prior + 1)
                self.order.refresh_from_db()
                self.assertEqual(self.order.revision, prior + 1)
                review = self.client.get(self.step_url("review"))
                self.assertEqual(list(review.context["items"]), ["0009"])
                self.assertEqual(review.context["items"]["0009"].pk, step.pk)
                self.assertFalse(review.context["approved"])
                stages.append(False)
                history.append((step, raw, row, qty))
                if index == 0:
                    self.step("material", item="0009", material="M", category="标准件", spare=0,
                              vendor="Fixture", name="Ribbon", purchase="P", tax="含税",
                              arrival=last, sequence=1, checks="对样", unit="码", usage=1, unit_price=2)
                else:
                    self.step("plan", "请先完成指令核对", start=day, **plan)
                version = self.order.revision
                fields = dict(decision="核对通过", sample="Synthetic", note=f"Checked-{index}")
                decision = self.step("review", **fields)
                decisions.append(decision)
                replay = self.client.post(self.step_url("review"), dict(fields, revision=version,
                                                                          csrfmiddlewaretoken=self.csrf))
                self.assertNotEqual(replay.status_code, 302)
                self.order.refresh_from_db()
                self.assertEqual(self.order.revision, version + 1)
                self.assertEqual(self.order.steps.filter(kind="review").count(), index + 1)
                self.assertTrue(self.client.get(self.step_url("review")).context["approved"])
                stages.append(True)

        with clock(last):
            for movement in ("到货验收", "生产领料"):
                self.step("stock", material="M", movement=movement, day=last, amount=36, bad=0,
                          location="Shelf", note="Synthetic")
            job = self.step("plan", start=last, **plan)
            report = self.step("report", plan=job.pk, day=last, operator="Team", hours=2, used=36,
                               good=36, bad=0, waste=0)
            self.assertEqual((job.details["item"], str(report.details["plan"])), ("0009", str(job.pk)))

            def snapshot():
                self.order.refresh_from_db()
                return self.order.revision, list(self.order.steps.values_list("pk", "kind", "created", "details"))

            before = snapshot()
            hrefs = origins.Links(self.client.get(url)).hrefs
            digests = {sha256(raw).hexdigest() for _, raw, _, _ in history}
            self.assertEqual(len(digests), 3)
            for index, (step, raw, row, qty) in enumerate(history):
                step.refresh_from_db()
                decisions[index].refresh_from_db()
                self.assertLess(step.pk, decisions[index].pk)
                self.assertEqual(decisions[index].details["note"], f"Checked-{index}")
                self.assertEqual((step.details["spec"], step.details["qty"]), (f"Manual-{index}", qty))
                source = step.details["sheet_source"]
                digest = sha256(raw).hexdigest()
                self.assertEqual((source["digest"], source["row"]), (digest, row))
                self.assertIn(["M", 18], source["locations"])
                self.assertIn(f"?order={self.order.pk}&tab=design&sheet_ref={step.pk}", hrefs)
                target = url + f"&sheet_ref={step.pk}"
                origin = self.client.get(target)
                self.assertEqual(origin.context["source_step"].pk, step.pk)
                self.assertContains(origin, digest)
                for other in digests - {digest}:
                    self.assertNotContains(origin, other)
                self.assertEqual(self.client.post(target, dict(csrfmiddlewaretoken=self.csrf)).status_code, 403)
                original = load_workbook(BytesIO(raw), read_only=True)
                try:
                    ws = original.worksheets[0]
                    self.assertEqual((ws[f"B{row}"].value, ws[f"L{row}"].value), ("0009", qty))
                finally:
                    original.close()

            previous, older_links, _ = self.export(months[0], rates=True)
            self.assertFalse(older_links or previous["工钱核对"] or previous["报工工时"])
            current, links, _ = self.export(months[1], rates=True)
            self.assertFalse(current["按币种汇总"] or current["收支流水"])
            self.assertEqual(len(current["报工工时"]), 1)
            self.assertEqual(current["报工工时"][0][5:], (36, 0))
            self.assertEqual(len(current["工钱核对"]), 1)
            notes = [(i, r) for i, r in enumerate(current["核对说明"], 2) if r[1] == "资料缺项"]
            self.assertEqual(len(notes), 1)
            position, issue = notes[0]
            self.assertEqual(issue[2], "日报尚未核对工价")
            self.assertEqual(issue[3:7], (str(last), self.order.number, "工钱核对", 2))
            wage = current[issue[5]][issue[6]-2]
            self.assertEqual(wage[:6], (str(last), self.order.number, str(report.pk), str(job.pk), "Team", "待核对"))
            plain, no_links, _ = self.export(months[1])
            self.assertNotIn("工钱核对", plain)
            self.assertFalse(no_links)
            self.assertEqual(plain["报工工时"], current["报工工时"])
            self.assertEqual(snapshot(), before)
            locations = history[0][0].details["sheet_source"]["locations"]
            self.observed = dict(months=months, source_rows=[row for _, _, row, _ in history],
                                 versions=len(digests), first_rows=first_rows, first_locations=locations,
                                 decisions=len(decisions), approval_states=stages, output=36, unchanged=True,
                                 report_id=str(report.pk), plan_id=str(job.pk), pending=wage[5],
                                 link=links.get(position), note_row=position)
            self.assertEqual((first_rows, locations, links),
                             ([16], [["B", 13], ["B", 14], ["D", 14], ["B", 17], ["D", 17], ["M", 18]],
                              {position: "'工钱核对'!A2"}), "incomplete source chain")
