from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.delivery.service import generate_deliverables, review_delivery_bundle
from workbench.models import ArtifactVersion, EventLog, WorkflowStep
from .test_workflow_delivery_review import prepare_delivery_review


class EditionIdentityTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.enterContext(override_settings(MEDIA_ROOT=self.root / "media",
                                            TRADELOOM_ARTIFACT_ROOT=self.root / "artifacts"))
        owners, _ = Group.objects.get_or_create(name="企业老板")
        owners.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=("view_business_data", "view_all_enterpriseentry")
        ))
        owner = User.objects.create_user(username="edition-test")
        owner.groups.add(owners)
        self.client.force_login(owner)
        self.workflow, self.step = prepare_delivery_review("合成版本")
        self.detail = reverse("enterprise-workflow-detail", args=[self.workflow])
        self.versions = ArtifactVersion.objects.filter(artifact__task_id=self.workflow)
        self.catalog = self.versions.get(artifact__artifact_type="catalog_html")

    def download(self, workflow, row):
        return self.client.get(reverse("enterprise-delivery-download", args=[workflow, row.pk]))

    def test_edition_identity_new_draft_does_not_inherit_older_approval(self):
        review_delivery_bundle(self.workflow, self.step, decision="approve", reviewer="fixture")
        approved = self.client.get(self.detail)
        self.assertTrue(approved.context["can_complete_delivery"])
        before = b"".join(self.download(self.workflow, self.catalog).streaming_content)
        artifact = self.catalog.artifact
        path = Path(self.catalog.file_path)
        new_path = path.parent.parent / "new-draft" / path.name
        target = self.root / "artifacts" / new_path
        target.parent.mkdir(parents=True)
        target.write_bytes(before)
        newer = ArtifactVersion.objects.create(artifact=artifact, version=2, file_path=new_path.as_posix(),
                                               status="draft", sha256=self.catalog.sha256)
        artifact.current_version, artifact.status = newer.version, "draft"
        artifact.save(update_fields=["current_version", "status"])
        page = self.client.get(self.detail)
        self.assertFalse(page.context["can_complete_delivery"])
        self.assertContains(page, "审核记录与当前交付版本不一致")
        self.assertNotContains(page, "批准交付包")
        self.assertEqual(b"".join(self.download(self.workflow, self.catalog).streaming_content), before)
        self.assertEqual(self.versions.filter(status="approved").count(), 5)

    def test_edition_identity_foreign_ids_do_not_prove_approval(self):
        other, _ = prepare_delivery_review("合成版本")
        ids = sorted(ArtifactVersion.objects.filter(artifact__task_id=other).values_list("pk", flat=True))
        EventLog.objects.create(task_id=self.workflow, actor="fixture", event_type="delivery_bundle_reviewed",
                                payload_summary={"refs": {"generation_step_id": self.step, "artifact_version_ids": ids,
                                                           "decision": "approve", "reviewer": "fixture"}})
        page = self.client.get(self.detail)
        self.assertFalse(page.context["delivery_review"]["approved"])
        self.assertContains(page, "审核记录与当前交付版本不一致")
        self.assertEqual(self.download(other, self.catalog).status_code, 404)
        self.assertEqual(self.versions.filter(status="pending_review").count(), 5)

    def test_edition_identity_rejection_regeneration_same_time_and_failed_attempt(self):
        first = b"".join(self.download(self.workflow, self.catalog).streaming_content)
        review_delivery_bundle(self.workflow, self.step, decision="reject", reviewer="fixture")
        self.assertEqual(self.client.get(self.detail).context["delivery_review"]["result"], "已驳回")
        later = generate_deliverables(self.workflow, "edition-regenerate")
        original = WorkflowStep.objects.get(pk=self.step)
        WorkflowStep.objects.filter(pk=later["step_id"]).update(created_at=original.created_at)
        current = self.client.get(self.detail).context["delivery_review"]
        self.assertEqual(current["step_id"], later["step_id"])
        self.assertEqual({v["number"] for v in current["versions"]}, {2})
        self.assertEqual(b"".join(self.download(self.workflow, self.catalog).streaming_content), first)
        self.assertEqual(self.versions.filter(status="rejected").count(), 5)
        WorkflowStep.objects.create(task_id=self.workflow, step_key="generate_deliverables", attempt=3, status="failed")
        self.assertIsNone(self.client.get(self.detail).context["delivery_review"])
