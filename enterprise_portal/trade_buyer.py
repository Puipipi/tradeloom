"""Select buyer-specific steps in a single order's chronological history."""


def buyer_changes(leads, *, include_first=False):
    """Blank means unchanged. Unlink is explicit. Returning to a buyer starts anew."""
    buyer = None
    for pk, details in leads:
        selected = details.get("buyer_record")
        if selected and selected != buyer:
            if buyer is not None or include_first:
                yield pk
            buyer = selected


def buyer_boundary(groups, *, include_first=False):
    leads = ((r.pk, r.details) for r in groups.get("lead", ()))
    return max(buyer_changes(leads, include_first=include_first), default=0)


def current_shipping_documents(groups):
    """Keep history intact but remove stale documents from current calculations."""
    boundary = buyer_boundary(groups)
    missing = []
    if boundary:
        for kind, title in (("booking_info", "订舱资料"), ("customs_info", "报关资料"),
                            ("invoice_info", "发票资料")):
            previous = groups.get(kind)
            if previous:
                groups[kind] = [row for row in previous if row.pk > boundary]
                if not groups[kind]:
                    missing.append(title)
    return missing
