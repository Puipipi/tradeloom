from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase

from workbench.customers import chinese_evidence, profile
from workbench.customers.service import CustomerError
from workbench.models import Customer, CustomerObservation
from workbench.tests.test_customer_evidence import EvidenceFixtureMixin


class ChineseCueTests(SimpleTestCase):
    def cues(self, *lines):
        marks = list(chinese_evidence.extract("synthetic", lines, {"王":["w"],"李":["l"]}, {"SO-12":["o12"],"SO-13":["o13"]}))
        for mark in marks:
            for c in [mark["evidence"], *mark["related"]]:
                self.assertEqual(lines[c["line"]-1][c["start"]:c["end"]], c["quote"])
        return marks

    def test_conditions_formats_shortlist_and_evidence(self):
        marks = self.cues("王：SO-12 这次可晚两天，下次交期必须保证。",
            "王：别给我换面料。","王：以后，别发长表，给我一页对比图。",
            "王：你按耐洗程度挑两款给我就行。","王：先给我水洗报告再下单。",
            "王：先看颜色，样品不错。","销售：我们推荐三款。","王：可以降价？")
        categories = [m["category"] for m in marks]
        self.assertEqual(categories.count("information_format"), 2)
        self.assertEqual(categories.count("trade_off"), 1)
        self.assertEqual(categories.count("shortlist"), 1)
        self.assertEqual(categories.count("purchase_evidence"), 1)
        first, second = marks[:2]
        self.assertEqual((first["scope"],first["order_id"]),("order_only","o12"))
        self.assertEqual((second["scope"],second["order_id"]),("future",""))
        self.assertEqual(first["group_id"],second["group_id"])
        self.assertEqual(next(m for m in marks if m["category"]=="shortlist")["details"],{"criteria":"耐洗程度","quantity":"两款"})

    def test_answered_vs_unanswered_separate_speakers_and_orders(self):
        marks = self.cues("王：SO-12 含税到门价？","李：样品几天到？","销售：我查一下。",
                          "王：SO-12 到门价有了吗？","销售：报价680元。","王：SO-12 到门价有了吗？")
        repeated = [m for m in marks if m["category"]=="repeated_question"]
        self.assertEqual([m["evidence"]["line"] for m in repeated],[4])
        self.assertEqual(repeated[0]["related"][0]["line"],1)

    def test_decision_authority_feedback_conflicts_and_negation(self):
        marks = self.cues("王：终端客户说必须用红色，我们还没决定。","王：SO-12 面料很好，交期太慢。",
                          "王：SO-13 服务不满意。","王：交期可以晚两天。","王：交期不能晚。")
        quoted = next(m for m in marks if m["category"]=="red_line")
        self.assertEqual((quoted["speaker"],quoted["decision_maker"],quoted["details"]["reported"]),("王","终端客户",True))
        self.assertEqual([(m["category"],m["details"]["sentiment"],m["order_id"]) for m in marks if m["category"].endswith("feedback")],
            [("product_feedback","positive","o12"),("service_feedback","negative","o12"),("service_feedback","negative","o13")])
        self.assertEqual(marks[-1]["related"][0]["line"],4)

    def test_conjunction_scope_and_negated_documents(self):
        rows = self.cues("王：SO-12 质量不错但物流太慢。","王：不需要先给报告或证书就可以下单。",
                         "销售：方案A/方案B/方案C。","王：就选C。")
        reactions = [(m["category"],m["details"]["sentiment"],m["evidence"]["quote"])
                     for m in rows if m["category"].endswith("feedback")]
        self.assertEqual(reactions,[("product_feedback","positive","SO-12 质量不错"),("service_feedback","negative","物流太慢")])
        self.assertFalse(any(m["category"]=="purchase_evidence" for m in rows))
        self.assertTrue(next(m for m in rows if m["category"]=="selection")["details"]["resolved"])

    def test_unique_choice_context_and_ambiguity(self):
        marks = self.cues("王：推荐一下。","销售：方案A便宜，方案B快，方案C可定制。",
                          "王：不选C，选B。","销售：A快/B便宜/C耐洗。","王：就按 C 打样。","王：如果选C呢？")
        choices = [m for m in marks if m["category"]=="selection"]
        self.assertEqual([(m["details"]["choice"],m["details"]["resolved"]) for m in choices],[("B",True),("C",False)])
        self.assertEqual(choices[0]["related"][0]["speaker"],"销售")
        self.assertEqual(choices[1]["related"],[])
        self.assertEqual(next(m for m in marks if m["category"]=="option_rejection")["details"]["choice"],"C")


class ChineseEvidenceStorageTests(EvidenceFixtureMixin, TestCase):
    def test_marks_paged_scoped_and_reviewed(self):
        title = "Buyer：这次可晚两天，下次交期必须保证。"
        source = profile.import_chat(self.company, SimpleUploadedFile("中文.txt", ("\n".join([title]*35)).encode()))["source_id"]
        first = profile.analysis_marks(self.company,source,0,20)
        self.assertEqual(first["total"],70)
        last = profile.analysis_marks(self.company,source,60,20)
        self.assertIsNone(last["next_offset"])
        self.assertEqual(last["items"][-1]["evidence"]["line"],35)
        other = Customer.objects.create(display_name="另一公司")
        with self.assertRaises(CustomerError):
            profile.analysis_marks(other.pk,source)
        mark = first["items"][0]
        data = {"kind":"explicit","aspect":"交期","statement":"本次可晚两天",
                "citations":[{"source_id":source,"start":1,"end":1,"speaker":"Buyer","role":"buyer","contact_id":self.contact}],
                "mark_ids":[mark["id"]]}
        one = profile.propose(self.company,source,data)
        two = profile.propose(self.company,source,{**data,"mark_ids":[first["items"][1]["id"]]})
        self.assertNotEqual(one["id"],two["id"])
        self.assertEqual(one["status"],"pending")
        self.assertEqual(profile.propose(self.company,source,data)["id"],one["id"])
        verified = profile.review(self.company,one["id"],{"status":"verified"})
        self.assertEqual(verified["marks"][0]["evidence"]["quote"],"这次可晚两天")
        self.assertEqual(CustomerObservation.objects.filter(source_id=source).count(),2)
        with self.assertRaisesMessage(CustomerError,"invalid_evidence_mark"):
            profile.propose_mark(self.company,self.source,mark["id"])
