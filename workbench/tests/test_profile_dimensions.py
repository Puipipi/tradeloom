from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from workbench.customers import profile
from workbench.tests.test_customer_evidence import EvidenceFixtureMixin


class ProfileDimensionTests(EvidenceFixtureMixin, TestCase):
    def source_for(self, text):
        upload = SimpleUploadedFile("profile.txt", text.encode())
        return profile.import_chat(self.company, upload)["source_id"]

    def candidates(self, source):
        return {m["details"]["signal"]:m for m in profile.analysis_marks(self.company,source,0,50)["items"]
                if "signal" in m["details"]}

    def test_dimensions_and_attribution(self):
        text = "\n".join("Buyer："+line for line in [
            "给我一次报到底，我手里有另外两家的价。",
            "你先筛两款，把检测数据都给我，我自己定。",
            "这单晚两天可以，颜色一定要和上批一致。",
            "我看着没问题，质检要报告才放行。",
            "布没问题，但改了交期都没人提前告诉我，我在老板面前很被动。",
            "销售说“为了耐洗我愿意多付”。","终端说为了耐洗愿意多付。",
            "如果更耐洗，我愿意多付吗？","A比B更耐洗吗？"])
        marks = self.candidates(self.source_for(text))
        self.assertEqual(set(marks),{"single_quote","compare_prices","shortlist","raw_data","self_decides",
            "conditional_tradeoff","personal_acceptance","proof","product_acceptance","notice","position"})
        self.assertEqual(marks["proof"]["decision_maker"],"质检")
        self.assertEqual(marks["conditional_tradeoff"]["scope"],"order_only")
        self.assertEqual(marks["notice"]["details"]["polarity"],"negative")
        self.assertEqual(marks["product_acceptance"]["details"]["polarity"],"positive")
        self.assertIn("转发",marks["position"]["details"]["recommendation"])
        more=self.candidates(self.source_for("Buyer：如果更耐洗，我愿意多付五元。\nBuyer：A比B更耐洗。"))
        self.assertEqual(more["compared_options"]["details"]["options"],["A","B"])
        self.assertEqual(more["value_premium"]["details"]["condition"],"更耐洗")

    def test_reviewed_independent_orders_and_scoped_summary(self):
        orders = profile.analysis_context(self.company,self.source)["orders"]
        for ix,order in enumerate(orders):
            source = self.source_for("Buyer：你先筛两款。\nBuyer："+("我自己定。" if ix<2 else "最终由你定。")+f"\nSales：第{ix}次沟通")
            marks = self.candidates(source)
            for signal,mark in marks.items():
                row = profile.propose_mark(self.company,source,mark["id"])
                citations = [dict(c,order_id=order["id"]) for c in row["citations"]]
                profile.review(self.company,row["id"],{"status":"verified","citations":citations})
        snapshot = profile.profile(self.company)["profile_dimensions"]
        seq, = snapshot["sequences"]
        self.assertEqual((seq["steps"],seq["order_count"],seq["contrary_count"]),(["委托初筛","保留最终决定权"],2,1))
        self.assertEqual(len(seq["contrary"][0]["citations"]),2)
        self.assertEqual(profile.reviewed_sequences(self.company,self.source)["sequences"],[])
        redacted, = profile.reviewed_sequences(self.company,source)["sequences"]
        self.assertEqual(set(redacted),{"steps","sequence_key","order_count","contrary_count","contact_id"})
        row_id=seq["support"][0]["observation_ids"][0]
        profile.review(self.company,row_id,{"status":"verified","statement":"撤回先前解释，复核后仅保留原话作为参考。","basis":"assistant_inferred"})
        self.assertEqual(profile.profile(self.company)["profile_dimensions"]["sequences"],[])

    def test_quoted_third_party_and_conditional_context(self):
        source = self.source_for("Buyer：终端客户说“必须用红色”。\nBuyer：如果项目启动，你先筛两款。\nBuyer：同事说，如果更耐洗，我愿意多付。")
        marks = profile.analysis_marks(self.company,source,0,50)["items"]
        red = next(m for m in marks if m["category"]=="red_line")
        self.assertEqual((red["decision_maker"],red["details"]["reported"]),("终端客户",True))
        shortlist = next(m for m in marks if m["category"]=="profile_shortlist")
        self.assertTrue(shortlist["details"]["hypothetical"])
        self.assertFalse(any(m["category"]=="profile_value_premium" for m in marks))

    def test_only_contrary_or_negated_substring_is_not_customer_assertion(self):
        from workbench.customers.service import CustomerError
        source = self.source_for("Buyer：我需要到门价。\nBuyer：我不愿意多付。")
        mark = self.candidates(source)["single_quote"]
        row = profile.propose_mark(self.company,source,mark["id"])
        with self.assertRaisesMessage(CustomerError,"direct_profile_evidence_required"):
            profile.review(self.company,row["id"],{"status":"verified","statement":"客户要最低价",
                "citations":[dict(row["citations"][0],signal="contrary")]})
        candidate = profile.propose(self.company,source,dict(row,mark_ids=[],statement="愿意多付",
            citations=[dict(row["citations"][0],start=2,end=2)]))
        with self.assertRaisesMessage(CustomerError,"direct_profile_evidence_required"):
            profile.review(self.company,candidate["id"],{"status":"verified"})

    def test_upgrade_rejects_new_stale_keys_but_retains_existing_review_and_identity(self):
        from workbench.customers import chinese_evidence
        from workbench.customers.service import CustomerError
        with patch.object(chinese_evidence,"VERSION",1):
            source = self.source_for("Buyer：这次晚两天可以。")
            old = next(m for m in profile.analysis_marks(self.company,source)["items"] if m["category"]=="trade_off")
            proposal = profile.propose_mark(self.company,source,old["id"])
            original = profile.review(self.company,proposal["id"],{"status":"verified"})
        fresh = next(m for m in profile.analysis_marks(self.company,source)["items"] if m["category"]=="trade_off")
        self.assertNotEqual(old["id"],fresh["id"])
        with self.assertRaisesMessage(CustomerError,"invalid_evidence_mark"):
            profile.propose_mark(self.company,source,old["id"])
        retained = profile.review(self.company,original["id"],{"status":"verified","recommendation":"复核旧版原文"})
        self.assertEqual(retained["marks"], original["marks"])
        self.assertEqual(profile.propose_mark(self.company,source,fresh["id"])["id"],original["id"])
