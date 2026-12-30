"""Read-only buyer hints from owner-attributed public introductions."""
from urllib.parse import urlsplit

from workbench.models import ProspectCompany, ProspectPage, ProspectPass
from workbench.prospecting import pages

from .customer_buyer import recommend
from .models import OwnerCustomerProfile
from .customer_procurement import _key, _known


def public_buyer_hint(profile, shared_name):
    """Check stored observations only. A cached document by itself is never a source."""
    if not profile or profile.archived or profile.details.get("buyer_evidence"):
        return
    name = profile.details.get("name_en") or shared_name
    site = profile.details.get("website", "")
    if not _known(name) or not pages.safe_url(site) or urlsplit(site).query or "#" in site:
        return
    site = site.rstrip("/")
    host = pages.host(site)
    matches = ProspectCompany.objects.filter(
        search__owner_key=str(profile.owner_id), search__market_trial__isnull=True,
        search__criteria__regex="^[0-9a-f]{64}$", website__in=(site, site + "/"),
        identity=pages.digest(host),
    ).order_by("-search__updated", "-pk").select_related("search")
    # Never decide from a partial selection of this site's saved evidence.
    candidates = list(matches[:21])
    if len(candidates) > 20:
        return
    if not candidates:
        return
    # A single public identity must not silently select between duplicate owner profiles.
    others = OwnerCustomerProfile.objects.filter(
        owner_id=profile.owner_id, archived=False, details__website__in=(site, site + "/")
    ).exclude(pk=profile.pk).values_list("details__name_en", "customer__display_name")
    if any(_key(english or shared) == _key(name) for english, shared in others):
        return
    observations = {}
    for company in candidates:
        if _key(company.name) != _key(name):
            continue
        for fact in company.evidence:
            if not isinstance(fact, dict) or fact.get("kind") != "company_intro":
                continue
            url, quote = fact.get("url"), fact.get("quote")
            if (not isinstance(url, str) or not url or pages.safe_url(url) != url or pages.host(url) != host
                    or not isinstance(quote, str) or not quote.strip() or quote.endswith("…")
                    or fact.get("unconfirmed_on") or company.search.site.get("usage") in ("offline", "reference")):
                return
            observations.setdefault((url, quote), set()).add(company.search_id)
    if not observations:
        return
    documents = {page.url: page.content for page in ProspectPage.objects.filter(
        identity__in=[pages.digest(pages.canonical(url)) for url, _ in observations])}
    fresh = {}
    receipts = list(ProspectPass.objects.filter(
        search_id__in=set().union(*observations.values())).order_by("-pk")[:51])
    if len(receipts) > 50:
        return
    for record in receipts:
        if record.receipt.get("errors"):
            return
        for step in record.receipt.get("steps", []):
            if step.get("cache") is False and step.get("url"):
                fresh.setdefault((record.search_id, step["url"]), record.created)
    sources, roles = [], set()
    for (url, quote), ids in observations.items():
        page = documents.get(url)
        if (not isinstance(page, dict) or page.get("url") != url or page.get("access") or page.get("contact_scope")
                or pages.challenge_document(page)
                or [v for k, v in page.get("org_fields", []) if k == "company_intro"] != [quote]):
            return
        read_at = max((fresh[(pk, url)] for pk in ids if (pk, url) in fresh), default=None)
        if read_at is None:
            return
        advice = recommend({"statement": quote, "source": url})
        if advice["role"] == "待核实":
            return
        roles.add(advice["role"])
        sources.append({"statement": quote, "url": url, "read_at": read_at})
    if len(roles) == 1:
        return {"role": advice["role"], "grade": advice.get("grade") if not profile.grade else None,
                "sources": sources}
