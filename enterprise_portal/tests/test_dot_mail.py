"""Local fakes only. Neither a POP server nor a credential store is contacted."""
import poplib
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from enterprise_portal import dot_mail, owner_mailbox_monitor as mailbox
from enterprise_portal.models import DotRule, DotRun, EnterpriseOwnerMailboxMonitor
from enterprise_portal.tests_owner_mailbox_monitor import CONFIG, FakePOP3


SENDER = "factory@example.invalid"
HEADERS = [b"From: Supplier <FACTORY@example.invalid>",
           b"Subject: =?utf-8?b?5oql5Lu3?=", b"  updated", b""]


class HeaderPOP(FakePOP3):
    def __init__(self, uids, headers):
        super().__init__(uids)
        self.headers = headers
        self.calls = []

    def top(self, number, body_lines):
        self.calls.append((number, body_lines))
        rows = self.headers[number]
        if rows is None:
            raise poplib.error_proto("TOP unsupported")
        return b"+OK", rows, sum(map(len, rows))

    def retr(self, *_args):
        self.touched_messages = True
        raise AssertionError("body access")


class IntegratedTriggerTests(TestCase):
    def test_scoped_auto_and_manual_checks_share_one_delta(self):
        from enterprise_portal.dot_views import check_mail
        owner = get_user_model().objects.create_superuser("synthetic-owner")
        other = get_user_model().objects.create_superuser("synthetic-other")
        monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=owner, binding_id="a"*32)
        params = dict(owner=owner, kind="mail", binding_id=monitor.binding_id, sender=SENDER)
        for change in (dict(enabled=False), dict(owner=other), dict(binding_id="b"*32), dict(kind="daily")):
            DotRule.objects.create(**dict(params, **change))
        self.assertEqual(dot_mail.watch(owner, monitor.binding_id), ())
        rule = DotRule.objects.create(**params)
        self.assertEqual(dot_mail.watch(owner, monitor.binding_id), (SENDER,))
        first = HeaderPOP(["uid-a"], {1:HEADERS})
        replay = HeaderPOP(["uid-a"], {})
        second = HeaderPOP(["uid-b", "uid-a"], {1:HEADERS})
        with (patch.object(mailbox.operations, "vault", return_value=object()),
              patch.object(mailbox, "_read_bundle", return_value=CONFIG),
              patch.object(mailbox, "_resolve_public", return_value="93.184.216.34"),
              patch.object(mailbox, "_PinnedPOP3SSL", side_effect=[first, replay, second]) as connect):
            now = timezone.now()
            self.assertIsNone(check_mail(owner, now))
            self.assertIsNone(check_mail(owner, now))
            self.assertEqual(connect.call_count, 1)
            run = DotRun.objects.get()
            self.assertEqual(run.rule_id, rule.pk)
            self.assertIn("报价 updated", run.summary)
            self.assertIn(SENDER, run.summary)
            self.assertNotIn("uid-a", run.summary)
            self.assertEqual(mailbox.check(owner, monitor.pk)["new_message_count"], 0)
            self.assertEqual(replay.calls, [])
            self.assertEqual(mailbox.check(owner, monitor.pk)["new_message_count"], 1)
            self.assertEqual(second.calls, [(1, 0)])
            self.assertEqual(DotRun.objects.count(), 2)
            self.assertEqual(rule.runs.values("event").distinct().count(), 2)
            self.assertTrue(all(p.closed and not p.touched_messages for p in (first, replay, second)))


class HeaderDeliveryTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser("synthetic-header-owner")
        self.monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="a"*32)
        self.rule = DotRule.objects.create(owner=self.owner, kind="mail",
                                          binding_id=self.monitor.binding_id, sender=SENDER)
        self.enterContext(patch.object(mailbox.operations, "vault", return_value=object()))
        self.enterContext(patch.object(mailbox, "_read_bundle", return_value=CONFIG))

    def check(self, pop):
        try:
            return mailbox.check(self.owner, self.monitor.pk, pop3_factory=lambda *args: pop,
                                 resolver=lambda *args: "93.184.216.34")
        finally:
            self.monitor.refresh_from_db()
            self.assertTrue(pop.closed)
            self.assertFalse(pop.touched_messages)
            self.assertTrue(all(lines == 0 for _, lines in pop.calls))

    def test_replacing_watch_does_not_repeat_a_delivered_uid_in_the_same_mailbox(self):
        from types import SimpleNamespace
        from enterprise_portal.dot_views import _change, claim

        self.check(HeaderPOP(["seen"], {1: HEADERS}))
        delivery = claim(self.owner, timezone.now())
        self.assertEqual(delivery["kind"], "mail")
        self.assertEqual(self.rule.runs.filter(pk=delivery["id"], status="sending").update(status="notified"), 1)
        self.check(HeaderPOP([], {}))

        def change(**values):
            self.assertEqual(_change(SimpleNamespace(user=self.owner, POST=values)), "")

        change(action="pause", id=self.rule.pk)
        change(action="mail", sender=SENDER.upper())
        replacement = DotRule.objects.get(owner=self.owner, kind="mail", enabled=True)
        self.assertNotEqual(replacement.pk, self.rule.pk)
        self.check(HeaderPOP(["seen", "fresh"], {1: HEADERS, 2: [HEADERS[0], b"Subject: Fresh"]}))
        self.assertEqual(replacement.runs.count(), 1)
        self.assertIn("Fresh", replacement.runs.get().summary)
        self.assertEqual(self.rule.runs.get().status, "notified")

        # A different binding has an independent UID namespace for the same owner.
        self.monitor.binding_id = "b"*32
        self.monitor.uid_fingerprints = []
        self.monitor.revision += 1
        self.monitor.save(update_fields=["binding_id", "uid_fingerprints", "revision"])
        change(action="mail", sender=SENDER)
        self.check(HeaderPOP(["seen"], {1: HEADERS}))
        self.assertEqual(DotRun.objects.filter(rule__binding_id=self.monitor.binding_id).count(), 1)

    def test_invalid_base64_never_supplies_advice_but_readable_fragments_survive(self):
        # Five Base64 characters cannot encode a word. Python's default parser
        # can return that payload verbatim, which would trigger a false tip.
        pop = HeaderPOP(["bad", "mixed", "good"], {
            1: [HEADERS[0], b"Subject: =?UTF-8?B?quote?=", b""],
            2: [HEADERS[0], b"Subject: =?utf-8?b?price?=",
                b"  =?UTF-8?Q?=E4=BB=98=E6=AC=BE?= update", b""],
            3: HEADERS,
        })
        self.assertEqual(self.check(pop)["new_message_count"], 3)
        self.assertEqual(pop.calls, [(1, 0), (2, 0), (3, 0)])
        self.assertEqual(self.rule.runs.filter(status="pending").count(), 3)
        damaged = self.rule.runs.exclude(summary__contains="update").get().summary
        self.assertIn(SENDER, damaged)
        self.assertNotIn("quote", damaged)
        self.assertNotIn("询价", damaged)
        self.assertIn("无法解码", damaged)
        mixed = self.rule.runs.get(summary__contains="付款").summary
        self.assertNotIn("price", mixed)
        self.assertIn("付款 update", mixed)
        self.assertIn("独立核实", mixed)
        self.assertIn("报价 updated", self.rule.runs.get(summary__contains="报价").summary)
        repeat = HeaderPOP(["good", "mixed", "bad"], {})
        self.assertEqual(self.check(repeat)["new_message_count"], 0)
        self.assertEqual(repeat.calls, [])
        self.assertEqual(self.rule.runs.count(), 3)

    def test_readable_payment_word_with_imperfect_padding_keeps_warning(self):
        pop = HeaderPOP(["recoverable"], {
            1: [HEADERS[0], b"Subject: quote =?UTF-8?B?cGF5bWVudA=!?=", b""],
        })
        self.assertEqual(self.check(pop)["new_message_count"], 1)
        summary = self.rule.runs.get().summary
        self.assertIn("quote payment", summary)
        self.assertIn("独立核实", summary)


    def test_failed_middle_header_retries_whole_delta_and_reappearing_uid_is_not_redelivered(self):
        self.check(HeaderPOP(["old"], {1: HEADERS}))
        previous = self.monitor.uid_fingerprints
        broken = HeaderPOP(["old", "a", "b", "c"], {
            2: HEADERS, 3: [HEADERS[0], b"Subject: first", b"Subject: second", b""],
        })
        with self.assertRaisesMessage(mailbox.CheckFailure, "mailbox_snapshot_unavailable"):
            self.check(broken)
        self.assertEqual(broken.calls, [(2, 0), (3, 0)])
        self.assertEqual(self.monitor.uid_fingerprints, previous)
        self.assertEqual(self.rule.runs.count(), 1)
        retry = HeaderPOP(["b", "old", "c", "a"], {
            1: HEADERS, 3: [b"From: other@example.invalid", b"Subject: private", b""], 4: HEADERS,
        })
        self.assertEqual(self.check(retry)["new_message_count"], 3)
        self.assertEqual(retry.calls, [(1, 0), (3, 0), (4, 0)])
        self.assertEqual(self.rule.runs.count(), 3)
        self.assertFalse(self.rule.runs.filter(summary__contains="private").exists())
        self.assertEqual(self.check(HeaderPOP(["b", "c", "old"], {}))["new_message_count"], 0)
        again = HeaderPOP(["a", "c", "old", "b"], {1: HEADERS})
        self.assertEqual(self.check(again)["new_message_count"], 1)
        self.assertEqual(again.calls, [(1, 0)])
        self.assertEqual(self.rule.runs.count(), 3)


class MailTriggerTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("synthetic-mail")
        self.monitor = EnterpriseOwnerMailboxMonitor.objects.create(owner=self.owner, binding_id="a"*32)
        self.watch = self.enterContext(patch.object(dot_mail, "watch", return_value=(SENDER,)))
        self.publish = self.enterContext(patch.object(dot_mail, "publish"))
        self.enterContext(patch.object(mailbox.operations, "vault", return_value=object()))
        self.enterContext(patch.object(mailbox, "_read_bundle", return_value=CONFIG))

    def check(self, pop):
        try:
            return mailbox.check(self.owner, self.monitor.pk, pop3_factory=lambda *args: pop,
                                 resolver=lambda *args: "93.184.216.34")
        finally:
            self.monitor.refresh_from_db()
            self.assertTrue(pop.closed)
            self.assertFalse(pop.touched_messages)

    def test_default_silent_then_only_matching_new_headers_publish_once(self):
        self.watch.return_value = ()
        initial = HeaderPOP(["old"], {})
        self.check(initial)
        self.assertEqual(initial.calls, [])
        self.watch.return_value = (SENDER,)
        pop = HeaderPOP(["old", "new", "unrelated"], {
            2:HEADERS, 3:[b'From: "factory@example.invalid" <other@example.invalid>', b"Subject: Ignore"]})
        result = self.check(pop)
        self.assertEqual(result["new_message_count"], 2)
        self.assertEqual(pop.calls, [(2, 0), (3, 0)])
        self.publish.assert_called_once()
        user, binding, observed = self.publish.call_args.args
        self.assertEqual((user, binding), (self.owner, self.monitor.binding_id))
        self.assertEqual(len(observed), 1)
        sender, subject, fingerprint = observed[0]
        self.assertEqual((sender, subject), (SENDER, "报价 updated"))
        self.assertIn(fingerprint, self.monitor.uid_fingerprints)
        self.assertRegex(fingerprint, r"^[0-9a-f]{64}$")
        self.assertNotIn(subject, str(result))
        repeat = HeaderPOP(["new", "old", "unrelated"], {})
        self.assertEqual(self.check(repeat)["new_message_count"], 0)
        self.assertEqual(repeat.calls, [])
        self.publish.assert_called_once()

    def test_joint_authors_never_select_a_watch_or_block_the_next_message(self):
        # RFC 5322 section 3.6.2 allows several authors with one Sender.
        # Neither an author, a Sender, nor a Reply-To can pick the watched person here.
        jointly = [b"From: factory@example.invalid, second@example.invalid",
                   b"Sender: factory@example.invalid", b"Subject: joint", b""]
        proxy = [b"From: first@example.invalid, second@example.invalid",
                 b"Sender: factory@example.invalid", b"Reply-To: factory@example.invalid", b""]
        pop = HeaderPOP(["joint", "proxy", "direct"], {1: jointly, 2: proxy, 3: HEADERS})
        self.assertEqual(self.check(pop)["new_message_count"], 3)
        self.assertEqual(pop.calls, [(1, 0), (2, 0), (3, 0)])
        self.publish.assert_called_once()
        rows = self.publish.call_args.args[2]
        self.assertEqual([(address, subject) for address, subject, _ in rows], [(SENDER, "报价 updated")])
        self.assertEqual(self.check(HeaderPOP(["direct", "joint", "proxy"], {}))["new_message_count"], 0)
        self.publish.assert_called_once()

    def test_multiple_authors_need_one_valid_sender_before_advancing(self):
        for extra in ([], [b"Sender: invalid"], [b"Sender: one@example.invalid, two@example.invalid"],
                      [b"Sender: one@example.invalid", b"Sender: two@example.invalid"]):
            with self.subTest(extra=extra):
                invalid = [b"From: factory@example.invalid, second@example.invalid", *extra, b""]
                with self.assertRaisesMessage(mailbox.CheckFailure, "mailbox_snapshot_unavailable"):
                    self.check(HeaderPOP(["direct", "bad"], {1: HEADERS, 2: invalid}))
                self.assertEqual(self.monitor.uid_fingerprints, [])
                self.publish.assert_not_called()

    def test_malformed_or_failed_top_never_advances_batch(self):
        for malformed in (None, [b"From: a@example.invalid", b"From: b@example.invalid"],
                          [HEADERS[0], b"", b"body"], [HEADERS[0], b"Subject: " + b"x"*2048]):
            pop = HeaderPOP(["a", "b"], {1:HEADERS, 2:malformed})
            with self.assertRaises(mailbox.CheckFailure):
                self.check(pop)
            self.assertEqual(self.monitor.uid_fingerprints, [])
            self.publish.assert_not_called()
        self.assertEqual(self.check(HeaderPOP(["a", "b"], {1:HEADERS, 2:HEADERS}))["new_message_count"], 2)

    def test_stale_rules_and_failed_publication_leave_uid_available(self):
        self.watch.side_effect = [(SENDER,), ()]
        with self.assertRaisesMessage(mailbox.CheckFailure, "stale_observation"):
            self.check(HeaderPOP(["new"], {1:HEADERS}))
        self.publish.assert_not_called()
        self.assertEqual(self.monitor.uid_fingerprints, [])
        self.watch.side_effect = None
        self.publish.side_effect = ValueError
        with self.assertRaisesMessage(mailbox.CheckFailure, "mailbox_snapshot_unavailable"):
            self.check(HeaderPOP(["new"], {1:HEADERS}))
        self.assertEqual(self.monitor.uid_fingerprints, [])

    def test_cap_defers_unseen_messages_and_sanitizes_subject(self):
        n = dot_mail.MAX_HEADERS + 1
        uids = [str(i) for i in range(n)]
        rows = [HEADERS[0], b"Subject: test\x00" + b"x"*160]
        first = HeaderPOP(uids, {i:rows for i in range(1, n)})
        self.assertEqual(self.check(first)["new_message_count"], n-1)
        self.assertEqual(len(first.calls), n-1)
        subject = self.publish.call_args.args[2][0][1]
        self.assertNotIn("\x00", subject)
        self.assertEqual(len(subject), 120)
        second = HeaderPOP(uids, {n:rows})
        self.assertEqual(self.check(second)["new_message_count"], 1)
        self.assertEqual(second.calls, [(n, 0)])
