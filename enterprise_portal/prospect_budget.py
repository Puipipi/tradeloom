"""Owner-specific prospecting controls. No stored plan preserves the original opt-in path."""
from .models import OwnerProspectBudget


MODES = {
    "rules": "只用规则",
    "local": "规则和本机排序",
    "metered": "保留逐次付费检索入口",
}


def current(owner):
    row = OwnerProspectBudget.objects.filter(owner=owner).values_list("mode", "revision").first()
    if row is None:
        return "metered", 0
    mode, revision = row
    return (mode if mode in MODES else "rules"), revision


def summary(owner):
    mode, revision = current(owner)
    return MODES[mode] if revision else "沿用原设置，按配置排序，付费检索需逐次确认"
