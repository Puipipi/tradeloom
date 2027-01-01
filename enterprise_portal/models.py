import uuid
from django.utils import timezone

from django.conf import settings
from django.contrib.auth.models import Group
from django.db import models
from django.core.exceptions import ValidationError

from workbench.models import (
    AppendOnlyModel, IntakeCandidate, IntakeSourceVersion, ProductionRequirementDraft, ProductionRequirementRevision,
    Task, WorkbookSnapshot, WorkflowTask, hex_uuid,
)


class OwnerProspectBudget(models.Model):
    """One private planning worksheet. Never constitutes consent for external calls."""
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE)
    mode = models.CharField(max_length=12)
    estimates = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=1)
    updated = models.DateTimeField(auto_now=True)


class EmailSessionRevocation(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    generation = models.UUIDField(default=uuid.uuid4, editable=False)


class EmailLoginChallenge(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    token = models.CharField(max_length=64, unique=True)
    code_digest = models.CharField(max_length=64, blank=True)
    email = models.EmailField()
    credential_version = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    last_sent_at = models.DateTimeField()
    window_started_at = models.DateTimeField()
    sends_in_window = models.PositiveSmallIntegerField(default=0)
    attempts_left = models.PositiveSmallIntegerField(default=5)



class EmailBindingChallenge(models.Model):
    """A pending address and a purpose-specific ownership verification code."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    verified_email = models.EmailField(blank=True, default="")
    email = models.EmailField(blank=True)
    token = models.CharField(max_length=64, blank=True)
    code_digest = models.CharField(max_length=64, blank=True)
    credential_version = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField(null=True)
    last_sent_at = models.DateTimeField(null=True)
    window_started_at = models.DateTimeField(null=True)
    sends_in_window = models.PositiveSmallIntegerField(default=0)
    attempts_left = models.PositiveSmallIntegerField(default=0)

class FirstAdminChallenge(models.Model):
    """Single installation-wide challenge, independent of any account."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    username = models.CharField(max_length=150)
    email = models.EmailField()
    token = models.CharField(max_length=64)
    code_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    last_sent_at = models.DateTimeField()
    window_started_at = models.DateTimeField()
    sends_in_window = models.PositiveSmallIntegerField()
    attempts_left = models.PositiveSmallIntegerField()


class CompanyIdentity(models.Model):
    """Single durable installation identity carried by the company database."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    company_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    company_name = models.CharField(max_length=80, default="织贸企业工作台")

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="enterprise_company_singleton")]


class WebsiteNotice(models.Model):
    """Singleton notice for the authenticated enterprise home."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    text = models.CharField(max_length=500, blank=True, default="")
    revision = models.PositiveIntegerField(default=0)
    previous_text = models.CharField(max_length=500, blank=True, default="")
    previous_revision = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(null=True, blank=True)


class EnterpriseEntry(models.Model):
    """A staff entry tied to an actual workbench task and optionally shared by factory group."""

    task = models.ForeignKey(Task, null=True, blank=True, on_delete=models.SET_NULL, related_name="enterprise_entries")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="enterprise_entries")
    factory_group = models.ForeignKey(Group, null=True, blank=True, on_delete=models.SET_NULL, related_name="enterprise_entries")
    body = models.CharField(max_length=500)
    submission_id = models.UUIDField(null=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(
            fields=["created_by", "submission_id"], condition=models.Q(submission_id__isnull=False),
            name="entry_writer_submission_uniq",
        )]
        permissions = [
            ("view_all_enterpriseentry", "Can view all enterprise entries"),
            ("view_business_data", "Can view shared business task and product data"),
            ("use_server_operations", "Can use safe server diagnostics and operations assistant"),
            ("confirm_product_batch", "Can confirm enterprise product batches and their revisions"),
            ("edit_batch_product_facts", "Can edit enterprise batch product facts"),
            ("edit_workbook_requirement", "Can edit own workbook production requirements"),
            ("confirm_workbook_requirement", "Can confirm own workbook production requirements"),
            ("edit_workbook_execution_plan", "Can edit own workbook execution plan drafts"),
        ]

    def __str__(self) -> str:
        return f"{self.created_by}: {self.body[:50]}"


class PortableCanvas(models.Model):
    """An editable, inert copy of an imported desktop workflow graph."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    graph = models.JSONField()
    deleted_parts = models.JSONField(null=True, editable=False)
    revision = models.PositiveBigIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["owner", "-updated_at", "id"], name="portable_canvas_owner_idx")]


class WorkflowToolRun(models.Model):
    """An owner's single-use execution receipt, without raw uploads or provider payloads."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    planner = models.CharField(max_length=12)
    tools = models.JSONField()
    results = models.JSONField(default=list)
    status = models.CharField(max_length=12, default="running")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["owner", "-created"], name="workflow_tools_recent")]


class WorkflowHandoff(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    workflow = models.ForeignKey(WorkflowTask, on_delete=models.CASCADE)
    code_digest = models.CharField(max_length=64)
    source_session_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()


class WorkbookImport(models.Model):
    """An account's receipt for bytes it uploaded to the desktop intake store."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    source = models.ForeignKey(IntakeSourceVersion, on_delete=models.PROTECT)
    display_name = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "source"], name="enterprise_workbook_owner_source_uniq")]


class WorkbookFieldMapping(AppendOnlyModel):
    """One account's versioned selection from a private workbook receipt."""

    workbook = models.ForeignKey(WorkbookImport, on_delete=models.CASCADE, related_name="field_mappings")
    snapshot = models.ForeignKey(WorkbookSnapshot, on_delete=models.PROTECT)
    candidate_type = models.CharField(max_length=32, default="production_instruction")
    revision = models.PositiveIntegerField()
    mapping = models.JSONField()
    mapping_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["workbook", "candidate_type", "revision"], name="enterprise_workbook_field_type_revision_uniq"),
        ]


class WorkbookProductionCandidate(AppendOnlyModel):
    """An immutable production instruction proposal for one workbook mapping."""

    mapping = models.OneToOneField(WorkbookFieldMapping, on_delete=models.CASCADE, related_name="candidate")
    typed_payload = models.JSONField()
    provenance = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class WorkbookPlanSourceCandidate(AppendOnlyModel):
    """A private procurement/quote or labor/capacity reference."""

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    mapping = models.OneToOneField(WorkbookFieldMapping, on_delete=models.CASCADE, related_name="plan_source_candidate")
    typed_payload = models.JSONField()
    provenance = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class WorkbookCandidateLink(AppendOnlyModel):
    """A private, append-only judgement between two generated workbook candidates."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    left = models.ForeignKey(WorkbookFieldMapping, on_delete=models.CASCADE, related_name="+")
    right = models.ForeignKey(WorkbookFieldMapping, on_delete=models.CASCADE, related_name="+")
    request_id = models.UUIDField()
    decision = models.CharField(max_length=9, choices=(
        ("suggested", "建议关联"), ("confirmed", "确认关联判断"), ("rejected", "否决此关联"),
    ))
    reason = models.CharField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(left__lt=models.F("right")), name="enterprise_workbook_link_sorted"),
            models.UniqueConstraint(fields=["owner", "request_id"], name="enterprise_workbook_link_request"),
        ]
        indexes = [models.Index(fields=["owner", "-created_at", "-id"], name="ent_workbook_link_history")]


class WorkbookCustomerCandidate(AppendOnlyModel):
    """An explicit handoff from an owner's workbook to the customer review queue."""

    source = models.OneToOneField(WorkbookPlanSourceCandidate, on_delete=models.PROTECT, related_name="customer_handoff")
    candidate = models.OneToOneField(IntakeCandidate, on_delete=models.PROTECT, related_name="workbook_customer_handoff")
    created_at = models.DateTimeField(auto_now_add=True)


class WorkbookRequirementDraft(AppendOnlyModel):
    candidate = models.OneToOneField(
        WorkbookProductionCandidate, on_delete=models.CASCADE, related_name="requirement",
    )
    record_kind = models.CharField(max_length=32, choices=ProductionRequirementDraft.RecordKind.choices)
    created_at = models.DateTimeField(auto_now_add=True)


class WorkbookRequirementRevision(AppendOnlyModel):
    draft = models.ForeignKey(WorkbookRequirementDraft, on_delete=models.CASCADE, related_name="revisions")
    revision = models.PositiveIntegerField()
    fields = models.JSONField()
    unresolved_fields = models.JSONField()
    evidence = models.JSONField()
    confirmed_unit_pair = models.JSONField(null=True, blank=True)
    delegated_fields = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=24, choices=ProductionRequirementRevision.Status.choices)
    material_revision = models.ForeignKey(
        "WorkbookMaterialRevision", on_delete=models.SET_NULL, null=True, blank=True,
    )
    operation_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["draft", "revision"], name="enterprise_workbook_req_revision_uniq"),
        ]


class WorkbookRequirementNote(AppendOnlyModel):
    """A private, immutable source of line-addressable operator statements."""

    draft = models.ForeignKey(WorkbookRequirementDraft, on_delete=models.CASCADE, related_name="notes")
    display_name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    text = models.TextField()
    line_count = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["draft", "sha256"], name="enterprise_workbook_req_note_uniq"),
        ]


class WorkbookMaterialRevision(AppendOnlyModel):
    draft = models.ForeignKey(WorkbookRequirementDraft, on_delete=models.CASCADE, related_name="material_revisions")
    revision = models.PositiveIntegerField()
    lines = models.JSONField()
    operation_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["draft", "revision"], name="enterprise_workbook_material_rev_uniq"),
        ]


class WorkbookExecutionPlanRevision(AppendOnlyModel):
    requirement_revision = models.ForeignKey(
        WorkbookRequirementRevision, on_delete=models.CASCADE, related_name="execution_plans",
    )
    revision = models.PositiveIntegerField()
    requirement_refs = models.JSONField()
    materials = models.JSONField()
    operations = models.JSONField()
    operation_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["requirement_revision", "revision"], name="enterprise_workbook_exec_plan_rev_uniq"),
        ]


class BusinessQuoteDraft(models.Model):
    """Owner-private quote identity and current revision pointer; commercial terms live in immutable revisions."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="business_quote_drafts")
    create_request_key = models.CharField(max_length=64)
    create_payload_digest = models.CharField(max_length=64)
    latest_revision = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "create_request_key"], name="biz_quote_owner_create_key_uniq")]


class QuoteWorkingCopy(models.Model):
    """Incomplete, owner-private form input. Never a quotation or a price basis."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    key = models.CharField(max_length=32)
    draft = models.ForeignKey(BusinessQuoteDraft, null=True, on_delete=models.CASCADE)
    base_revision = models.PositiveBigIntegerField(default=0)
    version = models.PositiveBigIntegerField(default=1)
    fields = models.JSONField()
    touched = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "key"], name="quote_work_owner_key_uniq")]


class BusinessQuoteRevision(AppendOnlyModel):
    """Full owner-private quote snapshot, including entered evidence and deterministic tier calculations."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    draft = models.ForeignKey(BusinessQuoteDraft, on_delete=models.PROTECT, related_name="revisions")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="business_quote_revisions")
    revision = models.PositiveBigIntegerField()
    request_key = models.CharField(max_length=64)
    payload_digest = models.CharField(max_length=64)
    snapshot = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["revision"]
        constraints = [
            models.UniqueConstraint(fields=["draft", "revision"], name="biz_quote_revision_number_uniq"),
            models.UniqueConstraint(fields=["draft", "request_key"], name="biz_quote_revision_request_uniq"),
        ]


class OwnerQuoteSourcing(AppendOnlyModel):
    """Owner-private, immutable request for supplier terms before making a customer quote."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="quote_sourcing_requests")
    request_key = models.CharField(max_length=32)
    payload_digest = models.CharField(max_length=64)
    requirements = models.JSONField()
    origin = models.JSONField(default=dict, blank=True)
    rfq_text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "request_key"],
                                                name="owner_quote_source_request_uniq")]
        indexes = [models.Index(fields=["owner", "-created_at"], name="owner_quote_source_recent")]


class OwnerSupplierReply(AppendOnlyModel):
    """One immutable, owner-reviewed supplier response tied to an exact sourcing request."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="supplier_quote_replies")
    sourcing = models.ForeignKey(OwnerQuoteSourcing, on_delete=models.PROTECT, related_name="replies")
    request_key = models.CharField(max_length=32)
    payload_digest = models.CharField(max_length=64)
    terms = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "request_key"],
                                                name="owner_supplier_reply_request_uniq")]
        indexes = [models.Index(fields=["owner", "sourcing", "created_at"],
                                name="owner_supplier_reply_recent")]


class OwnerSupplierEstimate(AppendOnlyModel):
    """Internal price hypothesis. Never eligible as a supplier reply."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sourcing = models.ForeignKey(OwnerQuoteSourcing, on_delete=models.PROTECT, related_name="estimates")
    request_key = models.CharField(max_length=32)
    terms = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["sourcing", "request_key"],
                                                name="supplier_estimate_request_uniq")]


class OwnerCustomerEvidenceReview(AppendOnlyModel):
    """An owner's immutable review of an inquiry tied to that owner's workbook rows."""

    class Assessment(models.TextChoices):
        UNKNOWN = "unknown", "信息不足"
        NEEDS_INFORMATION = "needs_information", "需要补充信息"
        QUOTE_READY = "quote_ready", "可准备本次报价"
        STOP_QUOTE = "stop_quote", "停止本次报价"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="customer_evidence_reviews")
    customer = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT,
                                 related_name="owner_evidence_reviews")
    event = models.ForeignKey("workbench.CustomerEvent", on_delete=models.PROTECT,
                              related_name="owner_evidence_reviews")
    source_candidate = models.ForeignKey("workbench.IntakeCandidate", on_delete=models.PROTECT,
                                        related_name="owner_evidence_reviews")
    workbook = models.ForeignKey("enterprise_portal.WorkbookImport", on_delete=models.PROTECT,
                                 related_name="customer_evidence_reviews")
    source_mapping = models.ForeignKey("enterprise_portal.WorkbookFieldMapping", on_delete=models.PROTECT,
                                       related_name="customer_evidence_reviews")
    source_snapshot = models.ForeignKey("workbench.WorkbookSnapshot", on_delete=models.PROTECT,
                                        related_name="owner_evidence_reviews")
    source_sha256 = models.CharField(max_length=64)
    source_row_refs = models.JSONField()
    reviewed_fields = models.JSONField(default=list)
    unsupported_fields = models.JSONField(default=list)
    assessment = models.CharField(max_length=24, choices=Assessment.choices)
    note = models.TextField(blank=True, default="")
    revision = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "event", "revision"],
                                    name="owner_customer_evidence_revision_uniq"),
        ]
        indexes = [models.Index(fields=["owner", "customer", "-created_at"],
                                name="owner_cust_evidence_recent")]


class OwnerInquiryAssessment(AppendOnlyModel):
    """An owner-saved assessment and the cited lines of one private inquiry."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="saved_inquiry_assessments")
    event = models.ForeignKey("workbench.CustomerEvent", on_delete=models.PROTECT,
                              related_name="saved_inquiry_assessments")
    request_key = models.UUIDField()
    source_binding = models.JSONField()
    result = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "request_key"], name="owner_inquiry_assessment_key"),
        ]
        indexes = [models.Index(fields=["owner", "event", "-created_at"], name="owner_inquiry_assess_recent")]


class OwnerCustomerProfileEvidence(AppendOnlyModel):
    """Owner-private, versioned buyer-profile signal tied to an exact workbook event."""

    class Basis(models.TextChoices):
        CUSTOMER_STATED = "customer_stated", "客户明确表达"
        OBSERVED_CHOICE = "observed_choice", "实际选择"
        OWNER_CONFIRMED = "owner_confirmed", "负责人确认"
        ASSISTANT_INFERRED = "assistant_inferred", "助手推断"

    class Status(models.TextChoices):
        PENDING = "pending", "待复核"
        CONFIRMED = "confirmed", "已确认"
        REJECTED = "rejected", "已否决"
        WITHDRAWN = "withdrawn", "已撤回"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_profile_evidence")
    customer = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT, related_name="owner_profile_evidence")
    event = models.ForeignKey("workbench.CustomerEvent", on_delete=models.PROTECT, related_name="owner_profile_evidence")
    source_candidate = models.ForeignKey(IntakeCandidate, on_delete=models.PROTECT, related_name="owner_profile_evidence")
    workbook = models.ForeignKey("WorkbookImport", on_delete=models.PROTECT, related_name="customer_profile_evidence")
    source_mapping = models.ForeignKey("WorkbookFieldMapping", on_delete=models.PROTECT, related_name="customer_profile_evidence")
    source_snapshot = models.ForeignKey(WorkbookSnapshot, on_delete=models.PROTECT, related_name="owner_profile_evidence")
    source_sha256 = models.CharField(max_length=64)
    source_row_refs = models.JSONField()
    selected_fields = models.JSONField(default=list)
    occurred_on = models.DateField()
    order_reference = models.CharField(max_length=160, blank=True, default="")
    stance = models.CharField(max_length=12, choices=(("supports", "支持"), ("contradicts", "相反"), ("unclear", "不确定")))
    dimension = models.CharField(max_length=32, choices=(("price", "价格与议价"), ("information", "资料与决策分工"),
                                                        ("tradeoff", "条件与选择"), ("decision_evidence", "决策依据与归属"),
                                                        ("experience", "订单体验")))
    signal = models.CharField(max_length=48)
    basis = models.CharField(max_length=24, choices=Basis.choices)
    note = models.CharField(max_length=500, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices)
    request_key = models.CharField(max_length=64)
    payload_digest = models.CharField(max_length=64)
    revision = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "request_key"], name="owner_profile_reqkey_uniq"),
            models.UniqueConstraint(fields=["owner", "event", "dimension", "signal", "revision"],
                                    name="owner_profile_revision_uniq"),
        ]
        indexes = [models.Index(fields=["owner", "customer", "event", "dimension"],
                                name="owner_profile_timeline_idx")]


class OwnerCustomerFollowupPrediction(AppendOnlyModel):
    """Immutable owner-private forecast from currently verified order evidence."""

    class Result(models.TextChoices):
        INSUFFICIENT_DATA = "insufficient_data", "数据不足"
        NOT_RECOMMENDED = "not_recommended", "暂不建议"
        RECOMMENDED = "recommended", "建议负责人复核"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_followup_predictions")
    customer = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT, related_name="owner_followup_predictions")
    predicted_on = models.DateField()
    horizon_days = models.PositiveSmallIntegerField(default=30)
    rule_id = models.CharField(max_length=64)
    rule_version = models.CharField(max_length=64)
    result = models.CharField(max_length=24, choices=Result.choices)
    input_snapshot = models.JSONField(default=dict)
    inputs_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-predicted_on", "-created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "customer", "rule_version", "predicted_on", "inputs_hash"],
                                                name="owner_followup_prediction_uniq")]
        indexes = [models.Index(fields=["owner", "customer", "-predicted_on"], name="owner_followup_recent_idx")]


class OwnerCustomerFollowupOutcome(AppendOnlyModel):
    """Immutable resolution based on a matching owner-verified source event."""

    class Outcome(models.TextChoices):
        ORDER_PLACED = "order_placed", "观察窗内有已核实订单记录"
        NO_ORDER = "no_order", "观察窗内未发现已核实订单记录"

    prediction = models.OneToOneField(OwnerCustomerFollowupPrediction, primary_key=True, on_delete=models.PROTECT,
                                      related_name="outcome_record")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_followup_outcomes")
    customer = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT, related_name="owner_followup_outcomes")
    outcome = models.CharField(max_length=16, choices=Outcome.choices)
    resolved_on = models.DateField()
    event = models.ForeignKey("workbench.CustomerEvent", null=True, blank=True, on_delete=models.PROTECT,
                              related_name="owner_followup_outcomes")
    frozen_event_id = models.CharField(max_length=32, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        prediction = self.prediction
        if (self.owner_id != prediction.owner_id or self.customer_id != prediction.customer_id
                or (self.event_id and self.frozen_event_id != self.event_id)
                or (self.outcome == self.Outcome.ORDER_PLACED and not self.event_id)
                or (self.outcome == self.Outcome.NO_ORDER and self.event_id)):
            raise ValidationError("负责人推测结果必须绑定同一负责人和客户的固定来源事件。")
        return super().save(*args, **kwargs)


class OwnerCustomerFollowupAction(AppendOnlyModel):
    """An owner-approved suggested follow-up, independent of legacy global actions."""

    class Status(models.TextChoices):
        SUGGESTED = "suggested", "待负责人确认"
        ACCEPTED = "accepted", "已采纳"
        COMPLETED = "completed", "已完成"
        DISMISSED = "dismissed", "已放弃"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_followup_actions")
    customer = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT, related_name="owner_followup_actions")
    prediction = models.ForeignKey(OwnerCustomerFollowupPrediction, on_delete=models.PROTECT, related_name="actions")
    suggestion = models.CharField(max_length=500)
    due_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SUGGESTED)
    request_key = models.CharField(max_length=64)
    payload_digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "request_key"], name="owner_followup_action_req_uniq"),
                       models.UniqueConstraint(fields=["prediction"], name="owner_followup_action_prediction_uniq")]

    def save(self, *args, **kwargs):
        prediction = self.prediction
        if self.owner_id != prediction.owner_id or self.customer_id != prediction.customer_id:
            raise ValidationError("负责人跟进建议必须绑定同一负责人和客户的推测。")
        return super().save(*args, **kwargs)


class OwnerCustomerFollowupActionDecision(AppendOnlyModel):
    """Append-only status transition for an owner-private suggestion."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="customer_followup_action_decisions")
    action = models.ForeignKey(OwnerCustomerFollowupAction, on_delete=models.PROTECT, related_name="decisions")
    expected_status = models.CharField(max_length=16, choices=OwnerCustomerFollowupAction.Status.choices)
    status = models.CharField(max_length=16, choices=OwnerCustomerFollowupAction.Status.choices)
    request_key = models.CharField(max_length=64)
    note = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["owner", "request_key"], name="owner_followup_decision_req_uniq")]

    def save(self, *args, **kwargs):
        if self.owner_id != self.action.owner_id:
            raise ValidationError("负责人跟进决定必须绑定同一负责人的建议。")
        return super().save(*args, **kwargs)


class OwnerCustomerInquiryFollowup(models.Model):
    """An owner-confirmed internal reminder bound to one immutable inquiry review."""

    class Status(models.TextChoices):
        OPEN = "open", "待跟进"
        COMPLETED = "completed", "已完成"
        DISMISSED = "dismissed", "已放弃"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    review = models.OneToOneField(OwnerCustomerEvidenceReview, on_delete=models.PROTECT,
                                  related_name="internal_followup")
    reminder_text = models.CharField(max_length=500)
    due_on = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_on", "created_at", "id"]


class OwnerMarketTrial(AppendOnlyModel):
    """A private, owner-recorded market trial attached to an owned SKU."""

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="market_trials")
    sku = models.ForeignKey("workbench.OwnerSku", on_delete=models.PROTECT,
                            related_name="market_trials")
    country = models.CharField(max_length=2)
    cohort = models.CharField(max_length=120, blank=True, default="")
    window_start = models.DateField()
    window_end = models.DateField()
    request_key = models.CharField(max_length=64)
    payload_digest = models.CharField(max_length=64)
    # Immutable evidence captured at trial creation; NULL identifies legacy rows
    # whose source basis cannot be reconstructed safely.
    basis = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "request_key"], name="owner_market_trial_request_uniq"),
        ]
        indexes = [models.Index(fields=["owner", "-created_at"], name="owner_market_trial_recent")]


class OwnerMarketTrialOutcome(AppendOnlyModel):
    """An immutable, explicitly owner-entered lifecycle note for a private trial."""

    class Stage(models.TextChoices):
        INQUIRY = "inquiry", "询盘"
        QUOTED = "quoted", "已报价"
        SAMPLED = "sampled", "已寄样"
        ORDERED = "ordered", "已下单"
        ABANDONED = "abandoned", "已放弃"

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name="market_trial_outcomes")
    trial = models.ForeignKey(OwnerMarketTrial, on_delete=models.PROTECT, related_name="outcomes")
    stage = models.CharField(max_length=16, choices=Stage.choices)
    occurred_on = models.DateField()
    source_note = models.CharField(max_length=500)
    request_key = models.CharField(max_length=64)
    payload_digest = models.CharField(max_length=64)
    provenance = models.CharField(max_length=24, default="owner_entered", editable=False)
    customer_event = models.ForeignKey("workbench.CustomerEvent", null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="owner_market_trial_outcomes")
    source_reference = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["occurred_on", "created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "request_key"], name="owner_market_outcome_request_uniq"),
            models.UniqueConstraint(fields=["owner", "trial", "customer_event"],
                                    condition=models.Q(customer_event__isnull=False),
                                    name="owner_market_event_trial_uniq"),
        ]
        indexes = [models.Index(fields=["owner", "trial", "occurred_on"], name="owner_market_outcome_recent")]


class EnterpriseOwnerDnsMonitor(models.Model):
    """An owner-opted-in, manually checked view of the server's fixed Cloudflare Zone."""

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                 related_name="dns_monitor")
    source_handle = models.CharField(max_length=32, default="operations_cloudflare", editable=False)
    zone_fingerprint = models.CharField(max_length=64, blank=True, default="")
    baseline_fingerprint = models.CharField(max_length=64, blank=True, default="")
    current_fingerprint = models.CharField(max_length=64, blank=True, default="")
    record_fingerprints = models.JSONField(default=list, blank=True)
    revision = models.PositiveBigIntegerField(default=0)
    status = models.CharField(max_length=24, default="registered")
    last_checked_at = models.DateTimeField(null=True, blank=True)
    baseline_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["owner", "updated_at"], name="owner_dns_monitor_recent")]


class EnterpriseOwnerDnsChangeEvent(AppendOnlyModel):
    """Owner-private append-only DNS transition with only opaque digests and counts."""

    monitor = models.ForeignKey(EnterpriseOwnerDnsMonitor, on_delete=models.CASCADE, related_name="events")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                              related_name="dns_change_events")
    revision = models.PositiveBigIntegerField()
    previous_fingerprint = models.CharField(max_length=64)
    current_fingerprint = models.CharField(max_length=64)
    summary = models.JSONField()
    observed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-revision", "-id"]
        constraints = [models.UniqueConstraint(fields=["monitor", "revision"], name="owner_dns_event_revision_uniq")]
        indexes = [models.Index(fields=["owner", "monitor", "-observed_at"], name="owner_dns_event_recent")]


class EnterpriseOwnerSitemapMonitor(models.Model):
    """Owner-selected public HTTPS origin with manual checks and explicit hourly opt-in."""

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                 related_name="sitemap_monitor")
    site_origin = models.CharField(max_length=256)
    automatic_checks_enabled = models.BooleanField(default=False)
    baseline_fingerprint = models.CharField(max_length=64, blank=True, default="")
    current_fingerprint = models.CharField(max_length=64, blank=True, default="")
    entry_hashes = models.JSONField(default=list, blank=True)
    sitemap_count = models.PositiveIntegerField(default=0)
    revision = models.PositiveBigIntegerField(default=0)
    status = models.CharField(max_length=24, default="registered")
    last_checked_at = models.DateTimeField(null=True, blank=True)
    baseline_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["owner", "updated_at"], name="owner_sitemap_recent")]


class EnterpriseOwnerSitemapChangeEvent(AppendOnlyModel):
    """Append-only counts and opaque snapshot digests for one owner's sitemap changes."""

    monitor = models.ForeignKey(EnterpriseOwnerSitemapMonitor, on_delete=models.CASCADE,
                                related_name="events")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                              related_name="sitemap_change_events")
    revision = models.PositiveBigIntegerField()
    previous_fingerprint = models.CharField(max_length=64)
    current_fingerprint = models.CharField(max_length=64)
    summary = models.JSONField()
    observed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-revision", "-id"]
        constraints = [models.UniqueConstraint(fields=["monitor", "revision"],
                                                name="owner_sitemap_event_revision_uniq")]
        indexes = [models.Index(fields=["owner", "monitor", "-observed_at"],
                                name="owner_sitemap_event_recent")]


class EnterpriseOwnerSitemapReview(AppendOnlyModel):
    """One immutable owner disposition for an exact sitemap change event."""

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    event = models.OneToOneField(EnterpriseOwnerSitemapChangeEvent, on_delete=models.CASCADE,
                                 related_name="owner_review")
    disposition = models.CharField(max_length=16, choices=[("reviewed", "reviewed"), ("dismissed", "dismissed")])
    recorded_at = models.DateTimeField(auto_now_add=True)


class OwnerSitemapReviewTask(models.Model):
    """Owner-private manual review task created only by accepting one saved change event."""

    class Status(models.TextChoices):
        PENDING = "pending", "待手动复核"
        COMPLETED = "completed", "已完成"

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    event = models.OneToOneField(EnterpriseOwnerSitemapChangeEvent, on_delete=models.CASCADE,
                                 related_name="review_task")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    completion_note = models.CharField(max_length=500, blank=True, default="")
    accepted_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-accepted_at", "id"]
        indexes = [models.Index(fields=["status", "accepted_at"], name="owner_sitemap_task_idx")]
        constraints = [models.CheckConstraint(
            condition=(models.Q(status="pending", completed_at__isnull=True, completion_note="")
                       | models.Q(status="completed", completed_at__isnull=False)),
            name="owner_sitemap_task_completion_consistent",
        )]

    def save(self, *args, **kwargs):
        event = self.event
        if event.owner_id != event.monitor.owner_id:
            raise ValidationError("站点地图复核任务必须绑定负责人拥有的变更事件。")
        if ((self.status == self.Status.PENDING and (self.completed_at is not None or self.completion_note))
                or (self.status == self.Status.COMPLETED and self.completed_at is None)):
            raise ValidationError("站点地图复核任务状态与完成记录不一致。")
        return super().save(*args, **kwargs)


class OwnerSitemapDelivery(models.Model):
    """One owner-session-bound attempt to hand an accepted sitemap task to the local Product assistant."""

    class Status(models.TextChoices):
        READY = "ready", "可发送"
        SENDING = "sending", "等待本地工作台确认"
        QUEUED = "queued", "本地工作台已确认入队"
        UNCONFIRMED = "unconfirmed", "结果未确认"
        NOT_SENT = "not_sent", "本地工作台确认未发送"

    task = models.OneToOneField(OwnerSitemapReviewTask, primary_key=True, on_delete=models.CASCADE,
                                related_name="delivery")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.READY)
    attempt_id = models.CharField(max_length=32, blank=True, default="")
    session_salt = models.CharField(max_length=32, blank=True, default="")
    session_digest = models.CharField(max_length=64, blank=True, default="")
    claimed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(
                models.Q(status__in=["ready", "sending", "queued", "unconfirmed", "not_sent"])
            ), name="owner_sitemap_delivery_status_valid"),
            models.CheckConstraint(condition=(
                models.Q(attempt_id="", session_salt="", session_digest="", claimed_at__isnull=True,
                         status="ready")
                | models.Q(attempt_id__gt="", session_salt__gt="", session_digest__gt="",
                           claimed_at__isnull=False, status__in=["sending", "queued", "unconfirmed", "not_sent"])
            ), name="owner_sitemap_delivery_attempt_consistent"),
        ]


class EnterpriseOwnerMailboxMonitor(models.Model):
    """Manual, owner-private POP3S count checks; UID values are never stored."""

    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                 related_name="mailbox_monitor")
    binding_id = models.CharField(max_length=32, blank=True, default="")
    uid_fingerprints = models.JSONField(default=list, blank=True)
    message_count = models.PositiveIntegerField(default=0)
    new_message_count = models.PositiveIntegerField(default=0)
    revision = models.PositiveBigIntegerField(default=0)
    status = models.CharField(max_length=24, default="unconfigured")
    last_checked_at = models.DateTimeField(null=True, blank=True)
    baseline_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["owner", "updated_at"], name="owner_mail_monitor_recent")]


class WorkshopMachine(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    code = models.CharField(max_length=60)
    name = models.CharField(max_length=100)
    station = models.CharField(max_length=180)
    keeper = models.CharField(max_length=100)
    interval = models.PositiveIntegerField()
    next_service = models.DateField()
    supported_processes = models.TextField(blank=True, default="")
    excluded_processes = models.TextField(blank=True, default="")
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "code"], name="tl_machine_by_owner")]
        indexes = [models.Index(fields=["owner", "next_service"], name="tl_service_due")]


class MachineSpare(models.Model):
    machine = models.ForeignKey(WorkshopMachine, on_delete=models.PROTECT, related_name="spares")
    name = models.CharField(max_length=120)
    unit = models.CharField(max_length=16)
    count = models.PositiveIntegerField()
    minimum = models.PositiveIntegerField()
    location = models.CharField(max_length=160)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["machine", "name"], name="tl_spare_per_machine")]

    @property
    def shortage(self):
        return max(0, self.minimum - self.count)


class MachineOutage(models.Model):
    machine = models.ForeignKey(WorkshopMachine, on_delete=models.PROTECT, related_name="outages")
    station = models.CharField(max_length=180)
    code = models.CharField(max_length=60)
    started = models.DateTimeField()
    reason = models.CharField(max_length=500)
    resumed = models.DateTimeField(null=True)
    resolution = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["machine"], condition=models.Q(resumed=None), name="tl_single_open_outage"),
            models.CheckConstraint(condition=models.Q(resumed=None) | models.Q(resumed__gt=models.F("started")),
                                   name="tl_outage_time_order"),
        ]

    @property
    def minutes(self):
        if self.resumed:
            return int((self.resumed - self.started).total_seconds() // 60)


class MachineService(AppendOnlyModel):
    machine = models.ForeignKey(WorkshopMachine, on_delete=models.PROTECT, related_name="services")
    day = models.DateField()
    operator = models.CharField(max_length=100)
    note = models.CharField(max_length=1200)
    planned = models.DateField()
    next_service = models.DateField()
    created = models.DateTimeField(auto_now_add=True)


class TradeEnablement(models.Model):
    """Absent for existing owners until they explicitly choose a phase."""
    MODES = (("both", "销售与生产"), ("sales", "仅销售"), ("production", "仅生产"))
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True,
                                 related_name="trade_phase", on_delete=models.CASCADE)
    mode = models.CharField(max_length=10, choices=MODES, default="both")
    revision = models.PositiveIntegerField(default=0)

    class Meta:
        default_permissions = ()
        constraints = [models.CheckConstraint(condition=models.Q(mode__in=("both", "sales", "production")),
                                              name="trade_enabled_domain")]


class TradeOrder(models.Model):
    """Internal order file. This is not a posted ERP document."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    number = models.CharField(max_length=80)
    customer = models.CharField(max_length=160)
    market = models.CharField(max_length=80, blank=True)
    due = models.DateField()
    currency = models.CharField(max_length=3)
    carton_limit = models.DecimalField(max_digits=15, decimal_places=6, null=True, blank=True)
    quote_revision = models.ForeignKey(BusinessQuoteRevision, on_delete=models.PROTECT, null=True, blank=True)
    quote_tier = models.PositiveSmallIntegerField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=0)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated", "number"]
        constraints = [models.UniqueConstraint(fields=["owner", "number"], name="trade_number_by_owner")]


class TradeStep(AppendOnlyModel):
    order = models.ForeignKey(TradeOrder, related_name="steps", on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=24)
    details = models.JSONField()
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


from .bridge_models import ErpConnection, ErpOrder, ErpDocument, ErpAudit


class TurnoverBookmark(models.Model):
    """One private comparison per owner. Never cache a balance or a customer name."""
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    currency = models.CharField(max_length=3)
    through = models.DateField()
    month = models.DateField()
    compare = models.DateField()
    version = models.UUIDField(default=uuid.uuid4, editable=False)


class OrderAttachment(AppendOnlyModel):
    """Kept separately so routine order queries never load original files."""
    step = models.OneToOneField(TradeStep, on_delete=models.PROTECT, related_name="original")
    content = models.BinaryField()


class WorkshopSampleImage(models.Model):
    """One revocable preview per order item. Never part of the step history or original archive."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(TradeOrder, on_delete=models.CASCADE, related_name="+")
    item = models.CharField(max_length=120)
    seal = models.ForeignKey(TradeStep, on_delete=models.CASCADE, related_name="+")
    review = models.ForeignKey(TradeStep, on_delete=models.CASCADE, related_name="+")
    preview = models.BinaryField()

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=["order", "item"], name="tl_workshop_sample_item")]


class TradeAssignment(models.Model):
    order = models.ForeignKey(TradeOrder, related_name="assignments", on_delete=models.CASCADE)
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    duty = models.CharField(max_length=20)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["order", "member", "duty"], name="order_scoped_duty")]


class TradeContact(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    kind = models.CharField(max_length=16)
    label = models.CharField(max_length=120)
    area = models.CharField(max_length=80, blank=True)
    specialty = models.CharField(max_length=180)
    source = models.CharField(max_length=240)
    status = models.CharField(max_length=24)
    next_day = models.DateField(null=True, blank=True)
    notes = models.TextField(max_length=1200, blank=True)
    updated = models.DateTimeField(auto_now=True)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner", "kind", "label"], name="trade_contact_per_owner")]


class StaffPeriod(models.Model):
    contact = models.OneToOneField(TradeContact, related_name="period", on_delete=models.CASCADE, primary_key=True)
    employment = models.CharField(max_length=16, blank=True)
    first_day = models.DateField(null=True, blank=True)
    last_day = models.DateField(null=True, blank=True)


class StaffReview(AppendOnlyModel):
    """A human review or unverified status transition at one personnel card version."""
    contact = models.ForeignKey(TradeContact, related_name="staff_reviews", on_delete=models.PROTECT)
    revision = models.PositiveIntegerField()
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-revision"]
        constraints = [models.UniqueConstraint(fields=["contact", "revision"], name="staff_review_revision")]


class SupplierDetails(models.Model):
    channel = models.CharField(max_length=24, blank=True)
    license_until = models.DateField(null=True, blank=True)
    qualification = models.CharField(max_length=180, blank=True)
    qualification_until = models.DateField(null=True, blank=True)
    availability = models.CharField(max_length=240, blank=True)
    contact = models.OneToOneField(TradeContact, related_name="supplier", on_delete=models.CASCADE, primary_key=True)
    person = models.CharField(max_length=80, blank=True)
    reach = models.CharField(max_length=160, blank=True)
    address = models.CharField(max_length=250, blank=True)
    registration = models.CharField(max_length=80, blank=True)
    settlement = models.CharField(max_length=240, blank=True)


class SupplyItem(models.Model):
    contact = models.ForeignKey(TradeContact, related_name="supplies", on_delete=models.CASCADE)
    material = models.CharField(max_length=96, db_index=True)
    primary = models.BooleanField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["contact", "material"], name="trade_supply_per_contact")]


class BuyerRoute(models.Model):
    """A private purchasing relationship. Neither party is an alias of the other."""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    purchaser = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT, related_name="+")
    buyer = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT, related_name="+")
    evidence = models.CharField(max_length=500)
    mark = models.CharField(max_length=100, blank=True)
    confirmed = models.BooleanField(default=False)
    sample_history = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("owner","purchaser","buyer"), condition=models.Q(active=True),
                                    name="tl_active_buyer_route"),
            models.CheckConstraint(condition=~models.Q(purchaser=models.F("buyer")), name="tl_route_distinct"),
        ]


class OwnerCustomerProfile(models.Model):
    """Editable owner-only CRM data kept separate from shared customer identity."""

    class Status(models.TextChoices):
        ACTIVE = "active", "活跃"
        LEAD = "lead", "线索"
        DORMANT = "dormant", "沉默"
        BLACKLIST = "blacklist", "黑名单"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    customer = models.ForeignKey("workbench.Customer", on_delete=models.PROTECT)
    grade = models.CharField(max_length=1, choices=[(x, f"{x} 级") for x in "ABC"], blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    details = models.JSONField(default=dict)
    contacts = models.JSONField(default=list)
    archived = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("owner", "customer"), name="unique_owner_customer_profile")]


class InquiryReply(models.Model):
    """One private, editable reply per confirmed inquiry. Local submission freezes its contents."""

    profile = models.ForeignKey(OwnerCustomerProfile, on_delete=models.PROTECT)
    source_key = models.CharField(max_length=64)
    revision = models.PositiveIntegerField(default=0)
    body = models.TextField(blank=True)
    filename = models.CharField(max_length=160, blank=True)
    content = models.BinaryField(default=bytes, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    size = models.PositiveIntegerField(default=0)
    message_id = models.UUIDField(null=True, unique=True)
    submitted_at = models.DateTimeField(null=True)
    handoff_reference = models.CharField(max_length=180, blank=True)
    handed_off_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("profile", "source_key"), name="unique_profile_inquiry_reply")]


class OwnerCustomerCommunication(AppendOnlyModel):
    profile = models.ForeignKey(OwnerCustomerProfile, on_delete=models.PROTECT, related_name="communications")
    happened_on = models.DateField()
    channel = models.CharField(max_length=16, choices=[
        ("email", "邮件"), ("phone", "电话"), ("whatsapp", "WhatsApp"), ("meeting", "会议 / 展会"), ("other", "其他"),
    ])
    summary = models.TextField()
    next_follow_up_on = models.DateField(null=True, blank=True)
    resolves = models.OneToOneField(OwnerCustomerFollowupAction, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-happened_on", "-pk"]


class DotRule(models.Model):
    """A daily role prompt or an opt-in local mailbox header watch."""
    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    kind = models.CharField(max_length=8)
    role = models.CharField(max_length=32, default="center")
    prompt = models.CharField(max_length=1000, blank=True)
    clock = models.TimeField(null=True, blank=True)
    sender = models.EmailField(blank=True)
    binding_id = models.CharField(max_length=32, blank=True)
    enabled = models.BooleanField(default=True)
    activated = models.DateTimeField(default=timezone.now)
    next_check = models.DateTimeField(null=True, blank=True)


class DotRun(models.Model):
    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    rule = models.ForeignKey(DotRule, related_name="runs", on_delete=models.CASCADE)
    event = models.CharField(max_length=80)
    summary = models.CharField(max_length=512)
    status = models.CharField(max_length=20, default="pending")
    created = models.DateTimeField(auto_now_add=True)
    claimed = models.DateTimeField(null=True)
    # First delivery uses the run id, including runs claimed before upgrade.
    retry_receipt = models.CharField(max_length=32, unique=True, null=True, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["rule", "event"], name="dot_once_per_event")]


class RetailObservation(models.Model):
    """One dated public price for the same market, shop, variant and selling basis."""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    day = models.DateField()
    market = models.CharField(max_length=60)
    store = models.CharField(max_length=100)
    item = models.CharField(max_length=120)
    spec = models.CharField(max_length=160)
    currency = models.CharField(max_length=3)
    unit = models.CharField(max_length=16)
    amount = models.DecimalField(max_digits=15,decimal_places=6)
    price = models.DecimalField(max_digits=15,decimal_places=6)
    source = models.CharField(max_length=500)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["owner","market","store","item","spec","currency","unit","day"],
                                               name="tl_retail_daily_variant")]
        indexes = [models.Index(fields=["owner","-day"],name="tl_retail_by_day")]


class CompanyProfile(models.Model):
    """Per-owner business identity. No bank credentials or full account numbers."""
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.PROTECT)
    revision = models.PositiveIntegerField(default=1)
    updated = models.DateTimeField(auto_now=True)
    name_cn = models.CharField(max_length=160)
    address_cn = models.CharField(max_length=240, blank=True)
    name_en = models.CharField(max_length=160, blank=True)
    address_en = models.CharField(max_length=240, blank=True)
    registration = models.CharField(max_length=64, blank=True)
    representative = models.CharField(max_length=80, blank=True)
    contact = models.CharField(max_length=80, blank=True)
    reach = models.CharField(max_length=160, blank=True)
    customs = models.CharField(max_length=64, blank=True)
    trade_ref = models.CharField(max_length=90, blank=True)
    codes = models.TextField(max_length=600, blank=True)
    capacity = models.TextField(max_length=1000, blank=True)
    client_refs = models.TextField(max_length=800, blank=True)
    cny_tail = models.CharField(max_length=4, blank=True)
    usd_tail = models.CharField(max_length=4, blank=True)


class CurrencyWatch(models.Model):
    """Target in yuan per displayed market unit. Disabled rows retain revision history."""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    market = models.CharField(max_length=2)
    direction = models.CharField(max_length=5)
    target = models.DecimalField(max_digits=18, decimal_places=6, null=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("owner", "market"), name="tl_watch_owner_market")]


class CompanyMilestone(models.Model):
    """Owner's own dates. No legal deadline is inferred from a company type."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    category = models.CharField(max_length=16)
    title = models.CharField(max_length=120)
    contact = models.CharField(max_length=80)
    due = models.DateField()
    lead_days = models.PositiveSmallIntegerField(default=7)
    remind_on = models.DateField()
    details = models.TextField(blank=True, max_length=1000)
    done_on = models.DateField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        indexes = [models.Index(fields=["owner", "done_on", "remind_on"], name="tl_milestone_remind")]


class ComplianceMilestoneEvent(AppendOnlyModel):
    """One saved revision of a private registration or tax reminder."""
    milestone = models.ForeignKey(CompanyMilestone, on_delete=models.PROTECT, related_name="compliance_events")
    revision = models.PositiveIntegerField()
    event = models.CharField(max_length=12)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    recorded_at = models.DateTimeField(auto_now_add=True)
    snapshot = models.JSONField()
    note = models.CharField(max_length=600, blank=True)

    class Meta:
        ordering = ["-revision"]
        constraints = [models.UniqueConstraint(fields=["milestone", "revision"], name="tl_compliance_revision")]


class PurchaseReturn(models.Model):
    """One supplier and purchasing reference may be shared by several materials."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(TradeOrder, on_delete=models.PROTECT)
    vendor = models.CharField(max_length=180)
    purchase = models.CharField(max_length=180)
    contact = models.CharField(max_length=80)
    sent = models.DateField()
    start_basis = models.CharField(max_length=12, default="confirmed")
    confidentiality_scope = models.CharField(max_length=16, blank=True)
    confirmed = models.DateField(null=True, blank=True)
    workdays = models.PositiveSmallIntegerField(default=1)
    days_off = models.TextField(blank=True, max_length=2000)
    days_on = models.TextField(blank=True, max_length=2000)
    override = models.DateField(null=True, blank=True)
    due = models.DateField(null=True, blank=True)
    secret_from = models.DateField(null=True, blank=True)
    terms = models.TextField(max_length=1000, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["order", "vendor", "purchase"], name="tl_return_per_purchase")]
        indexes = [models.Index(fields=["due"], name="tl_return_due")]


class PurchaseAgreementRecord(AppendOnlyModel):
    """Private record of the schedule and disclosure restrictions at one revision."""
    record = models.ForeignKey(PurchaseReturn, on_delete=models.PROTECT, related_name="agreements")
    revision = models.PositiveIntegerField()
    event = models.CharField(max_length=12)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-revision"]
        constraints = [models.UniqueConstraint(fields=["record", "revision"], name="purchase_agreement_revision")]


class PurchaseDraft(models.Model):
    """Frozen copy requested by the owner, independent of later order edits."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(TradeOrder, on_delete=models.PROTECT)
    vendor = models.CharField(max_length=180)
    purchase = models.CharField(max_length=180)
    edition = models.CharField(max_length=48)
    reason = models.CharField(max_length=240)
    revision = models.PositiveIntegerField()
    dated = models.DateField()
    saved = models.DateTimeField(auto_now_add=True)
    content = models.BinaryField()

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["order","vendor","purchase","edition"],name="tl_purchase_draft_version")]


class PurchaseReceipt(models.Model):
    """Original bytes are read only by the scoped attachment endpoint."""
    record = models.OneToOneField(PurchaseReturn, on_delete=models.PROTECT, related_name="receipt")
    draft = models.ForeignKey(PurchaseDraft, on_delete=models.PROTECT, null=True, blank=True)
    received = models.DateTimeField()
    filed_at = models.DateTimeField(auto_now_add=True)
    filename = models.CharField(max_length=150)
    content = models.BinaryField()



class OwnerPostPlan(models.Model):
    """One editable internal posting plan per owner and catalog identity, never a publishing job."""
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    sku_id = models.CharField(max_length=32)
    source_stamp = models.CharField(max_length=64)
    inputs = models.JSONField()
    plan = models.JSONField()
    revision = models.PositiveIntegerField(default=1)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("owner", "sku_id"), name="owner_post_plan_unique"),
        ]
