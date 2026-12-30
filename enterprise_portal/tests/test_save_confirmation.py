"""Only a just-saved redirect may announce a successful report update."""
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.test import RequestFactory, SimpleTestCase
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class SavePageTests(EmailVerifiedTestCase):
    base = flow.TradeHandoffTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step = base.step
    step_url = base.step_url
    prepare_reports = base.prepare_reports
    notices = {"floor": "已登记交接。", "inspection": "巡检记录已更新。", "wages": "工价已登记。"}

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.plan, = self.prepare_reports()
        self.report = self.step("report", plan=self.plan.pk, used=100, good=100, day=flow.day(),
                                operator="甲", hours=3, bad=0, waste=0)
        self.move = dict(action="floor_move", plan=self.plan.pk, units=20, zone="待检区",
                         slot="架一", sender="测试甲", tag="A1")
        self.check = dict(action="floor_check", inspector="测试乙", day=flow.day(), zone="包材区",
                          place="A", rule="模拟标准", findings="缺标识", result="待整改",
                          responsible="测试丙", due=flow.day(1))
        self.wage = dict(action="work_rate", report_id=self.report.pk, payee="测试丁", shift="早班",
                         evidence="模拟工价", confirm="on", method="按人时", wage_rate="2")

    def url(self, page):
        return self.step_url("report") + f"&{page}=1"

    def save(self, page, fields, *, client=None, url=None):
        worker = client is not None
        client = client or self.client
        url = url or self.url(page)
        before = self.order.revision
        data = dict(fields, revision=before)
        if not worker:
            data["csrfmiddlewaretoken"] = self.csrf
        response = client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, before + 1)
        query = parse_qs(urlsplit(response.url).query)
        self.assertEqual(urlsplit(response.url).path, urlsplit(url).path)
        for key, value in dict(order=str(self.order.pk), tab="report", saved="1", **{page: "1"}).items():
            self.assertEqual(query[key], [value])
        return response.url

    def test_plain_query_never_confirms(self):
        for page, notice in self.notices.items():
            for suffix in ("", "&saved=1", "&saved=0", "&saved=1&save_receipt=old"):
                with self.subTest(page=page, suffix=suffix):
                    self.assertNotContains(self.client.get(self.url(page) + suffix), notice)

    def test_success_only_once_and_stale_post_has_no_notice(self):
        for page, fields in (("floor", self.move), ("inspection", self.check), ("wages", self.wage)):
            with self.subTest(page=page):
                notice = self.notices[page]
                target = self.save(page, fields)
                self.assertContains(self.client.get(target), notice, count=1)
                revision = self.order.revision
                error = self.client.post(target, dict(fields, revision=revision - 1, csrfmiddlewaretoken=self.csrf))
                self.assertContains(error, "请刷新")
                self.assertNotContains(error, notice)
                self.order.refresh_from_db()
                self.assertEqual(self.order.revision, revision)
                self.assertNotContains(self.client.get(target), notice)

    def test_new_session_and_changed_target_cannot_claim_success(self):
        second, _ = self.verified_client()
        other, _ = self.verified_client(self.other_owner)
        for page, fields in (("floor", self.move), ("inspection", self.check), ("wages", self.wage)):
            with self.subTest(page=page):
                target = self.save(page, fields)
                notice = self.notices[page]
                self.assertEqual(other.get(target).status_code, 404)
                self.assertNotContains(second.get(target), notice)
                self.assertNotContains(self.client.get(target + "&saved=1"), notice)
                self.assertContains(self.client.get(target), notice, count=1)

    def test_staff_receipt_and_review_and_owner_only_wages(self):
        staff = EmailVerifiedClient()
        member = get_user_model().objects.create_user(username="simulated-receiver")
        self.step("assign", member=member.username, duty="report", method="分配")
        staff.force_login(member)
        base = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        self.save("floor", self.move)
        receipt = dict(action="floor_receipt", movement=self.order.steps.get(kind="floor_move").pk,
                       decision="接收", checked=20, receiver="测试乙", placement="架二")
        self.save("inspection", self.check)
        review = dict(action="floor_review", issue=self.order.steps.get(kind="floor_check").pk,
                      person="测试丙", basis="已补充标识", decision="待复查")
        for page, fields in (("floor", receipt), ("inspection", review)):
            with self.subTest(page=page):
                target = self.save(page, fields, client=staff, url=base + f"&{page}=1")
                self.assertContains(staff.get(target), self.notices[page], count=1)
                self.assertNotContains(staff.get(target), self.notices[page])
        self.assertEqual(staff.get(base + "&wages=1&saved=1").status_code, 403)

    def test_later_change_invalidates_delayed_redirect_and_benchmark_cannot_confirm(self):
        old = self.save("floor", self.move)
        target = self.save("wages", self.wage)
        revision = self.order.revision
        trial = self.client.post(target, dict(action="wage_benchmark", revision=revision, scope=self.report.pk,
                                              target="1", individual="on", csrfmiddlewaretoken=self.csrf))
        self.assertNotContains(trial, self.notices["wages"])
        self.assertIsNotNone(trial.context["comparison"])
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertFalse(self.order.steps.filter(kind="payment").exists())
        self.assertNotContains(self.client.get(old), self.notices["floor"])


class ConfirmationTests(SimpleTestCase):
    def setUp(self):
        from enterprise_portal import save_confirmation
        self.api = save_confirmation
        self.factory = RequestFactory()
        self.session = {}

    def request(self, path="/trade/", method="get", pk=1):
        req = getattr(self.factory, method)(path)
        req.user = SimpleNamespace(pk=pk, is_authenticated=bool(pk))
        req.session = self.session
        return req

    def redirect(self, url="?saved=1#new", key="report"):
        return self.api.confirmed_redirect(self.request(method="post"), url, key=key).url

    def test_exact_url_user_action_and_fragment(self):
        url = self.redirect("/trade/detail/?order=4&box=1&box=2&saved=1#new")
        self.assertTrue(url.startswith("/trade/detail/?order=4&box=1&box=2&saved=1&"))
        self.assertEqual(urlsplit(url).fragment, "new")
        path = url.partition("#")[0]
        consume = self.api.consume_confirmation
        self.assertFalse(consume(self.request(path), key="other"))
        for invalid in (self.request(path, pk=2), self.request(path, pk=None),
                        self.request(path, "post"), self.request(path, "head"),
                        self.request(path.replace("/detail/", "/else/")),
                        self.request(path.replace("order=4", "order=5"))):
            self.assertFalse(consume(invalid, key="report"))
        self.assertTrue(consume(self.request(path), key="report"))
        self.assertFalse(consume(self.request(path), key="report"))

    def test_one_pending_redirect_per_action_and_no_cross_consumption(self):
        older = self.redirect()
        newest = self.redirect()
        other = self.redirect("/other/", key="independent")
        self.assertNotEqual(older, newest)
        self.assertEqual(len(self.session), 2)
        self.assertTrue(newest.startswith("/trade/?saved=1&"))
        self.assertFalse(self.api.consume_confirmation(self.request(older), key="report"))
        self.assertTrue(self.api.consume_confirmation(self.request(other), key="independent"))
        self.assertTrue(self.api.consume_confirmation(self.request(newest), key="report"))
        self.assertFalse(self.session)

    def test_expired_and_future_notices_are_dropped(self):
        for later in (999, 1121):
            with patch.object(self.api, "time", return_value=1000):
                url = self.redirect()
            with patch.object(self.api, "time", return_value=later):
                self.assertFalse(self.api.consume_confirmation(self.request(url), key="report"))
            self.assertFalse(self.session)

    def test_reject_remote_targets_and_never_issue_for_get_or_anonymous(self):
        for target in ("https://example.invalid/", "//example.invalid/", r"/\example.invalid/", "javascript:void(0)"):
            with self.assertRaises(ValueError):
                self.redirect(target)
        for request in (self.request(), self.request(method="post", pk=None)):
            self.api.confirmed_redirect(request, "/trade/?saved=1", key="report")
        self.assertFalse(self.session)
