"""An owner's in-app watch list over saved reference quotes, with no automatic retrieval."""
from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib.auth import get_user_model
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render

from .models import CurrencyWatch
from .owner_sku_rates import MARKETS


def watch_rows(owner, today):
    saved = {watch.market: watch for watch in CurrencyWatch.objects.filter(owner=owner)}
    rates = {r.market: r for r in owner.sku_market_rates.filter(hs_code="", market__in=saved)}
    for market, (_, currency) in MARKETS.items():
        if market == "CN":
            continue
        config = saved.get(market)
        quote = rates.get(market)
        basis = 100 if market == "JP" else 1
        target = config.target if config else None
        value = None
        hit = False
        if not target or config.direction not in {"above", "below"}:
            status = "未设置"
        elif not quote:
            status = "尚无参考价，请到商品台账刷新"
        elif quote.source == "手工录入":
            status = "手填价不用于提醒"
        elif quote.observed != today or quote.rate <= 0 or not quote.source.strip():
            status = "缺少当日有效参考价，请核对来源日期"
        else:
            value = quote.rate * basis
            hit = value >= target if config.direction == "above" else value <= target
            status = "已到提示线" if hit else "未到提示线"
        shown = format(value.normalize(), "f") if value is not None else ""
        yield {"market": market, "unit": f"{basis} {currency}", "config": config,
               "quote": quote, "value": shown, "hit": hit, "status": status}


class WatchForm(forms.Form):
    direction = forms.ChoiceField(label="提示条件", choices=(
        ("above", "达到或高于"), ("below", "达到或低于"), ("off", "关闭提醒")))
    target = forms.DecimalField(label="人民币金额（关闭时可留空）", max_digits=18,
                                decimal_places=6, min_value=Decimal("0.000001"), required=False)

    def clean(self):
        values = super().clean()
        if values.get("direction") == "off":
            values["target"] = None
        elif "target" in values and values["target"] is None:
            self.add_error("target", "开启前请填写对应的人民币金额。")
        return values


def configure(request, today):
    data = request.POST if request.method == "POST" else None
    selected = ""
    if data is not None:
        selected = data.get("market")
        if (selected not in MARKETS or selected == "CN"
                or set(data) - {"market", "direction", "target", "revision", "csrfmiddlewaretoken"}
                or any(len(data.getlist(key)) != 1 for key in data)):
            return HttpResponseBadRequest()
        # The deadlines view supplies the transaction. Also serialize first-time saves.
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
    rows = list(watch_rows(request.user, today))
    saved = None
    markers = request.GET.getlist("saved")
    for row in rows:
        key, config = row["market"], row["config"]
        row["revision"] = config.revision if config else 0
        # Keep at most one pending confirmation per currency in this session.
        receipt = f"currency_watch_saved_{key}"
        if data is None and len(markers) == 1 and request.session.get(receipt) == [
                markers[0], str(request.user.pk), row["revision"]]:
            request.session.pop(receipt)
            saved = key
        form = row["form"] = WatchForm(data if selected == key else None, auto_id=key + "_%s",
                                      initial={"direction": config.direction if config else "off",
                                               "target": config.target if config else None})
        if selected != key:
            continue
        if data.get("revision") != str(row["revision"]):
            return render(request, "enterprise_portal/deadlines.html", {"conflict": True}, status=409)
        if form.is_valid():
            watch, _ = CurrencyWatch.objects.update_or_create(
                owner=request.user, market=key,
                defaults={**form.cleaned_data, "revision": row["revision"] + 1})
            marker = uuid4().hex
            request.session[receipt] = [marker, str(request.user.pk), watch.revision]
            return redirect(f"{request.path}?watch=1&saved={marker}#watch-{key}")
    return render(request, "enterprise_portal/deadlines.html",
                  {"currency_watches": rows, "now": today, "watch_saved": saved})
