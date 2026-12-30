"""Conservative, local triage of the buyer's own description. No outbound requests."""
import re
import unicodedata

from django import forms
from django.utils import timezone


def _unavailable(value):
    text = unicodedata.normalize("NFKC", value or "").strip(" 。.!！？?").casefold()
    return (text in {"", "-", "—", "0", "无", "没有", "未知", "待核实", "暂无", "不确定", "否",
                     "无意向", "未提供", "来源不详", "不详", "none", "unknown", "n/a", "no", "tbd",
                     "not available", "unavailable", "not provided"}
            or text.startswith(("尚未", "暂无", "没有", "无采购", "无询价", "未核实", "no ")))


class BuyerEvidenceForm(forms.Form):
    source = forms.CharField(label="出处（官网页面或来信日期）", max_length=300)
    source_on = forms.DateField(label="依据日期（按原件填写，不详留空）", required=False,
                                input_formats=["%Y-%m-%d"],
                                widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    statement = forms.CharField(label="买方对自己身份的原话", max_length=1800,
                                widget=forms.Textarea(attrs={"rows":3}))
    quantity = forms.IntegerField(label="本次购买件数（样品不填）", min_value=1, max_value=999999999,
                                  required=False)
    demand = forms.CharField(label="已核实采购同类商品的依据（没有就留空）", max_length=350, required=False)
    external_purchase = forms.ChoiceField(
        label="生产商外采复核", required=False,
        choices=[("", "新依据尚未单独确认"), ("confirmed", "已核对上述依据，确认该生产商也向其他厂家采购同类商品")],
    )
    inquiry = forms.CharField(label="最近明确的询价或采购意向（没有就留空）", max_length=350, required=False)

    def clean(self):
        data = super().clean()
        for key in ("demand", "inquiry"):
            if _unavailable(data.get(key)):
                data[key] = ""
        day = data.pop("source_on", None)
        if day and day > timezone.localdate():
            self.add_error("source_on", "依据日期不能晚于今天。")
        elif day:
            data["source_on"] = day.isoformat()
        if not data.get("external_purchase"):
            data.pop("external_purchase", None)
        elif recommend(data)["role"] != MIXED_ROLE:
            self.add_error("external_purchase", "请先核对生产商自述及同类商品的外采依据。")
        return data


MIXED_ROLE = "同业生产商兼外采买方"


def record_buyer_evidence(profile, incoming):
    """Keep original text owner-private. Only explicitly entered ISO dates establish chronology."""
    current = dict(profile.details.get("buyer_evidence") or {})
    history = current.pop("history", [])
    if not current:
        profile.details["buyer_evidence"] = incoming
        return True, ""
    # Quantity and inquiry edits do not change the proof behind a human confirmation.
    basis = ("source", "source_on", "statement", "demand")
    if current.get("external_purchase") == "confirmed" and all(current.get(k) == incoming.get(k) for k in basis):
        incoming = dict(incoming, external_purchase="confirmed")
    if incoming == current or incoming in history:
        return False, "该依据已登记，当前依据和登记等级未变。"
    if incoming.get("source_on", "") < current.get("source_on", ""):
        active, archived = current, incoming
        message = "本次依据日期较早或未注明，已存入历史依据，当前判断未变。"
    else:
        active, archived = incoming, current
        message = ""
    rows = sorted([archived, *history], key=lambda row: row.get("source_on", ""), reverse=True)
    profile.details["buyer_evidence"] = dict(active, history=rows)
    return True, message


# Match self-identification, not mentions of downstream buyers, partners or competitors.
ROLES = {
    "连锁卖场或超市": r"supermarket(?: chain)?s?|hypermarkets?|retail chain|chain of (?:retail )?stores|连锁(?:卖场|超市)|大型卖场|超市",
    "批发商": r"wholesalers?|wholesale distributors?|批发商|mayoristas?",
    "贸易商或代理": r"trading compan(?:y|ies)|(?:import|sales|buying|sourcing) agents?|贸易商|贸易公司|采购代理",
    "品牌或零售商": r"retailers?|(?:retail )?brands?|零售商|品牌商|品牌方|minoristas?",
    "同业生产商": r"manufacturers?|factor(?:y|ies)|生产商|生产厂家|制造商|工厂|fabricantes?",
    "个人买家": r"personal buyer|individual (?:buyer|consumer)|private (?:buyer|customer)|个人买家|个人消费者",
}
PREFIX = (r"(?:^|[\s，。；,;.!?])(?:(?:we (?:are|operate)|we're|i am|i'm|somos|soy)"
          r"\s+(?:(?:a|an|the|leading|local|large|un|una)\s+){0,3}|"
          r"(?:我们|我|本公司|我司)(?:是|为)(?:一家|一名|一个)?(?:专业|大型)?)")
END = r"(?![a-z']|的)"
PATTERNS = {role: re.compile(PREFIX + r"(?:" + token + ")" + END) for role, token in ROLES.items()}
SECONDARY = {role: re.compile(r"\s*(?:and (?:also )?(?:an? )?|兼营|兼|同时也是)(?:" + token + ")" + END)
             for role, token in ROLES.items()}
# In "supermarket buying agent" the supermarket is the principal. Reduce
# explicit compounds only for matching, keeping the original evidence intact.
AGENCY_PRINCIPAL = re.compile(
    r"\b(?:supermarket(?: chain)?|hypermarket|retail chain|retailer|brand|wholesaler)(?:'s)?\s+"
    r"(?=(?:buying|sourcing) agents?\b(?!'))"
    r"|(?:连锁超市|连锁卖场|大型卖场|超市|零售商|品牌商|品牌方|批发商)(?:的)?(?=采购代理(?!的))"
)
PERSONAL = re.compile(r"\bfor (?:my )?personal use\b|仅供自用|个人自用")
NEGATION = re.compile(r"\b(?:not|no longer|never|no somos)\b|并非|不是|不再|非自用")


def recommend(data):
    if not data:
        return None
    source = unicodedata.normalize("NFKC", data.get("source") or "").casefold().strip()
    if "source" in data and (_unavailable(source) or re.fullmatch(
            r"(?:来信|邮件|电子邮件|e-?mail)(?:\s*[(]?(?:日期不详|未注明日期|无日期|undated)[)]?)?", source)):
        return dict(role="待核实", reason="请补充可核对的出处，例如官网页面或来信日期。")
    text = unicodedata.normalize("NFKC", data.get("statement") or "").casefold().replace("’","'").strip()
    text = AGENCY_PRINCIPAL.sub("", text)
    roles, denied = set(), set()
    for phrase in re.split(r"[。；;!?\n.]+",text):
        if NEGATION.search(phrase):
            positive = re.sub(r"\b(?:not|no longer|never)\s+", "", phrase)
            positive = positive.replace("不是", "是").replace("并非", "是").replace("不再是", "是")
            denied.update(role for role, pattern in PATTERNS.items() if pattern.search(positive))
            continue
        for role, pattern in PATTERNS.items():
            for match in pattern.finditer(phrase):
                roles.add(role)
                # "agents for brands and retailers" does not assert a second role.
                roles.update(other for other, extra in SECONDARY.items() if extra.match(phrase, match.end()))
        if PERSONAL.search(phrase):
            roles.add("个人买家")
    if len(roles) != 1 or roles & denied:
        return dict(role="待核实", reason="身份有冲突，请分开核实。" if roles else "没有明确自述，请补充官网或来信原话。")
    role, = roles
    if role == "个人买家":
        if data.get("quantity") in (1,2):
            return dict(role=role, reason="个人购买一两件，跳过批发分级。仍保留档案和沟通记录。")
        return dict(role=role, reason="先确认是否代公司采购，暂不分级。")
    demand = not _unavailable(data.get("demand"))
    inquiry = not _unavailable(data.get("inquiry"))
    if role == "同业生产商" and not demand:
        return dict(role=role, reason="请先核实是否向其他厂家采购同类商品。")
    if role == "同业生产商" and data.get("external_purchase") == "confirmed":
        role = MIXED_ROLE
    if demand and inquiry:
        return dict(role=role, grade="A", reason="重点 · 有同类采购依据和明确意向。")
    if demand or inquiry:
        return dict(role=role, grade="B", reason="中等 · 仅有采购依据或明确意向之一。")
    return dict(role=role, grade="C", reason="普通 · 暂只有企业身份，尚缺采购依据和意向。")
