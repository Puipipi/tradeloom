"""Owner-reviewed search plans. No search client, page fetch, media access or writes."""
import re
from urllib.parse import urlencode

from django import forms
from django.db.models import Count
from django.http import HttpResponseBadRequest

from workbench.models import ProspectCompany
from workbench.prospecting import keywords, pages
from workbench.prospecting.views import SearchForm

from . import prospect_channels


REGIONS = {"US": "美国", "GB": "英国", "CA": "加拿大", "DE": "德国", "AT": "奥地利",
           "FR": "法国", "ES": "西班牙", "MX": "墨西哥"}
PRODUCTS = ("丝带", "缎带", "雪纱带", "丝绒带", "罗纹带", "铁丝边带", "礼品蝴蝶结")
CRAFTS = {
    "plain": ("", "", "", ""),
    "print": ("printed", "bedruckt", "imprimé", "estampado"),
    "foil": ("foil stamped", "Folienprägung", "marquage à chaud", "estampación en caliente"),
    "woven": ("jacquard", "Jacquard", "jacquard", "jacquard"),
    "embroidered": ("embroidered", "bestickt", "brodé", "bordado"),
}
ENGINES = ("Google", "Bing", "Qwant", "Ecosia")
LANGS = ("en", "de", "fr", "es")


def public_photo(value):
    # No requests or DNS. Ownership and public availability require human confirmation.
    match = re.fullmatch(r"https://([A-Za-z0-9.-]{1,253})(/[A-Za-z0-9_./~-]+[.](?:png|jpe?g|webp))",
                         value, re.I | re.ASCII)
    if not match or len(value) > 480:
        return ""
    host, path = match.groups()
    host = host.lower()
    if (not pages.safe_url("https://" + host + "/") or host.endswith(
            (".home", ".lan", ".corp", ".arpa", ".onion", ".localdomain", ".intranet"))
            or any(len(label) > 63 or label.startswith("-") or label.endswith("-") for label in host.split("."))
            or any(part.lower() in {"", ".", "..", "private", "admin", "login", "account", "internal"}
                   for part in path[1:].split("/"))):
        return ""
    return "https://" + host + path


class Plan(forms.Form):
    prefix = "batch"
    mode = forms.ChoiceField(label="本批目标", choices=SearchForm.base_fields["mode"].choices)
    markets = forms.MultipleChoiceField(label="目标市场", choices=REGIONS.items(),
                                        widget=forms.CheckboxSelectMultiple)
    products = forms.MultipleChoiceField(label="产品（只搜图可不选）", required=False,
                                         choices=[(p, p) for p in PRODUCTS], widget=forms.CheckboxSelectMultiple)
    crafts = forms.MultipleChoiceField(label="工艺", required=False, initial=["plain"],
                                       choices=[("plain", "不限"), ("print", "印花"), ("foil", "烫印"),
                                                ("woven", "提花"), ("embroidered", "刺绣")],
                                       widget=forms.CheckboxSelectMultiple)
    engines = forms.MultipleChoiceField(label="文字搜索", initial=["Google"], required=False,
                                        choices=[(k, k) for k in ENGINES], widget=forms.CheckboxSelectMultiple)
    photos = forms.CharField(label="公开商品图网址（可选）", required=False, max_length=5000,
                             widget=forms.Textarea(attrs={"rows": 3, "placeholder": "每行一个 HTTPS 图片网址，最多 10 个"}))
    approved = forms.BooleanField(label="我已核对本批仅含获准公开的检索条件和产品图网址，同意生成站外检索清单",
                                  widget=forms.CheckboxInput(check_test=lambda value: False))

    def clean_photos(self):
        photos = {}
        for n, text in enumerate(self.cleaned_data["photos"].splitlines(), 1):
            if text.strip():
                url = public_photo(text.strip())
                if not url:
                    raise forms.ValidationError(f"第 {n} 行请填写无参数、无登录信息的公开 HTTPS 图片直链。")
                photos[url] = None
        if len(photos) > 10:
            raise forms.ValidationError("每批最多 10 个不同的图片网址。")
        return list(photos)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if not data["products"] and not data["photos"]:
            raise forms.ValidationError("请选择产品或填写公开图片网址。")
        if data["products"] and not data["engines"]:
            raise forms.ValidationError("请选择文字搜索引擎。")
        terms = []
        for region in data["markets"]:
            for product in data["products"]:
                for word in keywords.suggestions(product, REGIONS[region], data["mode"]):
                    lang = keywords.LANGUAGES.index(word["language"])
                    for craft in data["crafts"] or ["plain"]:
                        phrase = " ".join(filter(None, [word["phrase"], CRAFTS[craft][lang]]))
                        for engine in data["engines"]:
                            terms.append(entry(engine, region, lang, phrase))
                            if len(terms) > 36:
                                raise forms.ValidationError("组合超过 36 条，请减少市场、工艺、产品或引擎后分批生成。")
        data["terms"] = terms
        return data


def entry(engine, region, lang, phrase):
    language = LANGS[lang]
    if engine == "Google":
        url = "https://www.google.com/search?" + urlencode({"q": phrase, "hl": language, "gl": region.lower()})
    elif engine == "Bing":
        url = "https://www.bing.com/search?" + urlencode({"q": phrase, "cc": region.lower()})
    elif engine == "Ecosia":
        url = "https://www.ecosia.org/search?" + urlencode({"q": phrase})
    elif engine == "Qwant":
        url = "https://www.qwant.com/?" + urlencode({"q": phrase, "t": "web"})
    else:
        raise ValueError("Unknown search engine")
    return dict(engine=engine, region=REGIONS[region], language=keywords.LANGUAGES[lang],
                phrase=phrase, url=url)


def shared_sites(owner, mode):
    # One display group per existing host identity, never merge assessments across searches.
    candidates = ProspectCompany.objects.filter(
        search__owner_key=str(owner.pk), search__mode=mode, search__market_trial__isnull=True,
        search__criteria__regex="^[0-9a-f]{64}$").exclude(website="")
    multiple = candidates.values("identity").annotate(n=Count("pk")).filter(n__gt=1)
    rows = list(candidates.filter(identity__in=multiple.values("identity")).select_related("search").only(
        "identity", "name", "website", "assessment", "search__criteria", "search__market", "search__product"
    ).order_by("identity", "pk")[:101])
    groups = {}
    for company in rows[:100]:
        host = pages.host(pages.safe_url(company.website))
        if host and pages.digest(host) == company.identity:
            groups.setdefault(host, []).append(company)
    return {host: items for host, items in groups.items() if len(items) > 1}, len(rows) > 100


def controls(request, channel):
    initial = {}
    if "reuse" in request.GET:
        saved = channel.initial
        engine = saved["channel"].casefold()
        _, country = keywords.market_name(saved["market"])
        initial["mode"] = saved["mode"]
        initial["markets"] = [code for code, region in REGIONS.items()
                              if keywords.market_name(region)[1] == country]
        initial["engines"] = [name for name in ENGINES if name.casefold() == engine]
    data = request.POST if any(k.startswith("batch-") for k in request.POST) else None
    form = Plan(data, initial=initial)
    result = {"batch_form": form, "batch_open": bool(data or initial)}
    if data is not None and form.is_valid():
        values = form.cleaned_data
        result.update(plan=values, batch_markets=[REGIONS[r] for r in values["markets"]])
        result["same_sites"], result["more_sites"] = shared_sites(request.user, values["mode"])
    return result


def invalid_submission(request):
    data = request.POST
    allowed = {"csrfmiddlewaretoken"} | {"batch-" + name for name in Plan.base_fields}
    if (request.GET or request.FILES or set(data) - allowed or data.getlist("batch-approved") != ["on"]
            or len(data.getlist("batch-mode")) != 1
            or any(len(data.getlist(k)) > 1 for k in ("batch-photos", "csrfmiddlewaretoken"))
            or any(len(data.getlist(k)) != len(set(data.getlist(k))) for k in data)):
        return HttpResponseBadRequest("请单独核对并确认本批公开检索条件。")
