"""Private supplier records and per-material alternatives. No purchase is changed here."""
from django import forms
from django.db.models import Q

from .models import SupplierDetails, SupplyItem


def material_name(value):
    return " ".join(value.split())


class SupplyForm(forms.ModelForm):
    main_items = forms.CharField(label="主供材料及规格（每行一种）", required=False,
                                max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    backups = forms.CharField(label="备供材料及规格（每行一种）", required=False,
                             max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))

    class Meta:
        model = SupplierDetails
        fields = ("person", "reach", "address", "registration", "settlement")
        labels = {"person": "联系人", "reach": "电话、微信或邮箱", "address": "详细地址",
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
    flags = set(available.values_list("primary", flat=True).distinct())
    if not flags:
        note = "没有可比价的主供或备供，请先核对材料名称和合作状态。"
    elif True not in flags:
        note = "暂无可用主供，请核实备供的样品、报价和交期后再带入。"
    elif False not in flags:
        note = "暂无可用备供，建议另找一家核实。"
    else:
        note = "已有主供和备供。带入比价前请核实样品、报价和交期。"
    return cards.filter(pk__in=matches.values("contact_id")), note


def supplier_search(q):
    return (Q(supplier__person__icontains=q) | Q(supplier__reach__icontains=q) |
            Q(supplier__registration__icontains=q) | Q(supplies__material__icontains=q))
