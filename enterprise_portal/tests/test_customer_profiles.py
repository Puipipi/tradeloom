from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import User, Permission
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import (
    OwnerCustomerCommunication, OwnerCustomerProfile, OwnerCustomerFollowupAction, OwnerCustomerFollowupPrediction,
)
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer, CustomerAlias


class CustomerProfileTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("fixture-crm")
        cls.other = User.objects.create_superuser("fixture-other")
        cls.customer = Customer.objects.create(display_name="合成客户甲")
        cls.directory = reverse("enterprise-workbench-customers")
        cls.detail = reverse("enterprise-workbench-customer-detail", args=[cls.customer.pk])

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def test_invalid_followup_returns_an_editable_detail_without_opening_draft_first(self):
        payload = {"operation": "owner_followup_action", "action_id": uuid4().hex,
                   "decision": "accept", "expected_status": "suggested", "request_key": uuid4().hex}
        invalid = self.client.post(self.detail, dict(payload, note="备" * 501))
        self.assertContains(invalid, "处理备注不能超过 500 个字", status_code=400)
        invalid = self.client.post(self.detail, dict(payload, action_id="invalid"))
        self.assertContains(invalid, "请核对后再处理", status_code=400)
        self.assertFalse(OwnerCustomerFollowupAction.objects.exists())

    def test_creation_and_identity_conflict(self):
        self.assertContains(self.client.get(self.directory), "?new=1")
        self.assertContains(self.client.get(self.directory + "?new=1"), "共享身份")
        payload = {"operation": "create_customer", "display_name": "合成乙", "grade": "A", "status": "active"}
        created = self.client.post(self.directory + "?new=1", payload)
        self.assertEqual(created.status_code, 302)
        self.assertContains(self.client.get(created.url), "客户已建档。")
        self.assertNotContains(self.client.get(created.url), "客户已建档。")
        alias = CustomerAlias.objects.get(raw_text="合成乙")
        self.assertEqual(alias.decision, CustomerAlias.Decision.CONFIRMED)
        self.assertTrue(OwnerCustomerProfile.objects.filter(owner=self.owner, customer=alias.customer).exists())
        self.assertContains(self.client.post(self.directory, payload), "不能重复建档")
        self.assertEqual(Customer.objects.filter(display_name="合成乙").count(), 1)

    def test_tabs_private_profile_contacts_revision_and_archive(self):
        for tab in ("overview", "profile", "analysis"):
            response = self.client.get(self.detail, {"tab": tab})
            self.assertContains(response, f'aria-current="page" data-testid="customer-tab-{tab}"')
            self.assertContains(response, 'class="tab-badge"', count=3)
        save = {"operation": "save_profile", "grade": "A", "status": "lead", "revision": 0,
                "name_en": "Fixture", "tags": "标签甲,标签乙", "country": "合成国"}
        self.assertEqual(self.client.post(self.detail, save).status_code, 302)
        self.assertEqual(self.client.post(self.detail, save).status_code, 409)
        contact = {"operation": "save_contact", "revision": 1, "name": "专用联系人", "is_primary": "on"}
        self.assertEqual(self.client.post(self.detail, contact).status_code, 302)
        self.assertEqual(self.client.post(self.detail, dict(contact, revision=2, name="第二联系人")).status_code, 302)
        p = OwnerCustomerProfile.objects.get()
        self.assertEqual([row["is_primary"] for row in p.contacts], [False, True])
        key = p.contacts[0]["id"]
        self.assertEqual(self.client.post(self.detail, {"operation": "primary_contact", "revision": 3, "contact_id": key}).status_code, 302)
        self.assertEqual(self.client.post(self.detail, {"operation": "change_status", "status": "dormant", "revision": 4}).status_code, 302)
        response = self.client.get(self.directory, {"grade": "A", "status": "dormant", "q": "专用联系人"})
        self.assertContains(response, "合成国")
        filtered = self.client.get(self.detail, {"grade": "A", "status": "dormant", "q": "fixture", "sort": "-last_follow"})
        self.assertIn("grade=A&status=dormant&sort=-last_follow", filtered.context["directory_url"])
        self.assertContains(filtered, 'value="dormant" aria-pressed="true"')
        self.assertContains(self.client.get(self.detail, {"tab": "profile"}), "专用联系人")
        self.assertEqual(self.client.post(self.detail, {"operation": "archive_profile", "revision": 5, "confirm": "yes"}).status_code, 302)
        self.assertContains(self.client.get(self.detail), "已暂停新建议")
        self.assertEqual(self.client.post(self.detail, {"operation": "archive_profile", "revision": 6, "confirm": "yes"}).status_code, 302)
        self.assertNotContains(self.client.get(self.detail), "已暂停新建议")
        self.assertContains(self.client.get(self.detail), "专用联系人")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail), "专用联系人")
        self.assertEqual(self.client.get(self.directory, {"q": "专用联系人"}).context["page"].paginator.count, 0)
        self.assertEqual(self.client.post(self.detail, dict(contact, contact_id=key, revision=0)).status_code, 409)

    def test_private_rename_preserves_identity_checks_duplicates_and_search(self):
        Customer.objects.create(display_name="SOFT Box")
        payload = {"operation": "save_profile", "revision": 0, "status": "active", "display_name": "Ｓoft   BOX"}
        conflict = self.client.post(self.detail, payload)
        self.assertContains(conflict, "该名称已用于其他客户", status_code=400)
        self.assertFalse(OwnerCustomerProfile.objects.exists())
        self.assertEqual(self.client.post(self.detail, dict(payload, display_name="Private Fixture")).status_code, 302)
        self.assertContains(self.client.get(self.directory, {"q": "Private Fixture"}), "Private Fixture")
        self.assertContains(self.client.get(self.detail), "<strong>Private Fixture</strong>")
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.display_name, "合成客户甲")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail), "Private Fixture")
        self.assertEqual(self.client.get(self.directory, {"q": "Private Fixture"}).context["page"].paginator.count, 0)

    def test_owner_contact_interval_survives_merge_and_late_entry(self):
        from enterprise_portal.customer_outreach import customer_paused
        from workbench.customers.service import merge_customers
        from workbench.models import OwnerSku

        today = timezone.localdate()
        OwnerSku.objects.create(owner=self.owner, sku="OWN")
        source = Customer.objects.create(display_name="Source Seven")
        previous = reverse("enterprise-workbench-customer-detail", args=[source.pk])
        for detail in (previous, self.detail):
            response = self.client.post(detail, dict(operation="save_profile", status="active",
                                                     revision=0, contact_gap=7))
            self.assertEqual(response.status_code, 302)
        response = self.client.post(previous, dict(operation="log_communication", revision=1,
                                                  happened_on=today, channel="phone", summary="today"))
        self.assertEqual(response.status_code, 302)
        merge_customers(source.pk, self.customer.pk, "same customer")
        self.assertTrue(customer_paused(self.owner, self.customer.pk))
        self.assertFalse(customer_paused(self.other, self.customer.pk))
        preview = self.client.post(self.detail, dict(operation="preview_update", revision=1,
                                                    sku="OWN", product="Ribbon", locale="fr", topic="new"))
        self.assertEqual(preview.status_code, 409)
        late = dict(operation="log_communication", revision=1, happened_on=today-timedelta(days=30),
                    channel="whatsapp", summary="late")
        for days, expected in ((1, 400), (6, 400), (7, 302)):
            response = self.client.post(self.detail, dict(late, next_follow_up_on=today+timedelta(days=days)))
            self.assertEqual(response.status_code, expected)
        logs = OwnerCustomerCommunication.objects.filter(profile__customer=self.customer)
        self.assertEqual(logs.get().next_follow_up_on, today+timedelta(days=7))

    def test_merged_wait_without_a_current_profile_expires_for_this_owner(self):
        from unittest.mock import patch
        from enterprise_portal.customer_outreach import customer_paused, paused_customers

        today = timezone.localdate()
        source = Customer.objects.create(display_name="source", merged_into=self.customer)
        deadline = today+timedelta(days=4)
        OwnerCustomerProfile.objects.create(owner=self.owner, customer=source,
                                            details={"outreach_after": deadline.isoformat()})
        self.assertTrue(self.client.get(self.detail).context["followup_paused"])
        self.assertFalse(customer_paused(self.other, self.customer.pk))
        target = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer)
        for day, blocked in ((today, True), (deadline, False)):
            with patch("django.utils.timezone.localdate", return_value=day):
                self.assertEqual(customer_paused(self.owner, self.customer.pk), blocked)
                profiles = OwnerCustomerProfile.objects.filter(paused_customers(self.owner), pk=target.pk)
                self.assertEqual(profiles.exists(), blocked)

    def test_all_open_actions_survive_recent_history_limit(self):
        for index in range(31):
            prediction = OwnerCustomerFollowupPrediction.objects.create(
                owner=self.owner, customer=self.customer, predicted_on=timezone.localdate(),
                rule_id="test", rule_version="fixture", result="recommended", inputs_hash=uuid4().hex,
            )
            OwnerCustomerFollowupAction.objects.create(
                owner=self.owner, customer=self.customer, prediction=prediction, suggestion=f"合成建议 {index}",
                status="suggested" if index else "accepted", request_key=uuid4().hex, payload_digest=uuid4().hex,
            )
        response = self.client.get(self.detail)
        self.assertEqual(response.context["action_open_count"], 31)
        self.assertContains(response, 'data-owner-action=', count=31)
        self.assertContains(response, "合成建议 0")

    def test_calendar_is_private_validated_and_read_only(self):
        from datetime import datetime, timezone as tz
        profile=OwnerCustomerProfile.objects.create(owner=self.owner,customer=self.customer,
            details={"timezone":"Europe/Berlin","main_email":"private@example.test","notes":"不能进入日历"})
        page=self.client.get(self.detail)
        slot=page.context["contact_windows"]["windows"][1]
        self.assertContains(page,"下载日历提醒",count=3)
        payload=dict(operation="calendar_followup",slot=slot["utc"],revision=profile.revision)
        response=self.client.post(self.detail,payload)
        self.assertEqual(response.status_code,200)
        self.assertIn("text/calendar",response["Content-Type"])
        raw=response.content.decode()
        self.assertTrue(raw.endswith("END:VCALENDAR\r\n"))
        self.assertTrue(all(len(line.encode())<=75 for line in raw.split("\r\n")))
        self.assertIn("DTSTART:"+slot["utc"],raw)
        self.assertIn("ACTION:DISPLAY",raw)
        instant=datetime.strptime(slot["utc"],"%Y%m%dT%H%M%SZ").replace(tzinfo=tz.utc)
        self.assertEqual(timezone.localtime(instant).strftime("%Y-%m-%d %H:%M"),slot["cn"])
        for private in ("合成客户甲","private@example.test","不能进入日历","ATTENDEE","ORGANIZER","MAILTO"):
            self.assertNotIn(private,raw)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(self.client.post(self.detail,dict(payload,slot="other")).status_code,409)
        self.assertEqual(self.client.post(self.detail,dict(payload,revision=0)).status_code,409)
        profile.details["outreach"]="stop"
        profile.save()
        self.assertEqual(self.client.post(self.detail,payload).status_code,409)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.detail,payload).status_code,404)

    def test_recorded_local_break_blocks_both_old_and_manually_resubmitted_calendar_slots(self):
        from datetime import date

        form = dict(operation="save_profile", revision=0, status="active", timezone="Asia/Tokyo",
                    contact_days="1234567", local_time="09:00")
        self.assertEqual(self.client.post(self.detail, form).status_code, 302)
        before = self.client.get(self.detail)
        old = before.context["contact_windows"]["windows"][1]
        slot = dict(operation="calendar_followup", slot=old["utc"], revision=before.context["crm_revision"])
        self.assertEqual(self.client.post(self.detail, slot).status_code, 200)
        start = date.fromisoformat(old["local"][:10])
        end = start + timedelta(days=39)
        form.update(revision=slot["revision"], contact_breaks=f"{start}..{end}")
        self.assertEqual(self.client.post(self.detail, form).status_code, 302)
        changed = self.client.get(self.detail)
        self.assertContains(changed, "已避开档案内登记的休假日期")
        self.assertContains(changed, f"当地 {start} 至 {end}")
        slots = changed.context["contact_windows"]["windows"]
        self.assertEqual(len(slots), 3)
        self.assertTrue(all(not start <= date.fromisoformat(s["local"][:10]) <= end for s in slots))
        self.assertTrue(any(s["local"][:10] == str(end + timedelta(days=1)) for s in slots))
        for revision in (slot["revision"], changed.context["crm_revision"]):
            rejected = self.client.post(self.detail, dict(slot, revision=revision))
            self.assertEqual(rejected.status_code, 409)
            self.assertNotIn(b"BEGIN:VCALENDAR", rejected.content)
        fresh = self.client.post(self.detail, dict(slot, revision=changed.context["crm_revision"],
                                                   slot=slots[-1]["utc"]))
        self.assertEqual(fresh.status_code, 200)
        self.assertIn("text/calendar", fresh["Content-Type"])
        self.assertNotIn(str(start).encode(), fresh.content)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail), f"当地 {start} 至 {end}")

    def test_contact_windows_respect_local_weekdays_and_clock_changes(self):
        from datetime import datetime,timezone as tz
        from enterprise_portal.customer_outreach import contact_windows
        def slots(stamp):
            return contact_windows(profile,None,datetime.fromisoformat(stamp).replace(tzinfo=tz.utc))["windows"]
        data=dict(operation="save_profile",revision=0,status="active",timezone="America/New_York",
                  contact_days="543211",local_time="09:00")
        self.assertEqual(self.client.post(self.detail,dict(data,contact_days="18")).status_code,400)
        self.assertEqual(self.client.post(self.detail,data).status_code,302)
        self.assertContains(self.client.get(self.detail),"客户当地")
        profile=OwnerCustomerProfile.objects.get()
        self.assertEqual(profile.details["contact_days"],"12345")
        start=slots("2025-03-07T12:00")
        self.assertEqual([s["cn"] for s in start[:2]],["2025-03-07 22:00","2025-03-10 21:00"])
        profile.details.update(contact_days="7",local_time="02:30")
        self.assertEqual(slots("2025-03-08T00:00")[0]["local"],"2025-03-16 02:30")
        profile.details.update(local_time="01:30")
        self.assertEqual(slots("2025-11-01T00:00")[0]["local"],"2025-11-09 01:30")
        profile.details.update(timezone="America/Los_Angeles",local_time="16:00",contact_days="1")
        self.assertEqual(slots("2025-01-06T05:00")[0]["cn"],"2025-01-07 08:00")
        profile.details.update(timezone="CST")
        self.assertIn("note",contact_windows(profile,None,timezone.now()))
        profile.details.update(outreach="stop")
        self.assertIsNone(contact_windows(profile,None,timezone.now()))

    def test_contact_interval_uses_latest_day_across_channels(self):
        from unittest.mock import patch
        from enterprise_portal.customer_outreach import paused_profiles
        today=timezone.localdate()
        save=dict(operation="save_profile",revision=0,status="active",contact_gap=7)
        self.assertEqual(self.client.post(self.detail,save).status_code,302)
        entry=dict(operation="log_communication",revision=1,happened_on=today,channel="phone",summary="已沟通")
        early=self.client.post(self.detail,dict(entry,next_follow_up_on=today+timedelta(days=6)))
        self.assertContains(early,"最早可在",status_code=400)
        earliest=today+timedelta(days=7)
        self.assertEqual(self.client.post(self.detail,dict(entry,next_follow_up_on=earliest)).status_code,302)
        self.assertContains(self.client.get(self.detail),f"最早可在 {earliest}")
        self.assertContains(self.client.get(self.detail,{"tab":"profile"}),"7 天")
        self.assertTrue(paused_profiles(self.owner).exists())
        late=dict(entry,revision=2,happened_on=today-timedelta(days=2),channel="whatsapp")
        self.assertEqual(self.client.post(self.detail,dict(late,next_follow_up_on=earliest-timedelta(days=1))).status_code,400)
        self.assertEqual(self.client.post(self.detail,late).status_code,302)
        self.assertEqual(self.client.post(self.detail,dict(save,revision=3,contact_gap="")).status_code,302)
        self.assertEqual(OwnerCustomerProfile.objects.get().details["outreach_after"],str(earliest))
        with patch("django.utils.timezone.localdate",return_value=earliest):
            self.assertFalse(paused_profiles(self.owner).exists())
        self.assertEqual(self.client.post(self.detail,dict(save,revision=4,contact_gap=0)).status_code,302)
        self.assertFalse(paused_profiles(self.owner).exists())
        self.assertEqual(self.client.post(self.detail,dict(save,revision=5,contact_gap=3)).status_code,302)
        self.assertTrue(paused_profiles(self.owner).exists())

    def test_stop_outreach_keeps_history_without_new_followups(self):
        today=timezone.localdate()
        entry=dict(operation="log_communication",revision=0,happened_on=today,channel="email",
                   summary="收到询价",next_follow_up_on=today)
        self.assertEqual(self.client.post(self.detail,entry).status_code,302)
        target=reverse("enterprise-trade-operations")+"?report=risks"
        self.assertContains(self.client.get(target),"客户回访 · 合成客户甲")
        profile=dict(operation="save_profile",revision=1,status="active")
        self.assertEqual(self.client.post(self.detail,dict(profile,outreach="stop")).status_code,302)
        self.assertEqual(self.client.post(self.detail,dict(profile,revision=2)).status_code,302)
        self.assertEqual(OwnerCustomerProfile.objects.get().details["outreach"],"stop")
        self.assertContains(self.client.get(self.detail),"客户已退订")
        self.assertContains(self.client.get(self.detail,{"tab":"profile"}),"已停止主动联系")
        self.assertNotContains(self.client.get(target),"客户回访 · 合成客户甲")
        blocked=self.client.post(self.detail,dict(entry,revision=3,channel="phone"))
        self.assertContains(blocked,"请清空下次跟进日期",status_code=400)
        self.assertEqual(self.client.post(self.detail,dict(entry,revision=3,channel="phone",
                         summary="客户主动来电",next_follow_up_on="")).status_code,302)
        self.assertEqual(OwnerCustomerCommunication.objects.count(),2)
        self.assertEqual(self.client.post(self.detail,dict(profile,revision=4,outreach="resume")).status_code,302)
        self.assertNotContains(self.client.get(self.detail),"已暂停新建议")

    def test_merged_stops_require_review_for_each_new_identity(self):
        from enterprise_portal.customer_outreach import customer_paused
        today = timezone.localdate()
        profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer,
                                                      details={"timezone": "Europe/London"})
        log = dict(operation="log_communication", revision=1, happened_on=today, summary="询价",
                   channel="email", next_follow_up_on=today)
        self.assertEqual(self.client.post(self.detail, log).status_code, 302)
        target = reverse("enterprise-trade-operations")+"?report=risks"
        slot = self.client.get(self.detail).context["contact_windows"]["windows"][1]["utc"]
        middle = Customer.objects.create(display_name="曾用名", merged_into=self.customer)
        old = Customer.objects.create(display_name="最早名称", merged_into=middle)
        old_profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=old,
                                                         details={"outreach": "stop"}, archived=True)
        self.assertTrue(customer_paused(self.owner, self.customer.pk))
        self.assertFalse(customer_paused(self.other, self.customer.pk))
        self.assertNotContains(self.client.get(target), "客户回访 · 合成客户甲")
        self.assertNotContains(self.client.get(self.detail), "下载日历提醒")
        self.assertEqual(self.client.post(self.detail, dict(operation="calendar_followup",
            revision=2, slot=slot)).status_code, 409)
        self.assertContains(self.client.post(self.detail, dict(log, revision=2)), "请清空下次", status_code=400)
        page = self.client.get(self.detail, {"tab":"profile","edit":1})
        self.assertContains(page, "合并前有档案")
        data = dict(operation="save_profile", revision=2, status="active", outreach="resume")
        self.assertEqual(self.client.post(self.detail, data).status_code, 409)
        data["merged_stops"] = page.context["merged_stops"]
        self.assertEqual(self.client.post(self.detail, data).status_code, 302)
        self.assertEqual(self.client.post(self.detail,dict(data,revision=3,outreach="")).status_code,302)
        self.assertFalse(customer_paused(self.owner, self.customer.pk))
        self.assertContains(self.client.get(target), "客户回访 · 合成客户甲")
        old_profile.refresh_from_db()
        self.assertEqual(old_profile.details, {"outreach": "stop"})
        OwnerCustomerProfile.objects.create(owner=self.owner, customer=middle, status="blacklist")
        self.assertTrue(customer_paused(self.owner, self.customer.pk))
        self.assertEqual(self.client.post(self.detail, dict(data, revision=4)).status_code,409)

    def test_update_draft_is_private_and_checks_contact_before_preview(self):
        from workbench.models import OwnerSku
        from django.core import mail
        profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer,
            details={"language":"英语","main_email":"hidden@example.test"})
        OwnerSku.objects.create(owner=self.owner,sku="INTERNAL-35",name="内部成本单")
        OwnerSku.objects.create(owner=self.other,sku="HIDDEN-21")
        OwnerSku.objects.create(owner=self.owner,sku="OLD-11",active=False)
        self.assertEqual(self.client.get(self.detail).context["update_form"]["locale"].value(), "en")
        payload = dict(operation="preview_update",revision=1,sku="INTERNAL-35",
                       product="Satin ribbon",locale="en",topic="new")
        for locale, stop in (("zh","不希望"),("en","further updates"),("es","más novedades"),("fr","plus recevoir")):
            for topic in ("new","update"):
                response=self.client.post(self.detail,dict(payload,locale=locale,topic=topic))
                self.assertEqual(response.status_code,200)
                result=response.context["update_preview"]
                self.assertIn("Satin ribbon",result["subject"])
                self.assertIn(stop,result["body"])
                for private in ("hidden@example.test","内部成本单","INTERNAL-35"):
                    self.assertNotIn(private,str(result))
        for change in (dict(sku="OLD-11"),dict(sku="HIDDEN-21"),dict(product="A\nB"),dict(locale="xx")):
            self.assertEqual(self.client.post(self.detail,dict(payload,**change)).status_code,400)
        self.assertEqual(self.client.post(self.detail,dict(payload,revision=0)).status_code,409)
        for details in ({"outreach":"stop"},{"outreach_after":str(timezone.localdate()+timedelta(days=1))}):
            profile.details=details
            profile.save()
            self.assertNotContains(self.client.get(self.detail),"准备新品或资料更新草稿")
            rejected = self.client.post(self.detail,payload)
            self.assertContains(rejected, "核对当前资料", status_code=409)
            self.assertNotContains(rejected, "Satin ribbon", status_code=409)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertFalse(mail.outbox)

    def test_buyer_evidence_conservative_and_manual_grade(self):
        from enterprise_portal.customer_buyer import BuyerEvidenceForm, recommend
        form = BuyerEvidenceForm(dict(statement="我们是批发商",source="官网",demand="暂无依据",inquiry="N/A"))
        self.assertTrue(form.is_valid())
        self.assertEqual(recommend(form.cleaned_data)["grade"],"C")
        for text,role in (("我们是连锁超市","连锁卖场或超市"),("We are a wholesaler.","批发商"),
                          ("Somos minoristas","品牌或零售商"),("We are a trading company","贸易商或代理"),
                          ("I'm a private customer","个人买家"),("我司是一家制造商","同业生产商")):
            self.assertEqual(recommend(dict(statement=text))["role"], role)
        for ambiguous in ("We supply wholesalers", "We are not a factory", "Retailers buy our products",
                          "We are a manufacturer and a wholesaler", "我们不是批发商", "我是个人买家；我们是品牌商"):
            self.assertEqual(recommend(dict(statement=ambiguous))["role"], "待核实")
        self.assertNotIn("grade", recommend(dict(statement="我们是工厂", inquiry="有意向")))
        self.assertEqual(recommend(dict(statement="我们是工厂", demand="外采"))["grade"], "B")
        self.assertEqual(recommend(dict(statement="我们是零售商", quantity=1))["grade"], "C")
        data = dict(operation="assess_buyer", statement="个人自用", source="12月来信", quantity=2, revision=0)
        posted = self.client.post(self.detail,data)
        self.assertEqual(posted.status_code,302)
        page = self.client.get(posted.url)
        self.assertContains(page,"跳过批发分级")
        accept = dict(operation="apply_buyer_grade", revision=1)
        self.assertEqual(self.client.post(self.detail,accept).status_code,409)
        response=self.client.post(self.detail,dict(data,statement="我们是批发商", demand="核对进货单",
                                                    inquiry="询价面料",revision=1))
        self.assertContains(self.client.get(response.url),"采纳 A 级")
        self.assertEqual(OwnerCustomerProfile.objects.get().grade,"")
        self.assertEqual(self.client.post(self.detail,accept).status_code,409)
        self.assertEqual(self.client.post(self.detail,dict(accept,revision=2)).status_code,302)
        self.assertEqual(OwnerCustomerProfile.objects.get().grade,"A")
        self.assertEqual(self.client.post(self.detail,dict(operation="save_profile",revision=3,
                                                            grade="B",status="active")).status_code,302)
        self.assertContains(self.client.get(self.detail,{"tab":"profile"}),"核对进货单")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail,{"tab":"profile"}),"核对进货单")
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(self.detail,dict(operation="clear_buyer",revision=4)).status_code,302)
        self.assertEqual(OwnerCustomerProfile.objects.get().grade,"B")
        self.assertNotIn("buyer_evidence",OwnerCustomerProfile.objects.get().details)

    def test_buyer_routes_both_ends_identity_changes_and_owner_scope(self):
        from enterprise_portal.models import BuyerRoute
        buyer=Customer.objects.create(display_name="模拟商场乙")
        payload = dict(operation="add_buyer_route",buyer=buyer.display_name,revision=0,
                       evidence="模拟指令单 123", mark="虚构代号-CB01")
        self.assertEqual(self.client.post(self.detail,dict(payload,buyer=self.customer.pk)).status_code,400)
        created=self.client.post(self.detail,payload)
        self.assertEqual(created.status_code,302)
        self.assertContains(self.client.get(created.url),"模拟指令单 123")
        link=BuyerRoute.objects.get()
        self.assertFalse(link.confirmed)
        self.assertEqual(link.purchaser,self.customer)
        self.assertEqual(link.buyer,buyer)
        def page(party):
            return reverse("enterprise-workbench-customer-detail",args=[party.pk])+"?tab=profile"
        self.assertContains(self.client.get(page(buyer)), "虚构代号-CB01")
        retire=dict(operation="retire_buyer_route",route_id=link.pk,revision=0)
        self.assertEqual(self.client.post(page(buyer),retire).status_code,409)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(page(buyer)), "虚构代号-CB01")
        self.assertEqual(self.client.post(self.detail,retire).status_code,409)
        self.client.force_login(self.owner)
        canonical=Customer.objects.create(display_name="商场的新档案")
        buyer.merged_into=canonical
        buyer.save()
        self.assertContains(self.client.get(page(canonical)),"虚构代号-CB01")
        self.assertContains(self.client.get(page(self.customer)),"商场的新档案")
        duplicate=self.client.post(self.detail,dict(payload,revision=1,buyer=canonical.pk))
        self.assertContains(duplicate,"已登记这条关系",status_code=400)
        Customer.objects.create(display_name=canonical.display_name)
        ambiguous=self.client.post(self.detail,dict(payload,revision=1,buyer=canonical.display_name))
        self.assertContains(ambiguous,"重名时",status_code=400)
        canonical.merged_into=self.customer
        canonical.save()
        self.assertContains(self.client.get(page(self.customer)),"双方已合并")
        self.assertEqual(self.client.post(self.detail,dict(retire,revision=1)).status_code,302)
        self.assertNotContains(self.client.get(page(self.customer)),"虚构代号-CB01")
        link.refresh_from_db()
        self.assertFalse(link.active)
        self.assertFalse(CustomerAlias.objects.exists())

    def test_monthly_sample_misses_are_private_and_not_loss_claims(self):
        from datetime import date
        from enterprise_portal.customer_routes import sample_alerts, seasonal_review
        from enterprise_portal.models import BuyerRoute
        history = [{"season":"冬季", "started":"2024-08-17"}, {"season":"冬季","started":"2025-08-28"}]
        self.assertFalse(list(sample_alerts(history,date(2026,7,31))))
        self.assertTrue(list(sample_alerts(history,date(2026,8,1)))[0]["repeated"])
        self.assertFalse(list(sample_alerts(history[1:],date(2026,8,1)))[0]["repeated"])
        self.assertFalse(list(sample_alerts(history+[{"season":"冬季","started":"2026-05-21"}],date(2026,8,1))))
        self.assertFalse(list(sample_alerts(history,date(2027,8,15))))
        target=reverse("enterprise-trade-operations")+"?report=risks"
        buyer=Customer.objects.create(display_name="商场乙")
        link=BuyerRoute.objects.create(purchaser=self.customer,buyer=buyer,owner=self.owner,evidence="确认函")
        today=timezone.localdate()
        data=dict(operation="start_sample",route_id=link.pk,season="春季",proof="模拟打样",
                  started=date(today.year-2,1,2),revision=0)
        self.assertEqual(self.client.post(self.detail,data).status_code,409)
        confirm=dict(operation="confirm_buyer_route",route_id=link.pk,revision=0)
        self.assertEqual(self.client.post(self.detail,confirm).status_code,302)
        self.assertEqual(self.client.post(self.detail,dict(confirm,revision=1)).status_code,409)
        data["revision"]=1
        self.assertEqual(self.client.post(self.detail,dict(data,started=today+timedelta(days=1))).status_code,400)
        self.assertEqual(self.client.post(self.detail,data).status_code,302)
        self.assertContains(self.client.post(self.detail,dict(data,revision=2)),"当年的启动日已经登记",status_code=400)
        self.assertEqual(self.client.post(self.detail,dict(data,revision=2,started=date(today.year-1,1,3))).status_code,302)
        self.assertContains(self.client.get(target),"优先核对 · 连续两年在 1 月启动")
        self.assertFalse(seasonal_review(self.other,today))
        self.assertEqual(self.client.post(self.detail,dict(data,revision=3,season="秋季",started=today)).status_code,302)
        self.assertEqual(len(seasonal_review(self.owner,today)),1)
        self.assertEqual(self.client.post(self.detail,dict(data,revision=4,started=today)).status_code,302)
        self.assertNotContains(self.client.get(target),"季节性打样")
        link.refresh_from_db()
        undo=dict(operation="void_sample",route_id=link.pk,record_id=link.sample_history[-1]["id"],revision=5)
        self.assertEqual(self.client.post(self.detail,undo).status_code,302)
        self.assertContains(self.client.get(target),"今年未登记")
        self.assertEqual(self.client.post(self.detail,dict(undo,revision=6)).status_code,409)
        OwnerCustomerProfile.objects.filter(owner=self.owner).update(archived=True)
        self.assertFalse(seasonal_review(self.owner,today))

    def test_log_validation_draft_and_sort(self):
        other = Customer.objects.create(display_name="A")
        today = timezone.localdate()
        payload = {"operation": "log_communication", "revision": 0, "summary": "保留测试草稿",
                   "channel": "phone", "happened_on": today + timedelta(days=1)}
        invalid = self.client.post(self.detail, payload)
        self.assertContains(invalid, "保留测试草稿", status_code=400)
        self.assertContains(invalid, "沟通日期不能晚于今天", status_code=400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertEqual(self.client.post(self.detail, dict(payload, happened_on=today)).status_code, 302)
        self.assertEqual(OwnerCustomerCommunication.objects.get().profile.owner, self.owner)
        for sort in ("name", "-last_follow", "-last_order", "-created"):
            rows = self.client.get(self.directory, {"sort": sort}).context["customers"]
            self.assertEqual(len(rows), 2)
            if sort == "-last_follow":
                self.assertEqual(rows[0]["id"], self.customer.pk)
            elif sort == "name":
                self.assertEqual(rows[0]["id"], other.pk)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.detail), "保留测试草稿")

    def test_alias_reader_cannot_mutate_or_see_private_fields(self):
        OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer, details={"notes": "私密资料"})
        reader = User.objects.create_user("fixture-alias-reader")
        reader.user_permissions.add(*Permission.objects.filter(content_type__app_label="workbench",
                                                               codename__in=["view_customer", "view_customeralias"]))
        self.client.force_login(reader)
        response = self.client.get(self.detail, {"tab": "profile"})
        self.assertNotContains(response, "私密资料")
        self.assertNotContains(response, "客户档案")
        self.assertEqual(self.client.get(self.directory, {"new": 1}).status_code, 403)
        self.assertEqual(self.client.post(self.detail, {"operation": "save_contact", "revision": 0, "name": "甲"}).status_code, 403)
