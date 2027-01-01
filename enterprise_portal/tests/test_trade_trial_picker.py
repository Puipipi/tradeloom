"""The owner can find and keep older orders without loading the whole history."""
from html.parser import HTMLParser
from uuid import uuid4

from django.urls import reverse

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_batch_price_trial as batch
from . import test_trade_handoff as flow


class PickerInputs(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.options, self.checked, self.labels = [], [], []
        self.feed(page.content.decode())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "label":
            self.labels.append(attrs.get("for"))
        if tag == "input" and attrs.get("name") == "trial_orders":
            self.options.append((attrs["value"], attrs["id"]))
            if "checked" in attrs:
                self.checked.append(attrs["value"])


class TrialPickerTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    another = batch.BatchPriceTrialTests.another
    cost = batch.BatchPriceTrialTests.cost
    payload = batch.BatchPriceTrialTests.payload

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.base = flow.TradeHandoffTests.pricing_case(self)
        self.first = self.order
        self.url = self.step_url("cost")
        self.cost(2)
        self.old = self.another("Archive")
        self.cost(3)
        self.other = self.another("Remote")
        self.cost(1)
        self.private = self.another("Hidden-Foreign", owner=self.other_owner)
        self.recent = TradeOrder.objects.bulk_create([
            TradeOrder(owner=self.owner, number=f"Archive-{i:04}", customer="模拟", currency="USD", due=flow.day(7))
            for i in range(100)])

    def picks(self, page):
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, str(self.private.pk))
        self.assertNotContains(page, self.private.number)
        fields = PickerInputs(page)
        ids = [pk for pk, _ in fields.options]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(key in fields.labels for _, key in fields.options))
        self.assertLessEqual(len(ids), 60 + len(fields.checked))
        return ids, fields.checked

    def search(self, text, checked=(), **overrides):
        fields = self.payload(action="price_lookup", trial_search=text, trial_orders=checked)
        page = self.client.post(self.url, {**fields, **overrides})
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context.get("order_trials"))
        self.assertFalse(page.context.get("price_trial"))
        return page

    def test_first_view_has_bounded_labeled_options_and_keeps_old_current_order(self):
        page = self.client.get(self.url)
        ids, checked = self.picks(page)
        self.assertEqual(len(ids), 60)
        self.assertEqual(checked, [])
        self.assertIn(str(self.first.pk), ids)
        self.assertNotIn(str(self.old.pk), ids)
        self.assertContains(page, 'name="trial_search"', count=1)
        self.assertContains(page, 'for="id_trial_search"', count=1)
        self.assertContains(page, 'value="price_lookup"', count=1)
        self.assertContains(page, 'name="material_change"', count=1)

    def test_exact_order_wins_over_partial_matches_and_post_replays_only_selected_orders(self):
        def records():
            return list(TradeOrder.objects.values()), list(TradeStep.objects.values())
        before = records()
        page = self.search("Archive")
        options, checked = self.picks(page)
        self.assertIn(str(self.old.pk), options)
        self.assertEqual(len(options), 60)
        self.assertEqual(checked, [])
        page = self.search("Remote", [str(self.old.pk)], material_change="17.125")
        self.assertFalse(page.context["price_trial_form"].errors)
        self.assertEqual(page.context["price_trial_form"]["material_change"].value(), "17.125")
        options, checked = self.picks(page)
        self.assertEqual(set(options), {str(self.old.pk), str(self.other.pk)})
        self.assertEqual(checked, [str(self.old.pk)])
        page = self.search("absent", checked + [str(self.other.pk)])
        options, checked = self.picks(page)
        self.assertEqual(set(checked), set(options))
        self.assertEqual(len(checked), 2)
        self.assertContains(page, "未找到匹配订单")
        trial = self.client.post(self.url, self.payload(trial_search="absent", trial_orders=checked))
        self.assertEqual({r["number"] for r in trial.context["order_trials"]}, {"Archive", "Remote"})
        self.assertEqual(set(self.picks(trial)[1]), set(checked))
        self.assertEqual(before, records())

    def test_invalid_inputs_retain_every_authorized_check_and_cannot_run_a_partial_trial(self):
        owned = [str(self.old.pk), str(self.other.pk)]
        for invalid in (str(uuid4()), "broken", str(self.private.pk), owned[0]):
            with self.subTest(invalid=invalid):
                data = self.payload(trial_orders=owned + [invalid], trial_search="missing")
                page = self.client.post(self.url, data)
                self.assertIn("trial_orders", page.context["price_trial_form"].errors)
                self.assertFalse(page.context.get("order_trials"))
                self.assertFalse(page.context.get("price_trial"))
                self.assertEqual(set(self.picks(page)[1]), set(owned))
        page = self.client.post(self.url, self.payload(self.old, self.other, material_change="-101"))
        self.assertIn("material_change", page.context["price_trial_form"].errors)
        self.assertEqual(set(self.picks(page)[1]), set(owned))
        self.assertEqual(self.picks(self.search("Hidden"))[0], [])
        self.assertEqual(self.picks(self.search("Remote", []))[1], [])

    def test_one_check_is_only_for_lookup_and_no_checks_keep_the_single_order_default(self):
        page = self.search("absent", [str(self.old.pk)])
        checked = self.picks(page)[1]
        self.assertEqual(checked, [str(self.old.pk)])
        trial = self.client.post(self.url, self.payload(trial_search="absent", trial_orders=checked))
        self.assertIn("trial_orders", trial.context["price_trial_form"].errors)
        self.assertFalse(trial.context.get("price_trial"))
        self.assertEqual(self.picks(trial)[1], checked)
        single = self.client.post(self.url, self.payload(trial_search="Archive"))
        self.assertEqual(single.context["price_trial"]["pending"], 0)
        self.assertEqual(len(single.context["order_trials"]), 1)
        self.assertEqual(self.picks(single)[1], [])

    def test_more_than_a_page_of_explicit_orders_are_never_truncated(self):
        orders = [self.old, self.other] + self.recent
        data = self.payload(*orders, trial_search="absent")
        page = self.client.post(self.url, data)
        expected = {str(item.pk) for item in orders}
        self.assertEqual(set(self.picks(page)[1]), expected)
        self.assertEqual({trial["number"] for trial in page.context["order_trials"]},
                         {item.number for item in orders})

    def test_lookup_requires_owner_cost_route_and_unambiguous_fields(self):
        fields = self.payload(action="price_lookup", trial_search="Archive")
        for url, changes in ((self.ops, {}), (self.step_url("design"), {}), (self.url, {"action": "purchase_tax"}),
                             (self.url, {"action": ["price_lookup", "price_trial"]}),
                             (self.url, {"csrfmiddlewaretoken": ""}), (self.url, {"trial_search": ["A", "B"]})):
            self.assertEqual(self.client.post(url, {**fields, **changes}).status_code, 403)
        peer, csrf = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, dict(fields, csrfmiddlewaretoken=csrf)).status_code, 404)
        invalid = self.search("A"*81, [str(self.old.pk)])
        self.assertIn("trial_search", invalid.context["price_trial_form"].errors)
        self.assertEqual(self.picks(invalid)[1], [str(self.old.pk)])

    def test_bound_applies_only_to_suggestions_not_cost_styles_or_free_text_actions(self):
        self.order = self.first
        seed = self.first.steps.get(kind="design").details
        codes = {f"STYLE-{i:03}" for i in range(85)}
        TradeStep.objects.bulk_create([
            TradeStep(order=self.first, actor=self.owner, kind="design", details=dict(seed, item=code))
            for code in sorted(codes)])
        page = self.client.get(self.url)
        self.assertTrue(codes.issubset(dict(page.context["form"].fields["item"].choices)))
        self.assertEqual(len(self.picks(page)[0]), 60)
        # On the lead form action is a user's text field, even when the text matches a command.
        data = dict(channel="展会", segment="零售商", source="模拟", stage="等回复", next_date=flow.day(1),
                    action="price_lookup", revision=self.first.revision, csrfmiddlewaretoken=self.csrf)
        response = self.client.post(self.step_url("lead"), data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.first.steps.get(kind="lead").details["action"], "price_lookup")

    def test_lookups_preserve_mixed_currencies_without_authorizing_a_shared_rate(self):
        local = self.another("Local", currency="CNY")
        selected = [str(local.pk), str(self.old.pk)]
        page = self.search("Remote", selected)
        self.assertEqual(set(self.picks(page)[1]), set(selected))
        rejected = self.client.post(self.url, self.payload(trial_search="Remote", trial_orders=selected, new_rate=1))
        self.assertIn("new_rate", rejected.context["price_trial_form"].errors)
        self.assertFalse(rejected.context.get("order_trials"))
        self.assertEqual(set(self.picks(rejected)[1]), set(selected))
        valid = self.client.post(self.url, self.payload(trial_search="Remote", trial_orders=selected))
        self.assertEqual({row["currency"] for row in valid.context["order_trials"]}, {"CNY", "USD"})
