"""Internal observations. No automatic responsibility, stock disposition or recovery."""
from django import forms
from django.core.exceptions import ValidationError

from .models import TradeContact


DEFECTS = {
    "thin": "布料稀", "soft": "布料软", "wire_mix": "拷边铁丝规格混用",
    "joints": "300m/卷超过 2 个接头", "burst": "爆铁丝边", "stain": "脏污",
    "short": "短码", "loose": "散卷", "core": "纸管内径不符 38mm",
    "cut": "图案切边", "glitter": "亮片脱落", "other": "其他工艺缺陷",
}


def defect_field():
    return forms.MultipleChoiceField(label="实查缺陷（内部分类，可多选，不代替质检结论）",
                                     choices=list(DEFECTS.items()), required=False,
                                     widget=forms.CheckboxSelectMultiple)


def supplier_options(owner):
    cards = TradeContact.objects.filter(owner=owner, kind="suppliers").order_by("label")
    return [(f"{pk}:{version}", f"{label} · {status} · 第 {version} 版")
            for pk, version, label, status in cards.values_list("pk", "version", "label", "status")]


def record_findings(owner, kind, data, snapshot):
    codes = data.pop("defect_codes", [])
    if codes:
        if len(codes) != len(set(codes)):
            raise ValidationError("请勿重复登记同一缺陷项。")
        if kind == "stock" and data["movement"] != "到货验收":
            raise ValidationError("只有到货验收可登记实查缺陷。")
        if kind == "proof" and not data.get("defect"):
            raise ValidationError("勾选产前样缺陷时请填写发现的问题和依据。")
        data["defect_codes"] = codes
        data["defect_labels"] = [DEFECTS[key] for key in codes]
    if kind != "proof":
        return
    token = data.pop("proof_supplier", "")
    basis = data.pop("proof_supplier_basis", "")
    if bool(token) != bool(basis):
        raise ValidationError("请同时选择供样厂并填写对应送样或生产凭据。")
    if not token:
        return
    pk, version = token.split(":")
    card = TradeContact.objects.select_for_update().filter(
        owner=owner, kind="suppliers", pk=pk, version=version).first()
    if not card:
        raise ValidationError("供样厂资料已变化，请重新核对。")
    design = snapshot["items"][data["item"]]
    for row in snapshot["groups"]["proof"]:
        d = row.details
        if (d["item"] == data["item"] and d.get("design_id") == design.pk
                and d["version"].casefold() == data["version"].casefold()
                and d.get("proof_supplier_id") not in (None, pk)):
            raise ValidationError("同一款同版已登记其他供样厂，请核对原件并使用独立样版号。")
    data.update(proof_supplier_id=pk, proof_supplier_version=card.version,
                proof_supplier_label=card.label, proof_supplier_basis=basis)
