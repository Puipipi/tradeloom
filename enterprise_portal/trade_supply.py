"""Private supplier records and per-material alternatives. No purchase is changed here."""
from datetime import timedelta

from django import forms
from django.utils import timezone
from django.db.models import Q

from .models import SupplierDetails, SupplyItem


def material_name(value):
    return " ".join(value.split())


class SupplyForm(forms.ModelForm):
    channel = forms.ChoiceField(label="寻源渠道", required=False, choices=[
        ("", "未分类"), *[(name, name) for name in ("1688", "行业渠道", "展会", "转介绍", "其他")]])
    main_items = forms.CharField(label="主供材料及规格（每行一种）", required=False,
                                max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    backups = forms.CharField(label="备供材料及规格（每行一种）", required=False,
                             max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))

    class Meta:
        model = SupplierDetails
        fields = ("channel", "person", "reach", "address", "registration", "license_until",
                  "qualification", "qualification_until", "settlement", "availability")
        widgets = {name: forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
                   for name in ("license_until", "qualification_until")}
        labels = {"person": "联系人", "reach": "电话、微信或邮箱", "address": "详细地址",
                  "license_until": "营业执照有效至", "qualification": "资质名称及凭据编号",
                  "qualification_until": "资质有效至", "availability": "试单、供货范围与产能说明",
                  "registration": "营业执照号或统一社会信用代码", "settlement": "账期及结算约定"}

    def __init__(self, contact, data):
        initial = {"main_items": [], "backups": []}
        if contact:
            for item in contact.supplies.order_by("pk"):
                initial["main_items" if item.primary else "backups"].append(item.material)
        initial = {key: "\n".join(lines) for key, lines in initial.items()}
        profile = getattr(contact, "supplier", None)
        if contact and data is not None:
            # A partial card update omits unchanged fields. A posted blank still clears one.
            data = data.copy()
            for key in self.Meta.fields:
                data.setdefault(key, getattr(profile, key, ""))
            for key, value in initial.items():
                data.setdefault(key, value)
        super().__init__(data, instance=profile, initial=initial)

    def clean(self):
        data = super().clean()
        for key, proof in (("license_until", "registration"), ("qualification_until", "qualification")):
            if data.get(key) and not data.get(proof):
                self.add_error(proof, "请登记对应证照依据，或清空有效期。")
        seen = set()
        for key in ("main_items", "backups"):
            names = []
            for line in data.get(key, "").splitlines():
                name = material_name(line)
                if not name:
                    continue
                if len(name) > 96:
                    self.add_error(key, "每行材料和规格不超过 96 字。")
                    break
                if name.casefold() in seen:
                    self.add_error(key, f"本厂的同一材料只登记一次，请核对「{name}」的主备关系。")
                    break
                seen.add(name.casefold())
                names.append(name)
            if key not in self.errors:
                data[key] = names
        return data

    def save_for(self, contact):
        profile = self.save(commit=False)
        profile.contact = contact
        profile.save()
        if not {"main_items", "backups"}.intersection(self.changed_data):
            return
        contact.supplies.all().delete()
        SupplyItem.objects.bulk_create([
            SupplyItem(contact=contact, material=name, primary=key == "main_items")
            for key in ("main_items", "backups") for name in self.cleaned_data[key]
        ])


def find_material(cards, material, inactive):
    matches = SupplyItem.objects.filter(contact__in=cards, material__iexact=material)
    available = matches.exclude(contact__status__in=inactive)
    flags = list(available.values_list("primary", flat=True))
    main = flags.count(True)
    if not flags:
        note = "没有可比价的主供或备供，请先核对材料名称和合作状态。"
    elif True not in flags:
        note = "暂无可用主供，请核实备供的样品、报价和交期后再带入。"
    elif False not in flags:
        note = "暂无可用备供，建议另找一家核实。"
    else:
        note = "已有主供和备供。带入比价前请核实样品、报价和交期。"
    note += f" 当前筛选可选主供 {main} 家，备供 {len(flags)-main} 家，暂停 {matches.count()-len(flags)} 家。"
    if main > 2:
        note += " 主供超过两家，请核对常用的 1–2 家及备选分工。"
    return cards.filter(pk__in=matches.values("contact_id")), note


def supplier_search(q):
    return (Q(source__icontains=q) | Q(supplier__channel__icontains=q) | Q(supplier__address__icontains=q) |
            Q(supplier__qualification__icontains=q) | Q(supplier__settlement__icontains=q) |
            Q(supplier__availability__icontains=q) | Q(supplier__person__icontains=q) | Q(supplier__reach__icontains=q) |
            Q(supplier__registration__icontains=q) | Q(supplies__material__icontains=q))


def credential_dates(card):
    """Only dates explicitly entered for a named credential, independent of cooperation."""
    profile = getattr(card, "supplier", None)
    today = timezone.localdate()
    lines = []
    for title, proof, field in (("营业执照", "registration", "license_until"),
                                ("资质", "qualification", "qualification_until")):
        if not getattr(profile, proof, ""):
            continue
        end = getattr(profile, field)
        if not end:
            lines.append(f"{title}有效期待核对")
            continue
        status = ("已过期" if end < today else "今日到期" if end == today else
                  "30 天内到期" if end <= today + timedelta(days=30) else "有效至")
        lines.append(f"{title}{status}（{end.isoformat()}）")
    return " · ".join(lines)
