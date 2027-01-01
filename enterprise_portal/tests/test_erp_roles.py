"""Exercise live trade forms with six distinct assigned synthetic accounts."""
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase, EmailVerifiedClient
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow
from .test_trade_handoff import day


def sheet(color="red"):
    buf = BytesIO()
    Image.new("RGB", (40, 40), color).save(buf, "PNG")
    return SimpleUploadedFile("sheet.png", buf.getvalue())


class ErpFixture(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.tasks = reverse("enterprise-trade-tasks")
        self.order = TradeOrder.objects.create(owner=self.owner, number="ERP-1", customer="PRIVATE-NAME",
                                               currency="CNY", due=day(10))
        self.staff = {}
        for duty in ("design", "review", "material", "stock", "report", "payment"):
            member = get_user_model().objects.create_user(username="qa-"+duty)
            self.step("assign", member=member.username, duty=duty, method="分配")
            client = EmailVerifiedClient(enforce_csrf_checks=True)
            client.force_login(member)
            self.staff[duty] = client
            self.assertEqual(client.get(self.url(duty)).status_code, 200)
        self.bom = dict(action="erp_bom", confirmed="on", item="A", components="M|红带|码|1.5", producer="qa-report")
        self.sale = dict(item="A", qty=100, name="织带", finishes=["拷边", "丝印"], color="红",
                         request="模拟", spec="25mm", sample="样", per_box=50, production_confirm="on")
        self.pmc = dict(action="erp_pmc", confirmed="on", decision="核对通过", note="已核配置")
        self.buy = dict(item="A", material="M", name="红带", unit="码", usage="1.5", category="标准件",
                        spare=0, vendor="PRIVATE-MILL", purchase="PO1", tax="含税", unit_price=2,
                        arrival=day(), sequence=1, checks="核色")
        self.plan = dict(action="erp_plan", confirmed="on", item="A", sequence=1, process="卷带", station="机",
                         operator="一班", start=day(), machines=1, workers=1, rate=100)
        self.receipt = dict(material="M", movement="到货验收", day=day(), amount=150, bad=0, location="仓", note="验收")
        self.issue = dict(self.receipt, action="erp_issue", confirmed="on", movement="生产领料")

    def url(self, role):
        return f"{self.tasks}?order={self.order.pk}&tab={role}"

    def submit(self, role, fields, error=None, status=302):
        client = self.staff[role]
        page = client.get(self.url(role))
        before = self.order.revision
        response = client.post(self.url(role), dict({"revision": before,
                               "csrfmiddlewaretoken": client.cookies["csrftoken"].value}, **fields))
        self.order.refresh_from_db()
        if error:
            self.assertContains(response, error)
        else:
            self.assertEqual(response.status_code, status, (page.status_code, response.context and
                (response.context.get("warning"), getattr(response.context.get("form"), "errors", None))))
        if not error and status == 302:
            self.assertEqual(self.order.revision, before+1)
            row = self.order.steps.last()
            self.assertEqual(row.actor.username, "qa-"+role)
            return row
        self.assertEqual(self.order.revision, before)

    def approved(self):
        self.step("assign", **self.bom)
        self.assertContains(self.staff["design"].get(self.url("design")), 'value="A"')
        self.submit("design", self.sale, "请上传")
        upload = sheet()
        raw = upload.read()
        upload.seek(0)
        sale = self.submit("design", dict(self.sale, production_sheet=upload))
        self.assertEqual(sale.details["finishes"], ["拷边", "丝印"])
        link = self.url("review") + "&erp_sheet=" + str(sale.pk)
        self.assertEqual(b"".join(self.staff["review"].get(link).streaming_content), raw)
        self.assertEqual(self.staff["material"].get(link).status_code, 403)
        self.assertEqual(self.staff["material"].get(self.url("material")+f"&erp_sheet={sale.pk}").status_code, 404)
        self.submit("material", self.buy, "PMC")
        self.submit("review", dict(self.pmc, decision="退回修改", note="核对数量"))
        self.assertContains(self.staff["design"].get(self.url("design")), "核对数量")
        self.submit("review", self.pmc, "本版已有")
        self.submit("design", dict(self.sale, production_sheet=sheet("green")))
        self.submit("review", self.pmc)
        row = self.order.steps.filter(kind="erp_pmc").last()
        prefill = self.staff["material"].get(self.url("material")+f"&erp_line=M&erp_pmc={row.pk}")
        self.assertEqual(prefill.context["form"].initial, dict(item="A", material="M", name="红带", unit="码", usage="1.5"))
        self.submit("material", dict(self.buy, usage="1.6"), "符合本款审核配置")
        self.submit("material", self.buy)
        self.submit("review", dict(decision="核对通过", note="逐项核对", sample="样"))
        self.assertTrue(state(self.order)["approved"])


class ErpTests(ErpFixture):
    def test_full_order_through_reconciliation_and_refund(self):
        self.approved()
        self.step("contract", contract="C1", amount=600, deposit=0, balance_date=day(6), terms="模拟")
        self.submit("report", self.plan, "合格到货")
        self.submit("stock", self.receipt)
        self.submit("report", self.issue, "先安排")
        plan = self.submit("report", self.plan)
        self.submit("report", dict(self.issue, amount=151), "超过可用数量")
        self.submit("report", self.issue)
        self.assertEqual(state(self.order)["materials"]["M"].free, 0)
        self.submit("report", dict(plan=plan.pk, day=day(), used=150, waste=0, hours=2, operator="班",
                                   bad=0, good=100))
        self.step("quality", item="A", day=day(), checked=10, defects=0, decision="通过", note="模拟")
        self.step("pack", item="A", first=1, length=40, width=30, height=20, net=10, gross=12,
                  marks="确认", confirmed_marks="on")
        settle = dict(action="erp_reconcile", confirmed="on", note="核对流水")
        self.submit("payment", settle, "实际出运")
        for stage in ("已订舱", "已报关", "已出运", "已交提单副本"):
            self.step("ship", stage=stage, ref="S", day=day(), note="模拟")
        receipt = dict(direction="客户到账", day=day(), amount=500, ref="R1", note="模拟")
        first = self.submit("payment", receipt)
        gap = self.submit("payment", settle)
        self.assertEqual(gap.details["basis"]["result"], "差异待核对")
        self.submit("payment", settle, "此版已记录")
        second = self.submit("payment", dict(receipt, ref="R2", amount=100))
        self.assertFalse(self.staff["payment"].get(self.url("payment")).context["erp_done"])
        cleared = self.submit("payment", settle)
        self.assertEqual(cleared.details["basis"]["payments"], [first.pk, second.pk])
        self.assertEqual(cleared.details["basis"]["result"], "已核销")
        self.submit("payment", dict(receipt, ref="F1", amount=20, direction="客户退款"))
        self.assertFalse(self.staff["payment"].get(self.url("payment")).context["erp_done"])
        self.assertEqual(self.submit("payment", settle).details["basis"]["balance"], "20")
        self.assertFalse(state(self.order)["released"])
        self.assertNotContains(self.staff["payment"].get(self.url("payment")), "PRIVATE-MILL")

    def test_bom_revisions_owner_copy_and_cancellation(self):
        bom = self.step("assign", **self.bom)
        self.submit("design", dict(self.sale, production_sheet=sheet()))
        self.submit("review", self.pmc)
        self.step("assign", **dict(self.bom, components="M|红带|码|2"))
        self.submit("material", self.buy, "PMC")
        self.submit("review", self.pmc, "当前配置")
        self.step("assign", action="erp_cancel", note="暂停", confirmed="on")
        self.submit("design", dict(self.sale, production_sheet=sheet()), "已撤销")
        another = TradeOrder.objects.create(owner=self.owner, number="ERP-2", customer="Q", currency="CNY", due=day())
        query = f"?order={another.pk}&tab=assign&erp_template={bom.pk}"
        self.assertContains(self.client.get(self.ops+query), self.bom["components"])
        self.assertFalse(another.steps.exists())

    def test_ordinary_xlsx_and_refused_sheet(self):
        from openpyxl import Workbook
        self.step("assign", **self.bom)
        book = Workbook()
        book.active.append(["款号", "数量", "生产要求"])
        book.active.append(["A", 100, "按封样"])
        output = BytesIO()
        book.save(output)
        raw = output.getvalue()
        self.submit("design", dict(self.sale, production_sheet=SimpleUploadedFile("A.xlsx", b"invalid")), "无法读取")
        record = self.submit("design", dict(self.sale, production_sheet=SimpleUploadedFile("A.xlsx", raw)))
        downloaded = self.staff["review"].get(self.url("review") + f"&erp_sheet={record.pk}")
        self.assertEqual(b"".join(downloaded.streaming_content), raw)
        self.step("assign", member="qa-review", duty="review", method="撤回")
        self.assertEqual(self.staff["review"].get(self.url("review") + f"&erp_sheet={record.pk}").status_code, 403)

    def test_task_list_default_tab_and_scalar_denials(self):
        self.step("assign", **self.bom)
        client = self.staff["design"]
        root = self.tasks + f"?order={self.order.pk}"
        self.assertContains(client.get(root), 'name="production_sheet"')
        self.submit("design", dict(self.sale, item=["BAD", "A"], production_sheet=sheet()), "重复")
        data = dict(self.sale, production_sheet=sheet(), revision=self.order.revision,
                    csrfmiddlewaretoken=client.cookies["csrftoken"].value)
        self.assertEqual(client.post(root, data).status_code, 302)
        self.order.refresh_from_db()
        self.step("assign", member="qa-design", duty="review", method="分配")
        denied = client.post(self.url("review"), dict(self.pmc, revision=self.order.revision,
                             csrfmiddlewaretoken=client.cookies["csrftoken"].value))
        self.assertContains(denied, "须由其他人员")
        self.submit("review", dict(self.pmc, revision=0), "本单已更新")
        self.submit("review", dict(self.pmc, confirmed="true"), "请确认")
        self.assertFalse(self.order.steps.filter(kind="erp_pmc").exists())

    def test_reassign_requires_new_authority(self):
        self.approved()
        self.submit("stock", self.receipt)
        self.submit("stock", self.plan, status=403)
        self.step("assign", member="qa-report", duty="report", method="撤回")
        self.assertEqual(self.staff["report"].get(self.url("report")).status_code, 403)
        self.step("assign", member="qa-report", duty="report", method="分配")
        self.submit("report", self.plan, status=403)
        self.step("assign", action="erp_producer", producer="qa-report", confirmed="on")
        self.submit("report", self.plan)
