"""Owner-only local inquiry review. No mailbox, URL, order or workbook actions."""
from email import policy
from email.errors import MessageError
from email.parser import BytesParser
import hashlib
import json
import re
from unicodedata import normalize

from django import forms
from django.core import signing
from django.utils import timezone

from workbench.customers.service import CustomerError
from workbench.models import OwnerSku
from . import owner_inquiry_analysis as rules
from .models import OwnerCustomerProfile


CHANNELS = {"web": "官网表单", "alibaba": "阿里巴巴", "mail": "企业邮件", "phone": "电话校正稿"}
SALT = "owner-inquiry-review.v1"
MAX_RECORDS = 50
MAX_MAIL = 65536
BUYER = re.compile(r"^(?:买方|买家|客户|采购方|buyer|customer)\s*[:：]\s*(.+)$", re.I)
OTHER = re.compile(
    r"卖方|卖家|销售|供应商|我方|我司报价|我们可以|建议|报价单|起订量|"
    r"\b(?:seller|supplier|agent|sales|offers?|offered|propose[ds]?|suggest(?:ed|s)?|MOQ|quoted|we can|our quote)\b", re.I)
QUOTED = re.compile(r"^(?:[>＞]|--|from:|发件人[:：]|原始邮件|on .+wrote:|在.+写道[:：])", re.I)
FOREIGN = re.compile(
    r"(?<![A-Za-z0-9_-])(?:[a-z][a-z0-9]*[-_][a-z0-9_-]+|[a-z]{1,12}\d+[a-z0-9]*)(?![a-z0-9_-])", re.I)
FIELD = re.compile(
    r"^(?:SKU|货号|款号|规格|材质|颜色|数量|采购数量|目标单?价|交期|交货|交付|"
    r"specs?|material|colour|color|qty|quantity|target (?:unit )?price|delivery)\s*[:：]", re.I)
BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def _key(text):
    return " ".join(normalize("NFKC", text).casefold().split())


def _plain_email(upload):
    if not upload.name.lower().endswith(".eml") or not 0 < upload.size <= MAX_MAIL:
        raise forms.ValidationError("仅允许 64 KiB 以内的 .eml。")
    raw = upload.read(MAX_MAIL + 1)
    try:
        if len(raw) > MAX_MAIL or not re.search(br"\r?\n\r?\n", raw):
            raise ValueError
        # Header-only inspection first. Never descend into MIME parts or embedded mail.
        parser = BytesParser(policy=policy.default.clone(raise_on_defect=True))
        mail = parser.parsebytes(raw, headersonly=True)
        if (mail.get_content_type() != "text/plain" or mail.get_filename() or mail.get_content_disposition()
                not in (None, "inline") or mail.get("Content-Transfer-Encoding", "7bit").lower()
                not in ("7bit", "8bit", "base64", "quoted-printable")
                or any(len(mail.get_all(k, [])) > 1 for k in (
                    "Content-Type", "Content-Disposition", "Content-Transfer-Encoding"))):
            raise ValueError
        charset = mail.get_content_charset("utf-8").lower()
        if charset not in ("utf-8", "utf8", "us-ascii", "gb18030", "gbk", "gb2312"):
            raise ValueError
        return mail.get_payload(decode=True).decode(charset)
    except (ValueError, LookupError, UnicodeError, RecursionError, TypeError, AttributeError, IndexError,
            MessageError):
        raise forms.ValidationError("仅解析单段纯文本邮件。请改为核对后粘贴买方正文。")


def _json_fields(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def _normalize(text, channel, sku):
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if (not text.strip() or len(text) > 12000 or BAD.search(text) or len(text.splitlines()) > 200
            or re.search(r"<(?:html|body|script|iframe)\b", text, re.I)):
        raise forms.ValidationError("限纯文本 12000 字符、200 行，不接受网页源码或控制字符。")
    if channel != "web" or not text.lstrip().startswith(("{", "[")):
        return text, "正文"
    fields = {"sku": "SKU", "spec": "规格", "quantity": "采购数量",
              "target_price": "目标价", "delivery": "交货"}
    try:
        obj = json.loads(text, object_pairs_hook=_json_fields)
        if (not isinstance(obj, dict) or set(obj) - set(fields) or obj.get("sku") != sku
                or any(not isinstance(v, str) or len(v) > 160 or BAD.search(v) or len(v.splitlines()) > 1
                       or "\n" in v or "\r" in v for v in obj.values())):
            raise ValueError
        return "\n".join(f"{label}: {obj[k]}" for k, label in fields.items() if obj.get(k)), "表单字段"
    except (ValueError, RecursionError):
        raise forms.ValidationError("请按示例粘贴单个 JSON 对象。编码必须相符，各字段只能用单行文本。")


def _extract(text, sku, channel):
    """Select an exact code and its contiguous buyer clauses. Stop at ambiguous boundaries."""
    match_sku = re.compile(r"(?<![a-z0-9_-])" + re.escape(sku) + r"(?![a-z0-9_-])", re.I | re.ASCII)
    rows = text.splitlines()
    dialogue = re.compile(r"^(?:卖方|卖家|销售|我方|seller|sales|supplier)\s*[:：]", re.I)
    labelled = channel == "phone" or any(BUYER.match(r.strip()) for r in rows)
    active = False
    selected, quantities, codes = [], [], []
    for n, line in enumerate(rows, 1):
        body = line.strip()
        if QUOTED.match(body):
            break
        buyer = BUYER.match(body)
        if buyer:
            body = buyer[1]
        elif dialogue.match(body):
            labelled = True
            active = False
            continue
        elif labelled:
            active = False
            continue
        found = match_sku.search(body)
        remaining = match_sku.sub(" ", body)
        if (not body or len(body) > 500 or OTHER.search(body) or FOREIGN.search(remaining)
                or (rules._PIVOT.search(body) and not found)
                or (re.match(r"^[^:：]{1,32}[:：]", body) and not FIELD.match(body) and not body.startswith(sku))
                or (not found and re.match(r"^(?:SKU|货号|款号)\b", body, re.I))):
            active = False
            continue
        if found:
            active = True
            codes.append({"line": n, "quote": found[0]})
        if not active:
            continue
        for part, firm in rules._buyer_clauses(remaining):
            if not firm or len(part) > 180 or re.search(r"\b(?:cancelled|ignore|previous|rejected)\b", part, re.I):
                continue
            entry = {"line": n, "body": part}
            selected.append(entry)
            if not rules._TARGET.search(part) and not rules._DELIVERY.search(part):
                for amount, unit in rules._amounts(part):
                    quantities.append((amount, unit, entry))
    if not codes:
        raise forms.ValidationError("没有找到买方明确提及的单一在用编码。请核对说话人和编码。")
    groups = [{"name": "所选编码", "quotes": codes[:1], "extra": 0}] + rules._buyer_brief(selected, quantities)
    for group in groups:
        for quote in group["quotes"]:
            quote["source"] = rows[quote["line"] - 1].strip()
    if not any(g["quotes"] for g in groups[1:]):
        raise forms.ValidationError("未识别到该编码的买方需求，请核对原文、单位、币种和说话人。")
    return groups


class IntakeForm(forms.Form):
    channel = forms.ChoiceField(label="来源渠道", choices=list(CHANNELS.items()))
    reference = forms.CharField(label="来源编号（表单号、邮件号或通话编号）", max_length=100)
    received = forms.DateField(label="收到日期", widget=forms.DateInput(attrs={"type": "date"}))
    company = forms.CharField(label="核对客户共享全名", max_length=200)
    sku = forms.CharField(label="本人的在用 SKU（按原文填写）", max_length=120)
    excerpt = forms.CharField(label="买方正文或标注说话人的摘录", required=False, strip=False,
                              max_length=12000, widget=forms.Textarea(attrs={"rows": 6}))
    email_file = forms.FileField(label="或选择单段纯文本 .eml（仅限企业邮件）", required=False)
    authorized = forms.BooleanField(label="我有权使用该内容，已核实来源和客户身份，未标注说话人的内容仅含买方正文。")

    def __init__(self, profile, *args):
        super().__init__(*args, auto_id="intake_%s")
        self.profile = profile
        self.fields["received"].widget.attrs["max"] = timezone.localdate().isoformat()

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if (self.data.get("authorized") != "on" or data["received"] > timezone.localdate()
                or data["company"] != self.profile.customer.display_name or BAD.search(data["reference"])):
            raise forms.ValidationError("请核实授权、客户共享全名、日期和来源编号。")
        sku = OwnerSku.objects.filter(owner_id=self.profile.owner_id, active=True, sku=data["sku"]).first()
        if not sku or not any(c.isalnum() for c in data["sku"]):
            raise forms.ValidationError("请核对本人在用的 SKU。")
        upload = data["email_file"]
        if bool(upload) == bool(data["excerpt"].strip()) or (upload and data["channel"] != "mail"):
            raise forms.ValidationError("请选择一种来源。仅企业邮件可以导入 .eml 文件。")
        raw = _plain_email(upload) if upload else data["excerpt"]
        text, mode = _normalize(raw, data["channel"], data["sku"])
        self.record = {
            "channel": data["channel"], "channel_label": CHANNELS[data["channel"]],
            "reference": data["reference"], "received": data["received"].isoformat(),
            "company": data["company"], "sku": sku.sku, "sku_id": sku.pk,
            "format": "邮件正文" if upload else mode, "groups": _extract(text, sku.sku, data["channel"]),
            "fingerprint": hashlib.sha256(text.strip().encode()).hexdigest(),
        }
        if len(json.dumps(self.record, ensure_ascii=False).encode()) > 12000:
            raise forms.ValidationError("引文过长，请按单款整理摘录后重试。")
        return data


def _identity(profile):
    return [profile.owner_id, str(profile.customer_id), profile.pk, profile.revision, profile.customer.display_name]


def reply_key(profile, record):
    # Identical source text or reference at another customer must have its own draft.
    data = [profile.owner_id, profile.pk, str(profile.customer_id), record]
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def history(owner_id, customer_id, *, reply_profile=None):
    from .customer_insights import _family_ids
    family = OwnerCustomerProfile.objects.filter(
        owner_id=owner_id, customer_id__in=_family_ids(customer_id), details__has_key="inquiries"
    ).values_list("pk", "details__inquiries")
    records = []
    for pk, rows in family:
        for record in rows or []:
            if reply_profile and pk == reply_profile.pk:
                record = {**record, "reply_key": reply_key(reply_profile, record)}
            records.append(record)
    return sorted(records, key=lambda r: r["received"], reverse=True)


def _check(profile, record):
    if len(profile.details.get("inquiries", [])) >= MAX_RECORDS:
        raise CustomerError("inquiry_full", 409)
    for old in history(profile.owner_id, profile.customer_id):
        if _key(old["sku"]) == _key(record["sku"]) and (
                old["fingerprint"] == record["fingerprint"] or
                (old["channel"] == record["channel"] and _key(old["reference"]) == _key(record["reference"]))):
            raise CustomerError("inquiry_duplicate", 409)


def preview(profile, form):
    _check(profile, form.record)
    return {"record": form.record, "token": signing.dumps([_identity(profile), form.record], salt=SALT)}


def confirm(profile, post):
    try:
        if post.get("reviewed") != "yes" or len(post.get("ticket", "")) > 32000:
            raise ValueError
        identity, record = signing.loads(post.get("ticket", ""), salt=SALT, max_age=900)
        if identity != _identity(profile) or not OwnerSku.objects.select_for_update().filter(
                owner_id=profile.owner_id, active=True, pk=record["sku_id"], sku=record["sku"]).exists():
            raise ValueError
    except (ValueError, signing.BadSignature, TypeError, KeyError):
        raise CustomerError("inquiry_stale", 409)
    _check(profile, record)
    profile.details.setdefault("inquiries", []).append(record)
