"""Owner preparation only. No platforms, delivery queues, contacts or cost inputs."""
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
import re
from unicodedata import normalize
from uuid import uuid4

from types import SimpleNamespace

from django import forms
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render

from workbench.models import OwnerSku
from .email_login import is_verified_enterprise_session
from .models import OwnerPostPlan
from .policy import capability_policy


PAGE = "enterprise_portal/inbound.html"
SALT = "catalog.inbound.v1"
SOCIAL = ("LinkedIn", "Facebook", "TikTok", "抖音")
PRODUCTS = {
    "丝带": "Ribbon", "织带": "Webbing", "彩带": "Ribbon", "缎带": "Satin ribbon", "罗纹带": "Grosgrain ribbon",
    "雪纱带": "Organza ribbon", "蝴蝶结": "Bow", "装饰带": "Decorative ribbon", "礼品丝带": "Gift ribbon",
    "涤纶带": "Polyester ribbon", "棉带": "Cotton tape", "花边": "Lace trim", "金葱带": "Glitter ribbon",
    "织唛": "Woven label", "松紧带": "Elastic band", "礼品包装带": "Gift wrap ribbon", "绒带": "Velvet ribbon",
}
MATERIALS = {
    "棉": "Cotton", "纯棉": "Cotton", "涤纶": "Polyester", "聚酯纤维": "Polyester", "尼龙": "Nylon",
    "丝绸": "Silk", "真丝": "Silk", "雪纱": "Organza", "缎面": "Satin", "色丁": "Satin",
    "绒面": "Velvet", "亚麻": "Linen", "黄麻": "Jute", "人造丝": "Rayon", "锦纶": "Nylon",
}
UNITS = {"roll": ("卷", "roll"), "piece": ("件", "piece"), "metre": ("米", "metre"), "yard": ("码", "yard")}
USES = {"wrap": ("礼品包装", "gift wrapping"), "craft": ("手工制作", "craft projects"),
        "decor": ("节日装饰", "seasonal décor"), "garment": ("服装辅料", "garment trims")}
RISK = re.compile(
    r"[@<>￥¥$€£]|(?:https?:|www\.|\.com\b|\.cn\b)|(?:\d[\s().+-]*){7}|"
    r"成本|底价|利润|进价|毛利|微信|电话|邮箱|认证|证书|保证|第一名|无毒|环保|包邮|现货|"
    r"\b(?:costs?|profit|margin|whatsapp|email|wechat|tel|phone|certifi\w*|ISO|CE|FDA|REACH|"
    r"OEKO|guarantee\w*|best|organic|non-toxic|free shipping|in stock)\b", re.I)


def _term(value, vocabulary):
    key = normalize("NFKC", value).strip().casefold()
    return next(((cn, en) for cn, en in vocabulary.items() if key in (cn, en.casefold())), None)


def _facts(row):
    # Only complete known terms and a single dimension, never raw description fields.
    name, fabric = _term(row.name, PRODUCTS), _term(row.material, MATERIALS)
    match = re.fullmatch(r"(?:宽度?|带宽|width)?\s*(\d{1,4}(?:\.\d{1,3})?)\s*(mm|cm|毫米|厘米|in|英寸)",
                         normalize("NFKC", row.size).strip(), re.I)
    compound = re.fullmatch(r"(蓝色|红色|绿色|黑色|白色)?(双面|单面)?(缎带|丝带|织带|罗纹带)", row.name.strip())
    if not name and compound:
        colour = {"蓝色": "Blue", "红色": "Red", "绿色": "Green", "黑色": "Black", "白色": "White"}
        face = {"双面": "double-sided", "单面": "single-sided"}
        label = " ".join(filter(None, (colour.get(compound[1]), face.get(compound[2]), PRODUCTS[compound[3]])))
        name = (compound[0], label)
    if not fabric and normalize("NFKC", row.material).strip() in ("100%涤纶", "100% polyester"):
        fabric = ("涤纶", "Polyester")
    bundle = re.fullmatch(r"(\d{1,4}(?:\.\d{1,3})?)\s*(mm|cm|毫米|厘米)\s*[×xX*]\s*(\d{1,4}(?:\.\d{1,3})?)\s*(m|米|yd|码)",
                          normalize("NFKC", row.size).strip(), re.I)
    if bundle and Decimal(bundle[3]) > 0:
        match = bundle
    if not name or not fabric or not match or Decimal(match[1]) <= 0:
        return None
    unit = {"毫米": "mm", "厘米": "cm", "英寸": "in"}.get(match[2], match[2].lower())
    dimension = f"{match[1]} {unit}"
    if bundle:
        length_unit = {"米": "m", "码": "yd"}.get(bundle[4], bundle[4].lower())
        dimension += f" × {bundle[3]} {length_unit}"
    return {"zh": name[0], "en": name[1], "fabric": fabric[1], "material": fabric[0],
            "dimension": dimension}


def _stamp(row):
    values = [row.pk, row.sku, row.name, row.material, row.size, row.updated_at.isoformat()]
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _token(owner, sku, revision, inputs=None):
    return signing.dumps([owner.pk, sku.pk, _stamp(sku), revision, inputs], salt=SALT)


class Brief(forms.Form):
    purpose = forms.ChoiceField(choices=[(k, v[0]) for k, v in USES.items()], label="核实用途")
    unit = forms.ChoiceField(choices=[(k, v[0]) for k, v in UNITS.items()], label="供货单位")
    minimum = forms.IntegerField(min_value=1, max_value=999999, label="批发起订量（按供货单位）")
    pack = forms.IntegerField(min_value=1, max_value=9999, label="每零售包装内的供货单位数")
    start = forms.DateTimeField(label="首条计划时间（北京时间）", input_formats=["%Y-%m-%dT%H:%M"],
                                widget=forms.DateTimeInput(attrs={"type": "datetime-local"}))
    interval = forms.IntegerField(label="每条相隔天数", min_value=1, max_value=90, initial=2)
    verified = forms.BooleanField(label="我已核实此款的对外信息、用途、供货与包装口径。")

    def __init__(self, *args, manual=False):
        super().__init__(*args, auto_id=False)
        if manual:
            for key, label, values in (("name", "公开品类", PRODUCTS), ("material", "公开材质", MATERIALS)):
                self.fields[key] = forms.ChoiceField(label=label, choices=[("", "请选择")] + [(v, v) for v in values])
            self.fields["size"] = forms.CharField(label="公开尺寸（如 25 mm）", max_length=30)
            self.order_fields(["name", "material", "size"])

    def clean(self):
        data = super().clean()
        if not self.errors:
            last = datetime.fromisoformat(data["start"]) + timedelta(days=data["interval"] * 3)
            if last.year > 2099:
                raise forms.ValidationError("请将最后一条推广时间安排在 2099 年底前。")
            if "size" in data and not _facts(SimpleNamespace(**data)):
                raise forms.ValidationError("请使用正数尺寸和认可的单位。")
        return data

    def clean_start(self):
        raw = self.data.get("start", "")
        if not re.fullmatch(r"20\d\d-\d\d-\d\dT\d\d:\d\d", raw):
            raise forms.ValidationError("请选择有效的北京时间。")
        return raw


def _draft(f, data):
    use, english = USES[data["purpose"]]
    unit, en_unit = UNITS[data["unit"]]
    minimum, pack = data["minimum"], data["pack"]
    dim = f["dimension"]
    product = f"{f['en']} · {f['fabric']} · {dim}"
    zh = f"{f['material']}{f['zh']} · {dim}"
    moq = f"{minimum} {en_unit}" + ("s" if minimum != 1 else "")
    size = f"{pack} {en_unit}" + ("s" if pack != 1 else "")
    channels = [
        ("LinkedIn", f"Sourcing for {english} | {product}",
         f"Comparing {english} options? Consider {product}. Minimum order: {moq}. "
         "What quantity and delivery window should we check?"),
        ("Facebook", f"A closer look at {f['en'].lower()} for {english}",
         f"Which colours would you pair with this {f['fabric'].lower()} {f['en'].lower()} "
         f"({dim}) for {english}? Share your project idea."),
        ("TikTok", f"{dim} in detail | {f['en']}",
         f"From texture to {english}: {product}. Which detail would you like to see next? #ProductDetails"),
        ("抖音", f"{use}怎么选{f['zh']}？",
         f"先看材质，再看尺寸：{zh}。用在{use}上，你更想看哪种配色？ #{use}"),
    ]
    start = datetime.strptime(data["start"], "%Y-%m-%dT%H:%M")
    entries = [dict(target=channel, title=title, copy=copy, id=uuid4().hex,
                    when=(start + timedelta(days=n*data["interval"])).isoformat(timespec="minutes"))
               for n, (channel, title, copy) in enumerate(channels)]
    return {
        "plan": {"product": product, "entries": entries, "format": "tradeloom-product-posts-v1"},
        "listings": [
            ("Alibaba.com", f"Wholesale {product} for {english}",
             f"{product}. For {english}. Minimum order: {moq}. Please specify quantity and destination for a quotation.",
             f"此款有明确的批量询价门槛（{minimum} {unit}），适合检查是否匹配目标批发买家。",
             "先确认类目和供货能力，再按同一单位核实阶梯价、打样条件和交期。记录有效询盘的数量档。"),
            ("Made-in-China.com", f"{f['fabric']} {f['en']} for {english}, {dim}",
             f"Material: {f['fabric']}\nSize: {dim}\nApplication: {english}\nOrder unit: {en_unit}\nMOQ: {moq}",
             f"可用{f['material']}、{dim}两项实物参数对照同类款式。优先准备可核对尺寸的实拍图。",
             "逐项核对属性和数量档，不把认证或出厂能力当作默认卖点。图片移除网址和联系方式。"),
            ("Amazon", f"{f['en']} for {english}, {dim}, {size} per pack",
             f"Material: {f['fabric']}\nSize: {dim}\nPackage contents: {size}\nUse: {english}",
             f"可按每包 {pack} {unit} 核对具体零售包装。批发起订量不等于买家收到的件数。",
             "先按品牌、尺寸和包装查目录。确认匹配后再整理变体、主图、库存和履约设置。按站点复核要求。"),
        ],
        "seo": [("标题与一级标题", f"{product} for {english}"),
                ("摘要草稿", f"Explore {product} for {english}. Check dimensions and ask about quantities from {moq}."),
                ("实物图说明草稿", f"{f['fabric']} {f['en'].lower()}, {dim}")],
    }


def _invalid():
    return HttpResponseBadRequest("请从推广页面重新选择，核对排期时间、渠道、对外文案和确认项。")


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError
    return dict(pairs)


def _plan(raw, product):
    if len(raw) > 80000:
        raise ValueError
    plan = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(plan, dict) or set(plan) != {"product", "entries", "format"}
            or plan["format"] != "tradeloom-product-posts-v1" or plan["product"] != product
            or not isinstance(plan["entries"], list) or not 1 <= len(plan["entries"]) <= 24):
        raise ValueError
    ids, slots = set(), set()
    for item in plan["entries"]:
        if not isinstance(item, dict) or set(item) != {"id", "target", "title", "copy", "when"}:
            raise ValueError
        if not all(isinstance(v, str) for v in item.values()) or item["target"] not in SOCIAL:
            raise ValueError
        if not re.fullmatch("[a-f0-9]{32}", item["id"]) or item["id"] in ids:
            raise ValueError
        ids.add(item["id"])
        slot = item["when"], item["target"]
        if (slot in slots or not re.fullmatch(r"20\d\d-\d\d-\d\dT\d\d:\d\d", item["when"])
                or datetime.strptime(item["when"], "%Y-%m-%dT%H:%M").isoformat(timespec="minutes") != item["when"]):
            raise ValueError
        slots.add(slot)
        title, copy = item["title"], item["copy"]
        if (not copy.strip() or len(copy.encode("utf-16-le")) > 4800
                or len(title.encode("utf-16-le")) > 400 or "\n" in title
                or re.search(r"[\x00-\x09\x0b-\x1f\x7f\ud800-\udfff]", title+copy)
                or any(RISK.search(normalize("NFKC", v)) for v in (title, copy))):
            raise ValueError
    plan["entries"].sort(key=lambda item: item["when"])
    return plan


def _index(request, owner):
    query = request.GET.get("q", "").strip()
    if len(query) > 120:
        return _invalid()
    skus = OwnerSku.objects.filter(owner=owner, active=True)
    if query:
        skus = skus.filter(sku__icontains=query)
    rows = list(skus.order_by("sku", "pk")[:21])
    saved = {p.sku_id: p for p in OwnerPostPlan.objects.filter(owner=owner, sku_id__in=[r.pk for r in rows[:20]])}
    for row in rows[:20]:
        row.facts = _facts(row)
        row.brief = Brief(manual=not row.facts)
        row.saved = saved.get(row.pk)
        row.stale = row.saved and row.saved.source_stamp != _stamp(row)
        row.ticket = _token(owner, row, row.saved.revision if row.saved else 0)
    return render(request, PAGE, dict(rows=rows[:20], more=len(rows)>20, query=query))


def workspace(request):
    if (request.GET.getlist("inbound") != ["1"] or set(request.GET) - {"inbound", "q"}
            or len(request.GET.getlist("q")) > 1 or request.FILES
            or request.headers.get("Sec-Fetch-Site") in ("same-site", "cross-site")):
        raise PermissionDenied
    with transaction.atomic():
        owner = get_user_model().objects.filter(pk=request.user.pk).first()
        if not owner or not is_verified_enterprise_session(request) or not capability_policy(owner)["batch_detail"]:
            raise PermissionDenied
        if request.method == "GET":
            return _index(request, owner)
        post = request.POST
        action = post.get("action")
        required = {"prepare": set(Brief.base_fields), "open": set(), "save": {"plan", "checked"}}
        fields = set(post)-{"csrfmiddlewaretoken", "action", "ticket"}
        if (action not in required or (action != "prepare" and fields != required[action])
                or any(len(v) != 1 for _, v in post.lists())):
            return _invalid()
        try:
            uid, code, stamp, revision, inputs = signing.loads(post.get("ticket", ""), salt=SALT, max_age=86400)
        except signing.BadSignature:
            return _invalid()
        if uid != owner.pk:
            raise PermissionDenied
        sku = get_object_or_404(OwnerSku.objects.select_for_update(), pk=code, owner=owner, active=True)
        saved = OwnerPostPlan.objects.select_for_update().filter(sku_id=code, owner=owner).first()
        facts = _facts(sku)
        if stamp != _stamp(sku) or revision != (saved.revision if saved else 0):
            return render(request, PAGE, {"conflict": True}, status=409)
        if action == "prepare":
            form = Brief(post, manual=not facts)
            if fields != set(form.fields) or inputs is not None or post["verified"] != "on" or not form.is_valid():
                return _invalid()
            inputs = {k: v for k, v in form.cleaned_data.items() if k != "verified"}
        elif action == "open":
            if inputs is not None or not saved or saved.source_stamp != stamp:
                return render(request, PAGE, {"conflict": True}, status=409)
            inputs = saved.inputs
        elif not inputs or post["checked"] != "yes":
            return _invalid()
        if not facts:
            facts = _facts(SimpleNamespace(**inputs))
        result = _draft(facts, inputs)
        if action == "save":
            try:
                plan = _plan(post["plan"], result["plan"]["product"])
            except (ValueError, TypeError, RecursionError):
                return _invalid()
            revision += 1
            saved, _ = OwnerPostPlan.objects.update_or_create(owner=owner, sku_id=code, defaults={
                "source_stamp": stamp, "inputs": inputs, "plan": plan, "revision": revision})
        if action != "prepare":
            result["plan"] = saved.plan
        result.update(ticket=_token(owner, sku, revision, inputs), revision=revision, sku=sku,
                      stored=action == "save", replacing=bool(saved and action == "prepare"))
        return render(request, PAGE, result)
