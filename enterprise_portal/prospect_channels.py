"""Owner's offline searches. These keys can never be selected as a public search."""
import unicodedata

from django import forms
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models.functions import Lower
from django.http import Http404, HttpResponseBadRequest, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse

from workbench.models import ProspectSearch
from workbench.prospecting.keywords import MARKETS
from workbench.prospecting.pages import digest
from workbench.prospecting.views import SearchForm


PREFIX = "offline:"  # Public search keys are exactly 64 lowercase hexadecimal characters.


class PlainText(forms.CharField):
    def to_python(self, value):
        text = unicodedata.normalize("NFKC", super().to_python(value) or "")
        if text and (not any(c.isalpha() for c in text) or
                     any(not (c.isalnum() or c in " -'’()") for c in text)):
            raise forms.ValidationError("只填名称或检索词，不要填写网址、邮箱、链接或特殊符号。")
        return " ".join(text.split())


class ChannelForm(forms.Form):
    prefix = "manual"
    channel = PlainText(label="搜索引擎或当地目录名称", max_length=60,
                        widget=forms.TextInput(attrs={"list": "regional-channels"}))
    market = PlainText(label="地区", max_length=80)
    language = PlainText(label="语言", max_length=30)
    mode = forms.ChoiceField(label="目标", choices=[("", "请选择买方类型"), *SearchForm.base_fields["mode"].choices])
    phrase = PlainText(label="可复制的检索词", max_length=100)


def saved(owner):
    return ProspectSearch.objects.filter(
        owner_key=str(owner.pk), criteria__startswith=PREFIX, market_trial__isnull=True,
        site__usage="offline", frontier=[], visited=[])


def lookup(entries, key):
    if not key.isascii() or not key.isdecimal() or not 1 <= len(key) <= 18:
        raise Http404
    return get_object_or_404(entries, pk=key)


@transaction.atomic
def submit(request):
    data = request.POST
    keys = set(data) - {"csrfmiddlewaretoken"}
    if request.GET or request.FILES or any(len(data.getlist(k)) != 1 for k in data):
        return HttpResponseBadRequest("常用渠道参数无效。")
    path = reverse("enterprise-prospect-discovery")
    if keys == {"manual-remove"}:
        row = lookup(saved(request.user).select_for_update(), data["manual-remove"])
        if row.passes.exists() or row.companies.exists():
            return HttpResponseBadRequest("含有搜索结果，请保留原记录。")
        row.delete()
        return HttpResponseRedirect(path + "?channel_page=1#channels")
    form = ChannelForm(data)
    if keys != {form.add_prefix(k) for k in form.fields}:
        return HttpResponseBadRequest("请单独提交常用渠道。")
    if not form.is_valid():
        return form
    fields = form.cleaned_data
    names = ("channel", "market", "language", "mode", "phrase")
    key = digest("|".join(fields[k].casefold() for k in names))
    row, _ = ProspectSearch.objects.get_or_create(
        owner_key=str(request.user.pk), criteria=PREFIX + key[:64 - len(PREFIX)],
        defaults=dict(mode=fields["mode"], market=fields["market"], product=fields["phrase"],
                      site={"usage": "offline", "channel": fields["channel"], "language": fields["language"]}))
    return HttpResponseRedirect(f"{path}?reuse={row.pk}#channels")


def controls(request, selected, words, page, form):
    initial = {}
    entries = saved(request.user)
    if "reuse" in request.GET:
        row = lookup(entries, request.GET["reuse"])
        initial = dict(mode=row.mode, market=row.market, phrase=row.product,
                       language=row.site["language"], channel=row.site["channel"])
    elif "word" in request.GET:
        index = request.GET["word"]
        if (not selected or not index.isascii() or not index.isdecimal()
                or len(index) > 2 or not 1 <= int(index) <= len(words)):
            raise Http404
        hint = words[int(index) - 1]
        initial = dict(mode=selected.mode, phrase=hint["phrase"], language=hint["language"])
        try:
            initial["market"] = ChannelForm.base_fields["market"].clean(selected.market)
        except forms.ValidationError:
            pass
    options = []
    if initial.get("market"):
        key = initial["market"].lower()
        aliases = next((s.split("|") for _, s, _ in MARKETS if key in s.split("|")), [key])
        regional = entries.alias(region=Lower("market")).filter(region__in=aliases, mode=initial["mode"])
        options = regional.values_list("site__channel", flat=True).order_by("site__channel").distinct()[:30]
    return {"channel_form": form or ChannelForm(initial=initial), "channel_options": options,
            "channels": Paginator(entries.order_by("-pk"), 10).get_page(page),
            "channels_open": bool(initial or form or "channel_page" in request.GET)}
