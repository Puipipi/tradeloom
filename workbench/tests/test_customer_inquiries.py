from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from workbench.customers import inquiries, profile
from workbench.customers.service import CustomerError
from workbench.models import Customer, CustomerAction, CustomerEvent, Product, ProductRevision, Task
from workbench.tests.test_customer_evidence import EvidenceFixtureMixin


class InquiryTests(EvidenceFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.new = Customer.objects.create(display_name="合成新客户")

    def import_inquiry(self, *lines):
        return profile.import_chat(self.new.pk, SimpleUploadedFile("初次询问.txt","\n".join(lines).encode()))["source_id"]

    def run_case(self, *lines, topic=""):
        sid=self.import_inquiry(*lines)
        sel={"start":1,"end":len(lines),"buyer":"买家","staff":["销售"],"topic":topic}
        return inquiries.assess(self.new.pk,sid,sel)

    def test_one_question_and_distinct_speaker_progress(self):
        result=self.run_case("买家：这款多少钱一米？","销售：可以先打样。","销售：样品已寄。")
        self.assertEqual(result["action"]["kind"],"clarify")
        self.assertIn("每米单价",result["action"]["reason"])
        self.assertEqual(result["action"]["question"].count("？"),1)
        findings=result["axes"]["progress"]["findings"]
        self.assertEqual([f["kind"] for f in findings],["seller_suggestion","seller_completed"])
        self.assertFalse(CustomerEvent.objects.filter(customer=self.new).exists())

    def test_sample_action_and_no_unearned_progress(self):
        action=self.run_case("买家：色号是 PANTONE 186 C，按你们的起订量打样一般多久？")["action"]
        self.assertEqual(action["kind"],"quote_sample")
        for line in ["买家：色号明天再给。","买家：还没发 PANTONE 186 C。"]:
            result=self.run_case(line,"销售：可以先打样。")
            self.assertFalse(any(f["kind"]=="buyer_completed" for f in result["axes"]["progress"]["findings"]))

    def test_refusals_are_quote_specific_and_supported(self):
        buyer="买家：定制要50.5米，现货不接受。"
        for terms in ["最低起订不是500米","我建议起订500米","不需要500米起订","我猜500米起订","现货500米起订",
                      "500码起订","500米起订吗？","其他供应商500米起订","起订量预计500米"]:
            result=self.run_case(buyer,"销售："+terms)
            self.assertNotEqual(result["action"]["kind"],"stop_quote",terms)
        result=self.run_case(buyer,"销售：定制最低起订5,000米。")
        self.assertEqual(result["action"]["kind"],"stop_quote")
        self.assertEqual(self.run_case(buyer,"销售：定制最低起订500米。","买家：改成现货也可以。")["action"]["kind"],"clarify")
        self.assertNotEqual(self.run_case("买家：红丝带定制50米，现货不接受。","销售：蓝丝带最低起订500米。",topic="红丝带")["action"]["kind"],"stop_quote")

    def test_anchor_and_prefix_followup(self):
        sid=self.import_inquiry("[2027-06-11] 买家：已列入下一季候选清单，九月再联系我们。","买家：周五评审。")
        sel={"start":1,"end":1,"buyer":"买家","staff":["销售"]}
        first=inquiries.assess(self.new.pk,sid,sel)
        self.assertEqual(first["action"]["due_on"],"2027-09-01")
        self.assertEqual(first["action"]["window"],"2027-09-01 至 2027-09-30")
        task=inquiries.followup(self.new.pk,sid,first["id"])
        later=inquiries.assess(self.new.pk,sid,{**sel,"end":2})
        self.assertEqual(task["id"],inquiries.followup(self.new.pk,sid,later["id"])["id"])
        self.assertEqual(task["citations"][0]["line"],1)
        result=self.run_case("买家：下一季备选，九月再联系。")
        self.assertEqual(result["action"]["kind"],"defer")
        self.assertEqual(result["action"]["due_on"],"")

    def test_later_stop_closes_only_its_previous_task(self):
        sid=self.import_inquiry("买家：这款多少钱一米？","买家：定制50米。","销售：本款定制500米起订。","买家：现货不接受。")
        sel={"start":1,"end":1,"buyer":"买家","staff":["销售"]}
        first=inquiries.assess(self.new.pk,sid,sel)
        task=inquiries.followup(self.new.pk,sid,first["id"])
        last=inquiries.assess_for_staff(self.new.pk,sid,{**sel,"end":4})
        self.assertEqual(last["action"]["kind"],"stop_quote")
        self.assertEqual(CustomerAction.objects.get(pk=task["id"]).status,"dismissed")
        with self.assertRaises(CustomerError):
            inquiries.followup(self.new.pk,sid,first["id"])

    def test_shared_source_isolation_and_long_text(self):
        text="买家："+"谢谢"*280+"多少钱一米？"
        sid=self.import_inquiry(text)
        data={"start":1,"end":1,"buyer":"买家","staff":[]}
        row=inquiries.assess(self.new.pk,sid,data)
        with self.assertRaises(CustomerError):
            inquiries.assess(self.company,sid,data)
        profile.import_chat(self.company,SimpleUploadedFile("相同聊天.txt",text.encode()))
        other=inquiries.assess(self.company,sid,data)
        self.assertNotEqual(row["id"],other["id"])
        with self.assertRaises(CustomerError):
            inquiries.followup(self.company,sid,row["id"])

    def test_catalog_assessment_uses_exact_sku_revision_and_field(self):
        now=timezone.now()
        task=Task.objects.create(title="测试目录",mode="csv",status="confirmed",created_at=now,updated_at=now)
        product=Product.objects.create(task=task,position=0,sku="SKU-A",name="缎带",category="织带",size="10mm",color="红色",material="涤纶",created_at=now,updated_at=now)
        rev=ProductRevision.objects.create(product=product,version=1,status="confirmed",snapshot={"size":"10mm","color":"红色","material":"涤纶"})
        row=self.run_case("买家：SKU-A，需要蓝色，材质要涤纶。",topic="SKU-A")
        facts={f["catalog_ref"]["field"]:f for f in row["axes"]["fit"]["findings"] if "catalog_ref" in f}
        self.assertEqual(facts["color"]["comparison"],"different")
        self.assertEqual(facts["material"]["comparison"],"matched")
        self.assertEqual(facts["color"]["catalog_ref"]["revision_id"],rev.pk)
        self.assertIn("卖方适用于此款的起订量",row["unknowns"])
        self.assertNotEqual(row["action"]["kind"],"stop_quote")
        unrelated=self.run_case("买家：SKU-B，需要蓝色。",topic="SKU-B")
        self.assertFalse(any("catalog_ref" in f for f in unrelated["axes"]["fit"]["findings"]))
