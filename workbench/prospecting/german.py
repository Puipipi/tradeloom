"""German ribbon text on a supplied company site. No search provider or form submission."""
import re
from urllib.parse import urlsplit

from . import keywords, routes


# Reuse the same product families as the local search phrases. No user text in URLs.
def _name(word):
    if word.endswith("band"):
        return re.escape(word[:-4]) + r"b(?:and|änder)"
    if word == "Geschenkschleifen":
        return r"Geschenkschleifen?"
    return re.escape(word)


def product_pattern(product, market):
    if keywords.market_name(market)[1] != "Deutschland":
        return None
    names = {item[1] for item in keywords.product_names(product)}
    if keywords.GENERIC[1] in names:
        names.update(item[1] for _, item in keywords.PRODUCTS if item[0].endswith("ribbon"))
    if names:
        return re.compile(r"\b(?:" + "|".join(_name(n) for n in sorted(names)) + r")\b", re.I)


def specific_fit(phrases, facts):
    # Translate only a complete known phrase. "Wired satin ribbon" is not just "Satinband".
    names = [item[1] for _, item in keywords.PRODUCTS if item[0] in phrases]
    return any(re.search(r"\b" + _name(name) + r"\b", fact["quote"], re.I)
               for name in names for fact in facts if fact["kind"] == "product")


def site_links(page, pattern, name, website):
    for url, label, _ in page["links"]:
        if not routes.business_link(page["url"], url) or urlsplit(url).query:
            continue
        match = pattern.search(label)
        if match:
            yield routes.task(url, "product", 86, "按德语品名核对指定官网 · " + match[0],
                              name=name, website=website)
        elif re.fullmatch(r"Über uns|Liefergebiet|Vertriebsgebiet", label.strip(), re.I):
            yield routes.task(url, "company", 102, "核对指定官网的德语公司或地区说明 · " + label,
                              name=name, website=website)


# Require affirmative statements. A cart, a country selector or "Handel" alone is insufficient.
NON_EVIDENCE = re.compile(
    r"\b(?:nicht|kein\w*|nie|ohne|weder|ausgeschlossen|eingestellt|gesucht|suchen|stellenangebot\w*|land auswählen)\b|\?", re.I
)
TERRITORY = re.compile(
    r"\b(?:wir liefern|versand|lieferung|wir (?:betreuen|beliefern) den (?:fach|einzel)handel) "
    r"(?:nach|in|innerhalb) deutschland(?:s)?\b"
    r"|\b(?:vertriebsgebiet|liefergebiet)\s*:\s*deutschland\b", re.I
)
RETAIL = re.compile(r"\b(?:wir verkaufen|verkauf) (?:auch )?an (?:privatkunden|endverbraucher)\b", re.I)
AGENCY = re.compile(r"\bwir sind (?:eine )?(?:handelsvertretung|handelsagentur|handelsvertreter)\b", re.I)
BUYERS = re.compile(r"\bwir (?:betreuen|beliefern) (?:den (?:fach|einzel)handel|einzelhändler)\b", re.I)
WHOLESALE = re.compile(r"\b(?:wir sind (?:ein )?gro(?:ß|ss)händler|gro(?:ß|ss)handel für)\b", re.I)
B2B_ONLY = re.compile(r"\b(?:nur|ausschließlich) (?:für |an )?(?:gewerbekunden|wiederverkäufer|fachhändler|b2b)\b", re.I)
MAKER = re.compile(r"\bwir sind (?:ein )?hersteller\b|\beigene fabrik\b", re.I)


def review(page, mode, product, facts):
    # A product link is a lead to review, not evidence that this firm carries the product.
    linked = {index for _, label, index in page["links"] if product.search(label)}
    link_text = {page["lines"][i][:400] for i in linked if 0 <= i < len(page["lines"])}
    # The existing literal matcher can also see a German name in a denial or link.
    facts = [f for f in facts if f["kind"] not in {"channel", "role", "product"}
             or (f["quote"] not in link_text and not NON_EVIDENCE.search(f["quote"]))]
    statements = [line[:400] for i, line in enumerate(page["lines"])
                  if i not in linked and not NON_EVIDENCE.search(line)]
    rules = [("product", product), ("territory", TERRITORY), ("manufacturer", MAKER)]
    if mode == "retailer":
        rules.extend([("channel", RETAIL), ("individual", RETAIL), ("wholesale", WHOLESALE), ("exclude", B2B_ONLY)])
    else:
        rules.extend([("role", AGENCY), ("channel", BUYERS)])
    for kind, pattern in rules:
        quote = routes.first(statements, pattern)
        if quote:
            facts.append(routes.fact(kind, quote, page["url"]))
    return facts
