"""Generated PCM buffers only. Replace only the spawned process, never owner checks."""
import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import wave

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from enterprise_portal import customer_inquiry_speech as speech
from enterprise_portal.models import BusinessQuoteDraft, OwnerCustomerCommunication, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Customer, OwnerSku


def pcm(hz=16000, channels=1, width=2, seconds=1):
    data = io.BytesIO()
    with wave.open(data, "wb") as f:
        f.setparams((channels, width, hz, 0, "NONE", ""))
        f.writeframes(bytes(channels * width * hz * seconds))
    return data.getvalue()


def upload(data=None, name="synthetic.wav"):
    return SimpleUploadedFile(name, pcm() if data is None else data, "audio/wav")


def output(text="Test voice", frames=16000, start=0):
    segments = [] if not text else [dict(start=start, end=frames, text=text)]
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(dict(frames=frames, segments=segments)).encode())


class Fixture:
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("voice-owner")
        self.customer = Customer.objects.create(display_name="Voice synthetic")
        self.profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer)
        self.url = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk])
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.page = self.client.get(self.url)
        self.token = self.client.cookies["csrftoken"].value
        self.run = self.enterContext(patch.object(speech.subprocess, "run", return_value=output()))

    def post(self, status=200, **kwargs):
        fields = dict(operation="transcribe_inquiry", revision=1, voice_company=self.customer.display_name,
                      csrfmiddlewaretoken=self.token, voice_file=upload(), voice_authorized="on")
        page = self.client.post(self.url, dict(fields, **kwargs))
        self.assertEqual(page.status_code, status)
        return page


class SpeechTests(Fixture, EmailVerifiedTestCase):
    def test_edit_correct_and_review_explicitly(self):
        self.assertContains(self.page, "SenseVoiceSmall by FunAudioLLM / FunASR, Alibaba Group")
        self.assertContains(self.page, "sensevoice-license.txt")
        self.assertContains(self.page, "15 分钟")
        self.run.assert_not_called()
        OwnerSku.objects.create(owner=self.owner, sku="SKU-A")
        self.run.return_value = output("SKU-A 规格 12mm")
        page = self.post()
        command, = self.run.call_args.args
        options = self.run.call_args.kwargs
        self.assertEqual(command, [str(Path(sys.executable).resolve()), "-IBS", "-X", "utf8", str(speech.WORKER)])
        self.assertEqual(options["input"], pcm())
        self.assertEqual(options["timeout"], 90)
        self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertLessEqual(set(options["env"]), {"SystemRoot", "WINDIR", "OMP_NUM_THREADS",
                                                   "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"})
        self.assertContains(page, "0.000–1.000")
        form = page.context["inquiry_form"]
        self.assertEqual(form["channel"].value(), "phone")
        self.assertEqual(form["excerpt"].value(), "未标注：SKU-A 规格 12mm")
        self.assertNotContains(page, 'name="ticket"')
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.revision, self.profile.details), (1, {}))
        fields = dict(operation="preview_inquiry", csrfmiddlewaretoken=self.token, revision=1, sku="SKU-A",
                      channel="phone", company=self.customer.display_name, reference="call-1",
                      received=timezone.localdate(), authorized="on", excerpt=form["excerpt"].value())
        self.assertEqual(self.client.post(self.url, fields).status_code, 400)
        corrected = self.client.post(self.url, dict(fields, excerpt="买方：SKU-A 规格 25mm\n卖方：建议 12mm"))
        self.assertContains(corrected, "保存核对过的摘录")
        self.assertNotContains(corrected, "12mm")
        review = corrected.context["inquiry_review"]
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.details, {})
        confirmed = self.client.post(self.url, dict(csrfmiddlewaretoken=self.token, revision=1,
                                     operation="confirm_inquiry", ticket=review["token"], reviewed="yes"))
        self.assertEqual(confirmed.status_code, 302)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.details, {"inquiries": [review["record"]]})
        self.assertNotIn("12mm", str(self.profile.details))
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        self.assertFalse(mail.outbox)

    def test_require_verified_owner_current_profile_and_one_authorized_input(self):
        for data in (dict(voice_authorized=""), dict(voice_authorized=["on", "on"]),
                     dict(voice_file=[upload(), upload()]), dict(path="/tmp/recording"),
                     dict(voice_file="not-file"), dict(excerpt="unreviewed"), dict(audio=upload())):
            self.post(400, **data)
        self.post(403, csrfmiddlewaretoken="")
        self.post(409, voice_company="Another")
        self.post(409, revision=0)
        self.profile.archived = True
        self.profile.save()
        self.post(409)
        for user, status in [(User.objects.create_superuser("other-voice"), 404),
                             (User.objects.create_user("non-owner"), 403)]:
            self.client.force_login(user)
            self.token = self.client.cookies["csrftoken"].value
            self.post(status)
        self.run.assert_not_called()

    def test_wav_format_bounds_and_silence(self):
        for data in (b"not audio", pcm()[:-1], pcm(width=1), pcm(hz=22050), pcm(channels=3),
                     pcm(hz=8000, seconds=901)):
            self.post(400, voice_file=upload(data))
        self.post(400, voice_file=upload(name="sample.ogg"))
        self.run.assert_not_called()
        for hz, channels in ((8000, 1), (44100, 2), (48000, 1)):
            self.assertContains(self.post(voice_file=upload(pcm(hz, channels))), "未标注：Test voice")
        self.run.return_value = output("", frames=900*16000)
        page = self.post(422, voice_file=upload(pcm(hz=8000, seconds=900)))
        self.assertContains(page, "未识别到清晰语音", status_code=422)

    def test_busy_timeout_and_malformed_payload(self):
        with speech._SLOT:
            self.post(429)
        self.run.assert_not_called()
        self.run.side_effect = subprocess.TimeoutExpired("private-failure", 90)
        self.assertNotContains(self.post(503), "private-failure", status_code=503)
        self.run.side_effect = None
        for result in (output(frames=15999), output(start=-1), output("first\n买方：injected"),
                       output("x"*12001), output("x"*50000)):
            self.run.return_value = result
            self.post(503)
        self.run.return_value = output("</textarea><script>unsafe</script>")
        self.assertNotContains(self.post(), "<script>unsafe</script>")
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.details, {})


class SpeechRaceTests(Fixture, TransactionTestCase):
    def race(self, change, status):
        def run(*args, **kwargs):
            self.assertFalse(connection.in_atomic_block)
            change()
            return output("Never disclose")
        self.run.side_effect = run
        self.assertNotContains(self.post(status), "Never disclose", status_code=status)
        self.run.assert_called_once()

    def test_role_lost(self):
        self.race(lambda: User.objects.filter(pk=self.owner.pk).update(is_superuser=False), 403)

    def test_edited(self):
        self.race(lambda: OwnerCustomerProfile.objects.filter(pk=self.profile.pk).update(revision=2), 409)

    def test_archived(self):
        self.race(lambda: OwnerCustomerProfile.objects.filter(pk=self.profile.pk).update(archived=True), 409)

    def test_merged(self):
        target = Customer.objects.create(display_name="Synthetic canonical")
        self.race(lambda: Customer.objects.filter(pk=self.customer.pk).update(merged_into=target), 404)
