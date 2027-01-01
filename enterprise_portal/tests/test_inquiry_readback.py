from unittest import TestCase

from enterprise_portal.owner_inquiry_analysis import analyze_owner_inquiry_excerpt


def preview(buyer, seller="最低起订量 500 米"):
    return analyze_owner_inquiry_excerpt(
        f"买方: SKU-A 只接受定制，现货不行。{buyer}\n卖方: SKU-A {seller}", "买方", "卖方", "SKU-A")


class InquiryReadbackTests(TestCase):
    def test_callback_needs_a_buyer_window_that_is_still_current(self):
        for text in ("请明天联系工厂。", "明天发货后联系的是工厂。", "我下周联系供应商。",
                     "明天自己跟进。", "下周再联系。取消刚才的约定。", "下周再联系。暂时别打电话了。",
                     "工厂下周会联系我。", "下周再联系。改天再说。", "下周再联系。明天不要给我发消息。"):
            with self.subTest(text=text):
                result = preview(text)
                self.assertNotEqual(result["action"]["kind"], "defer")
                self.assertFalse(any(r["kind"] == "contact_window" for r in result["axes"]["progress"]["findings"]))
        for text in ("请明天联系我", "请下周三下午3点联系我确认报价", "下周再谈", "周五再找我"):
            with self.subTest(text=text):
                self.assertEqual(preview(text)["action"]["kind"], "defer")
        result = preview("下周再联系。取消刚才的约定。请周五联系我。")
        self.assertEqual(result["action"]["citations"], [{"line": 1, "quote": "请周五联系我"}])

    def test_contact_requires_a_firm_buyer_window_in_the_same_clause(self):
        for text in ("下周不方便联系。", "明天可以联系吗？", "我们下周不能联系。", "下周联系？",
                     "明天暂时无法联系。", "如果方便，下周联系。", "下周联系，可以吗？", "明天方便联系么",
                     "可能下周再联系。", "不要下周联系。", "明天出货。联系方式已提供。",
                     "下周再联系，可以么", "下周联系，暂时还没定。",
                     "明天出货，欢迎联系。", "明天发货，联系人是小陈。", "下周再联系。请勿联系。"):
            with self.subTest(text=text):
                result = analyze_owner_inquiry_excerpt(
                    f"Buyer: SKU-A {text}\nSeller: SKU-A 可以生产。", "Buyer", "Seller", "SKU-A")
                self.assertEqual(result["action"]["kind"], "clarify")
                progress = result["axes"]["progress"]
                self.assertFalse(any(row["kind"] == "contact_window" for row in progress["findings"]))
                self.assertNotEqual(progress["status"], "committed")

    def test_firm_contact_uses_only_the_selected_buyers_clause(self):
        result = analyze_owner_inquiry_excerpt(
            "Buyer: SKU-A2 下周再联系。\nSeller: SKU-A 明天可以联系。\n"
            "Buyer: SKU-A 今天不方便联系，请下周三再联系。价格呢？\n"
            "Buyer: SKU-B 周五联系。", "Buyer", "Seller", "SKU-A")
        expected = {"line": 3, "quote": "请下周三再联系"}
        self.assertEqual(result["action"]["kind"], "defer")
        self.assertEqual(result["action"]["citations"], [expected])
        self.assertEqual(result["axes"]["progress"]["status"], "committed")
        self.assertEqual([row["citation"] for row in result["axes"]["progress"]["findings"]
                          if row["kind"] == "contact_window"], [expected])
        agreed = preview("我们会寄样品。下周再联系。")
        self.assertEqual(agreed["action"]["kind"], "defer")
        self.assertIn("buyer_commitment", [row["kind"] for row in agreed["axes"]["progress"]["findings"]])
        self.assertNotEqual(preview("我明天会联系你。")["action"]["kind"], "defer")

    def test_firm_terms_survive_separate_questions_without_borrowing_citations(self):
        result = analyze_owner_inquiry_excerpt(
            "Seller: SKU-A 预算 USD 90，明天发货。\nBuyer: SKU-B 预算 USD 15。\n"
            "Buyer: SKU-A，预算 USD 1,250.75，明天能发货吗？\n"
            "Buyer: 价格呢？7月5日出货。可以寄样吗？\n"
            "Buyer: Budget EUR 2.35. When can you ship?\nBuyer: 目标价 2.50 元，包装呢？\n"
            "Buyer: SKU-A2 下周交货。",
            "Buyer", "Seller", "SKU-A")
        brief = {row["name"]: row["quotes"] for row in result["axes"]["project"]["brief"]}
        self.assertEqual(brief["买方目标价"], [{"line": 3, "quote": "预算 USD 1,250.75"},
                                                {"line": 5, "quote": "Budget EUR 2.35"},
                                                {"line": 6, "quote": "目标价 2.50 元"}])
        self.assertEqual(brief["出货与到货要求"], [{"line": 4, "quote": "7月5日出货"}])
        terms = preview("预算 USD 2.30，暂定明天交付。")["axes"]["project"]["brief"]
        self.assertEqual(terms[2]["quotes"], [{"line": 1, "quote": "预算 USD 2.30"}])
        self.assertEqual(terms[3]["quotes"], [])

    def test_unconfirmed_price_and_delivery_are_not_requirements(self):
        for text in ("预算可能是 3.50 美元", "预算约 USD 2.30", "目标价 USD 2.50，可以吗？",
                     "预算 USD 3，待确认", "预算 USD 3.5 未确认", "estimated budget EUR 2.50",
                     "预算 2 元？", "暂定明天交付", "下周发货待确认", "明天不能交货",
                     "预计 7月5日出货", "delivery next week TBD", "如果可以，明天发货",
                     "下周发货还没确定", "Budget USD 2.30, subject to approval."):
            with self.subTest(text=text):
                project = preview(text)["axes"]["project"]
                self.assertFalse(any(row["quotes"] for row in project["brief"][2:]))
                self.assertFalse(any(row["kind"] == "deadline" for row in project["findings"]))

    def test_buyer_only_summary_preserves_terms_and_distinct_dates(self):
        result = analyze_owner_inquiry_excerpt(
            "Buyer: SKU-A，宽度 25mm，采购 1,200 rolls，目标单价 USD 2.30/卷，7月5日出货。\n"
            "Seller: SKU-A 目标价 USD 4.90，8月15日交货。\n"
            "Buyer: SKU-A target price EUR 2/roll, delivery 2027-08-17.\n"
            "Buyer: SKU-B 目标价 5元。", "Buyer","Seller","SKU-A")
        groups = {row["name"]:row["quotes"] for row in result["axes"]["project"]["brief"]}
        self.assertEqual(groups["规格与颜色"], [{"line":1,"quote":"宽度 25mm"}])
        self.assertEqual(groups["采购数量"], [{"line":1,"quote":"1200 卷"}])
        self.assertEqual([q["line"] for q in groups["买方目标价"]],[1,3])
        self.assertEqual([q["quote"] for q in groups["出货与到货要求"]],["7月5日出货","delivery 2027-08-17."])
        for text in ("目标价 20", "不是目标价 2元","目标价 USD 8 吗？","上次目标价 2元","下周再联系",
                     "第 3 次询问目标价 USD 待确认", "目标价 3 个款式待核"):
            self.assertFalse(any(r["quotes"] for r in preview(text)["axes"]["project"]["brief"]))

    def test_explicitly_pending_specs_stay_unknown_without_hiding_stated_terms(self):
        for text in ("宽度待确认，颜色未定。", "规格未确认。", "颜色待定。", "width TBD", "colour to be confirmed",
                     "宽度不是 25mm。", "上次宽度 25mm。", "宽度 25mm 吗？", "宽度未知。", "width unknown"):
            with self.subTest(text=text):
                project = preview(text)["axes"]["project"]
                self.assertIn("具体规格", project["unknowns"])
                self.assertFalse(any(row["kind"] == "spec" for row in project["findings"]))
                self.assertEqual(project["brief"][0]["quotes"], [])
        for text in ("宽度 25mm，颜色待定。", "宽度 25mm，交期待确认。"):
            with self.subTest(text=text):
                project = preview(text)["axes"]["project"]
                self.assertNotIn("具体规格", project["unknowns"])
                self.assertEqual(project["brief"][0]["quotes"], [{"line": 1, "quote": "宽度 25mm"}])
        project = preview("Width 25.5mm. Color TBD.")["axes"]["project"]
        expected = [{"line": 1, "quote": "Width 25.5mm"}]
        self.assertNotIn("具体规格", project["unknowns"])
        self.assertEqual(project["brief"][0]["quotes"], expected)
        self.assertEqual([row["citation"] for row in project["findings"] if row["kind"] == "spec"], expected)

    def test_whole_order_and_pack_lengths_do_not_compete(self):
        for text in ("单卷长度 3 米", "规格 5米/卷", "100-200 米", "要 0米", "3个工作日交付",
                     "货号 PO-98 米", "每包 30件", "25mm × 3m", "100 to 200 meters", "5m per roll",
                     "1.2m x 5m", "Not 20 meters", "样品 2米", "100–200 米","sample 5m",
                     "颜色 3 个", "要 3个款式", "货号：100米"):
            with self.subTest(text=text):
                result = preview(text)
                self.assertIn("买方采购数量",result["axes"]["project"]["unknowns"])
                self.assertNotEqual(result["action"]["kind"], "stop_quote")
        self.assertEqual(preview("数量 200米，单卷 3 米")["action"]["kind"], "stop_quote")
        self.assertEqual(preview("数量 1,200 rolls，每卷 3 米","MOQ: 2,000 卷")["action"]["kind"],"stop_quote")
        for seller in ("MOQ 500 米？", "MOQ 200-500 米", "MOQ 700 码", "每卷长度 500 米，MOQ 50 米"):
            self.assertNotEqual(preview("采购 200米",seller)["action"]["kind"],"stop_quote")
        self.assertNotEqual(preview("数量 1,200 米")["action"]["kind"],"stop_quote")
