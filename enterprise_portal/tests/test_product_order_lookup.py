"""Scoped navigation from an existing batch product to one matching owner order."""
from datetime import timedelta
from html import unescape
from urllib.parse import parse_qs, urljoin, urlsplit
import re
from uuid import uuid4

from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeAssignment, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer, Product, Task
from . import test_trade_handoff as workflow


class ProductOrderLookupTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        now = timezone.now()
        batch = Task.objects.create(title="Batch fixture", mode="test", status="completed", created_at=now, updated_at=now)
        self.product = Product.objects.create(task=batch, position=1, sku="SKU-82", name="Ribbon",
                                              created_at=now, updated_at=now)
        self.url = reverse("enterprise-workbench-product-detail", args=[self.product.pk])
        self.list_url = reverse("enterprise-workbench-products")
        self.order = self.add_order("Order-82", "Buyer-A")

    def add_order(self, number, customer, owner=None):
        return TradeOrder.objects.create(owner=owner or self.owner, number=number, customer=customer,
                                         currency="USD", due=timezone.localdate())

    def design(self, part="CP-A", sku="SKU-82", paper="Blue tube", units=12):
        return self.step("design", item=sku, name="Ribbon", customer_part=part, request="PRIVATE-REQUEST",
                         spec="PRIVATE-INSTRUCTION", color="Color-31", width="38mm", length="20m",
                         qty=120, per_box=units, code="4006381333931" if sku == "SKU-82" else "",
                         carton_code="5901234123457" if sku == "SKU-82" else "",
                         paper=paper, sample="PRIVATE-SAMPLE", file="PRIVATE-FILE")

    def test_list_to_detail_and_exact_order_links_retain_product_filters_without_writes(self):
        self.design("OLD-PART", paper="OLD-TUBE")
        self.design()
        self.design("PRIVATE-DIFFERENT-SKU", sku="SKU-820", paper="PRIVATE-TUBE")
        before = (Product.objects.count(), TradeStep.objects.count(), self.order.revision)
        listing = self.client.get(self.list_url, {"q": "SKU-82", "batch": self.product.task_id})
        link = listing.context["products"][0]["detail_url"]
        detail = self.client.get(link)
        self.assertContains(detail, 'name="sku_order"')
        self.assertContains(detail, str(self.order.pk))
        self.assertNotContains(detail, "Buyer-A")
        self.assertNotContains(detail, "CP-A")
        form = detail.content.decode().split('action="#sku-orders">', 1)[1].split('</form>', 1)[0]
        fields = {k: unescape(v) for k, v in re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form)}
        self.assertEqual({k: [v] for k, v in fields.items()}, parse_qs(urlsplit(link).query, keep_blank_values=True))
        fields["sku_order"] = re.search(r'<option value="([^"]+)">Order-82</option>', form).group(1)
        selected = self.client.get(self.url, fields)
        for text in ("Buyer-A", "CP-A", "Blue tube", "4006381333931", "5901234123457", "38mm",
                     "20m", "Color-31", "每箱件数", "尚无版本记录"):
            self.assertContains(selected, text)
        for text in ("OLD-PART", "OLD-TUBE", "PRIVATE-"):
            self.assertNotContains(selected, text)
        self.assertIn("no-store", selected["Cache-Control"])
        self.assertEqual(selected.context["product_list_url"], detail.context["product_list_url"])
        self.assertNotIn("sku_order", selected.context["product_list_url"])
        self.assertEqual(parse_qs(urlsplit(link).query),
                         parse_qs(urlsplit(selected.context["product_list_url"]).query))
        markup = unescape(selected.content.decode())
        again = re.search(r'href="([^"]+#sku-orders)">重选订单', markup).group(1)
        reset = self.client.get(urljoin(self.url, again))
        self.assertContains(reset, 'name="sku_order"')
        self.assertNotContains(reset, "Buyer-A")
        self.assertEqual(reset.context["product_list_url"], detail.context["product_list_url"])
        for tab in ("design", "pack", "cost", "ship"):
            href = self.step_url(tab)
            self.assertIn('href="' + href, markup)
            destination = self.client.get(href)
            self.assertEqual(destination.status_code, 200)
            self.assertEqual(destination.context["order"].pk, self.order.pk)
            self.assertEqual(destination.context["tab"], tab)
        self.order.refresh_from_db()
        self.assertEqual((Product.objects.count(), TradeStep.objects.count(), self.order.revision), before)

    def test_no_other_customer_peer_or_substring_and_no_implicit_matching_by_customer_part(self):
        self.design()
        first = self.order
        self.order = self.add_order("Order-B", "Buyer-B")
        self.design("CP-B", paper="OTHER-TUBE")
        second = self.order
        self.order = self.add_order("Suffix-only", "Buyer-A")
        self.design("SKU-82", sku="SKU-820")
        case_only = self.add_order("Case-only", "Buyer-A")
        TradeStep.objects.create(order=case_only, actor=self.owner, kind="design", details={"item": "sku-82"})
        peer = self.add_order("Private-order", "Private-buyer", self.other_owner)
        TradeStep.objects.create(order=peer, actor=self.other_owner, kind="design",
                                 details={"item": "SKU-82", "customer_part": "OTHER-OWNER"})
        detail = self.client.get(self.url)
        for excluded in ("Private-order", "OTHER-OWNER", "Suffix-only", "Case-only", "Buyer-B", str(peer.pk)):
            self.assertNotContains(detail, excluded)
        for order, present, other in ((first, "CP-A", "CP-B"), (second, "CP-B", "CP-A")):
            selected = self.client.get(self.url, {"sku_order": order.pk})
            self.assertContains(selected, present)
            for excluded in (other, "OTHER-OWNER", "Private-buyer", "Buyer-B" if order == first else "Buyer-A"):
                self.assertNotContains(selected, excluded)
        for hidden in (self.order.pk, case_only.pk, peer.pk, uuid4()):
            denied = self.client.get(self.url, {"sku_order": hidden})
            self.assertEqual(denied.status_code, 404)
            self.assertNotContains(denied, "OTHER-OWNER", status_code=404)
        self.product.sku = "SKU-8"
        self.product.save(update_fields=["sku"])
        self.assertEqual(self.client.get(self.url, {"sku_order": first.pk}).status_code, 404)

    def test_nonowner_revocation_unverified_and_foreign_site_keep_trade_data_out(self):
        self.design()
        selected = self.url + "?sku_order=" + str(self.order.pk)
        raw = Client()
        raw.force_login(self.owner)
        self.assertEqual(raw.get(selected).status_code, 302)
        for site in ("cross-site", "same-site"):
            self.assertNotContains(self.client.get(self.url, HTTP_SEC_FETCH_SITE=site), "Order-82")
            self.assertEqual(self.client.get(selected, HTTP_SEC_FETCH_SITE=site).status_code, 403)
        self.assertContains(self.client.get(selected), "CP-A")
        grant = Permission.objects.get(content_type__app_label="enterprise_portal", codename="view_business_data")
        self.owner.user_permissions.add(grant)
        self.owner.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="workbench", codename__in=("view_customer", "view_customerevent")))
        TradeAssignment.objects.create(order=self.order, member=self.owner, duty="design")
        self.owner.groups.clear()
        self.assertNotContains(self.client.get(self.url), "Order-82")
        self.assertEqual(self.client.get(selected).status_code, 403)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get(selected).status_code, 403)

    def test_no_match_blank_sku_bad_input_and_escaping(self):
        self.assertContains(self.client.get(self.url), "暂无同款号订单")
        self.design("<b>CP-A</b>")
        selected = self.client.get(self.url, {"sku_order": self.order.pk})
        self.assertContains(selected, "&lt;b&gt;CP-A&lt;/b&gt;")
        self.assertNotContains(selected, "<b>CP-A</b>")
        for params in ({"sku_order": ["bad", str(self.order.pk)]}, {"sku_order": "bad"},
                       {"sku_order": ""}, {"sku_order": self.order.pk, "owner": self.owner.pk}):
            self.assertEqual(self.client.get(self.url, params).status_code, 400)
        self.assertEqual(self.client.post(self.url, {"csrfmiddlewaretoken": self.csrf}).status_code, 405)
        self.product.sku = ""
        self.product.save(update_fields=["sku"])
        self.assertNotContains(self.client.get(self.url), 'name="sku_order"')
        self.assertEqual(self.client.get(self.url, {"sku_order": self.order.pk}).status_code, 404)

    def test_cleared_identifiers_do_not_fall_back_to_old_or_same_named_customer(self):
        self.design("PART-OLD", paper="TUBE-OLD")
        self.design("", paper="")
        target = self.order
        self.order = self.add_order("Same-name", target.customer)
        self.design("PART-ELSEWHERE", paper="TUBE-ELSEWHERE")
        detail = self.client.get(self.url, {"sku_order": target.pk})
        self.assertContains(detail, "Buyer-A")
        for secret in ("PART-OLD", "TUBE-OLD", "PART-ELSEWHERE", "TUBE-ELSEWHERE", "Same-name"):
            self.assertNotContains(detail, secret)
        self.assertContains(detail, "<div><span>客户货号</span><strong>—</strong></div>", html=True)

    def test_choices_are_bounded_and_each_order_occurs_only_once(self):
        self.design("PART-OLD")
        self.design()
        self.assertContains(self.client.get(self.url), 'value="' + str(self.order.pk) + '"', count=1)
        start = timezone.now()
        for index in range(21):
            order = self.add_order(f"Recent-{index:02}", "HiddenCustomer")
            TradeOrder.objects.filter(pk=order.pk).update(updated=start + timedelta(minutes=index + 1))
            TradeStep.objects.create(order=order, actor=self.owner, kind="design",
                                     details={"item": self.product.sku, "customer_part": "HiddenPart"})
        detail = self.client.get(self.url)
        self.assertEqual(len(detail.context["sku_lookup"]["choices"]), 20)
        self.assertNotContains(detail, "HiddenCustomer")
        self.assertNotContains(detail, "HiddenPart")
        self.assertNotContains(detail, "Order-82")
        self.assertContains(detail, "Recent-20")

    def proof(self, version, decision="确认封样", sku="SKU-82"):
        return self.step("sample", action="proof", item=sku, version=version, decision=decision,
                         evidence="PRIVATE-REPLY", location="PRIVATE-LOCATION", checkpoint="PRIVATE-CHECK")

    def test_selected_design_distinguishes_prior_seal_from_current_sample_after_correction(self):
        first = self.design("PRIOR-PART")
        seal = self.proof("V1")
        current = self.design("CURRENT-PART")
        detail = self.client.get(self.url, {"sku_order": self.order.pk})
        self.assertContains(detail, "CURRENT-PART")
        self.assertNotContains(detail, "PRIOR-PART")
        self.assertContains(detail, f"款式记录 #{current.pk}")
        self.assertContains(detail, f"产前样记录 #{seal.pk}")
        self.assertContains(detail, "与本版款式不匹配")
        self.assertNotContains(detail, "确认封样")
        self.assertIn(f'href="{self.step_url("sample")}#proof"', unescape(detail.content.decode()))
        history = self.client.get(self.step_url("sample"))
        self.assertContains(history, 'id="proof"')
        self.assertContains(history, f"款式记录 #{first.pk}")
        self.assertContains(history, f"产前样记录 #{seal.pk}")
        self.assertEqual(history.context["order"].pk, self.order.pk)
        self.proof("V2")
        pending = self.proof("V3", "待客户确认")
        detail = self.client.get(self.url, {"sku_order": self.order.pk})
        self.assertContains(detail, f"产前样记录 #{pending.pk}")
        self.assertContains(detail, "待客户确认")
        self.assertNotContains(detail, "确认封样")
        self.assertNotContains(detail, "PRIVATE-")
        # A later record referring to an earlier design must not validate the current one.
        late = TradeStep.objects.create(order=self.order, actor=self.owner, kind="proof", details=seal.details)
        detail = self.client.get(self.url, {"sku_order": self.order.pk})
        self.assertContains(detail, f"产前样记录 #{late.pk}")
        self.assertContains(detail, "与本版款式不匹配")
        self.assertNotContains(detail, "确认封样")

    def test_later_customer_binding_or_unlink_does_not_present_pre_binding_facts_as_current(self):
        def bind(key):
            self.step("lead", channel="展会", segment="批发商", source="Local", stage="已联系",
                      next_date=workflow.day(1), action="Review", buyer_record=key)

        first, second = [Customer.objects.create(display_name="PRIVATE-IDENTICAL") for _ in range(2)]
        bind(first.pk)
        old = self.design("ORIGINAL-PART", paper="ORIGINAL-TUBE")
        self.proof("V1")
        bind(second.pk)
        for version in (None, "V2"):
            if version:
                self.proof(version)
            detail = self.client.get(self.url, {"sku_order": self.order.pk})
            for value in ("ORIGINAL-PART", "ORIGINAL-TUBE", "4006381333931", "5901234123457",
                          "确认封样", "PRIVATE-", first.pk, second.pk):
                self.assertNotContains(detail, value)
            self.assertContains(detail, "客户关联")
            self.assertContains(detail, f"款式记录 #{old.pk}")
            self.assertIn(f'href="{self.step_url("design")}"', unescape(detail.content.decode()))
        self.design("NEW-PART")
        bind("")  # A lead update with no selection keeps the prior binding.
        detail = self.client.get(self.url, {"sku_order": self.order.pk})
        self.assertContains(detail, "NEW-PART")
        self.assertNotContains(detail, "确认封样")
        bind("unlink")
        self.assertNotContains(self.client.get(self.url, {"sku_order": self.order.pk}), "NEW-PART")
        self.assertContains(self.client.get(self.step_url("design")), "ORIGINAL-PART")

    def test_sample_reference_is_explicit_exact_order_and_style_read_only_and_revocable(self):
        self.design()
        chosen = self.order
        self.design("SUFFIX", sku="SKU-820")
        self.proof("OTHER-SKU", sku="SKU-820")
        self.order = self.add_order("Other-82", chosen.customer)
        self.design("OTHER-PART")
        self.proof("OTHER-ORDER")
        self.order = chosen
        url = self.url + "?sku_order=" + str(chosen.pk)
        detail = self.client.get(url)
        self.assertContains(detail, "本单此款暂无产前样记录")
        self.assertNotContains(detail, "确认封样")
        current = self.proof("V1")
        before = (chosen.revision, TradeStep.objects.count())
        detail = self.client.get(url)
        self.assertContains(detail, f"产前样记录 #{current.pk}")
        self.assertContains(detail, "确认封样")
        self.assertNotContains(detail, "PRIVATE-")
        self.assertNotContains(self.client.get(self.url), "确认封样")
        self.assertIn("no-store", detail["Cache-Control"])
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(url).status_code, 404)
        self.owner.groups.clear()
        self.assertNotContains(self.client.get(url), "确认封样", status_code=403)
        chosen.refresh_from_db()
        self.assertEqual((chosen.revision, TradeStep.objects.count()), before)
