from unittest import TestCase

from enterprise_portal.owner_inquiry_analysis import analyze_owner_inquiry_excerpt, InquiryAnalysisError


class SelectedCodeTests(TestCase):
    def prices(self, topic, *lines):
        answer = analyze_owner_inquiry_excerpt("\n".join(lines), "Buyer", "Seller", topic)
        brief = answer["axes"]["project"]["brief"]
        return [q["line"] for item in brief if item["name"] == "买方目标价" for q in item["quotes"]]

    def test_next_buyer_price_does_not_belong_to_the_previous_code(self):
        self.assertEqual(self.prices("SYN-R", "Buyer: SYN-R 目标价 USD 2.30/卷",
                                     "Seller: SYN-R 目标价 USD 4.90", "Buyer: syn-x 目标价 8元。"), [1])

    def test_mixed_rows_and_longer_codes_do_not_match(self):
        self.assertEqual(self.prices("AB_10", "Buyer: AB_10 目标价 2元。", "Seller: AB_10 可以。",
                                     "Buyer: AB_100 目标价 9元。", "Buyer: AB_10 与 AB_11 目标价 12元。"), [1])
        with self.assertRaises(InquiryAnalysisError):
            self.prices("SYN-R", "Buyer: SYN-R2 目标价 8元。", "Seller: SYN-R 收到。")

    def test_unmarked_continuation_and_explicit_reselection(self):
        self.assertEqual(self.prices("SYN-R", "Buyer: SYN-R 需要丝带。", "Seller: SYN-R 收到。",
                                     "Buyer: 目标价 2元。", "Buyer: SKU-X 目标价 9元。",
                                     "Buyer: SYN-R 目标价 3元。"), [3, 5])
        self.assertEqual(self.prices("蓝色丝带", "Buyer: 蓝色丝带目标价 3元。", "Seller: 蓝色丝带收到。"), [1])
