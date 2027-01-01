"""Allowlisted, offline customer catalog. Never export source names or ledger costs."""
import re
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Count, OuterRef, Q, Subquery
from django.template.loader import render_to_string


CURRENCIES = ("", "USD", "CNY", "EUR", "GBP", "JPY", "AUD", "HKD")


def find_skus(owner, post):
    from workbench.models import OwnerSku, OwnerSkuCostEntry

    filters = {k: post.get(k, "").strip() for k in ("term","size","material","floor","ceiling","currency")}
    if any(len(v) > 120 for v in filters.values()):
        raise ValidationError("每项筛选条件限 120 字以内。")
    skus = OwnerSku.objects.filter(owner=owner, active=True)
    if term := filters["term"]:
        skus = skus.filter(Q(sku__icontains=term) | Q(name__icontains=term) |
                           Q(series__icontains=term) | Q(sub_category__icontains=term))
    if filters["size"]:
        skus = skus.filter(size__iexact=filters["size"])
    if filters["material"]:
        skus = skus.filter(material__icontains=filters["material"])
    if filters["floor"] or filters["ceiling"]:
        if not filters["currency"] or filters["currency"] not in CURRENCIES:
            raise ValidationError("按台账价筛选时请选择币种。")
        bounds = {}
        for field in ("floor", "ceiling"):
            if value := filters[field]:
                if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", value):
                    raise ValidationError("请输入非负的台账售价，最多六位小数。")
                bounds[field] = Decimal(value)
        if len(bounds)==2 and bounds["floor"] > bounds["ceiling"]:
            raise ValidationError("请核对最低价和最高价。")
        latest = OwnerSkuCostEntry.objects.filter(sku_id=OuterRef("pk")).order_by("-created_at","-pk")
        # IDs are random. Never resolve a timestamp tie by guessing which quote came last.
        counts = latest.order_by("-created_at").values("created_at").annotate(n=Count("pk"))
        skus = skus.alias(
            last_price=Subquery(latest.values("price")[:1]),
            currency=Subquery(latest.values("price_currency")[:1]),
            latest_count=Subquery(counts.values("n")[:1]),
        ).filter(currency=filters["currency"], last_price__gt=0, latest_count=1)
        if "floor" in bounds:
            skus = skus.filter(last_price__gte=bounds["floor"])
        if "ceiling" in bounds:
            skus = skus.filter(last_price__lte=bounds["ceiling"])
    rows = list(skus.values("sku","name","size","material")[:101])
    return {"matches": rows[:100], "more": len(rows)>100}


def cards(post, count):
    language = post.get("book")
    currency = post.get("book_currency", "")
    if language not in ("en", "zh") or currency not in CURRENCIES:
        raise ValidationError("请选择画册语言和报价币种。")
    limits = dict(code=120, product=300, spec=430, minimum=9, unit=16)
    if currency:
        limits["price"] = 20
    columns = {k: post.getlist("book_" + k) for k in limits}
    if any(len(col) != count for col in columns.values()):
        raise ValidationError("照片与商品信息数量不符，请逐张核对。")
    result = []
    for n in range(count):
        row = {k: col[n].strip() for k, col in columns.items()}
        if any(not v or len(v) > limits[k] for k,v in row.items()):
            raise ValidationError(f"请填全第 {n+1} 张照片的对外资料，报价时每款都需填写单价。")
        if not re.fullmatch(r"[1-9][0-9]{0,8}", row["minimum"]):
            raise ValidationError(f"第 {n+1} 张的起订量请填写正整数。")
        if currency and (not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", row["price"])
                         or Decimal(row["price"]) <= 0):
            raise ValidationError(f"第 {n+1} 张的报价须为正数，最多六位小数。")
        row["summary"] = " · ".join([row["code"], row["product"], row["spec"],
            "MOQ " + row["minimum"] + " " + row["unit"]] +
            ([currency + " " + row["price"] + " / " + row["unit"]] if currency else []))
        result.append(row)
    return dict(english=language=="en", currency=currency, products=result)


def page(book):
    return render_to_string("enterprise_portal/catalog_book.html", book).encode("utf-8")
