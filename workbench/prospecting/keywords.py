"""Local search phrases for ribbon buyers. Never interpolate company notes, names or URLs."""
import re
import unicodedata


LANGUAGES = ("英语","德语","法语","西班牙语")
MARKETS = (
    (0, "美国|美國|美国市场|us|usa|united states", "United States"),
    (0, "英国|英國|uk|gb|united kingdom", "United Kingdom"),
    (0, "加拿大|ca|canada", "Canada"),
    (1, "德国|德國|de|germany|deutschland", "Deutschland"),
    (1, "奥地利|at|austria|österreich", "Österreich"),
    (2, "法国|法國|fr|france", "France"),
    (3, "西班牙|es|spain|españa", "España"),
    (3, "墨西哥|mx|mexico|méxico", "México"),
)
ENGLISH_COUNTRY = {"Deutschland":"Germany","Österreich":"Austria","España":"Spain","México":"Mexico"}
MERCHANT = ("retail store","Einzelhandel","magasin","tienda")
AGENCY = ("sales representative","Handelsvertretung","agent commercial","agente comercial")
PRODUCTS = (
    (r"缎带|缎面|緞帶|\bsatin\b|satinband|cinta de raso", ("satin ribbon","Satinband","ruban de satin","cinta de raso")),
    (r"雪纱|欧根纱|柯根纱|\borganza\b|organzaband", ("organza ribbon","Organzaband","ruban organza","cinta de organza")),
    (r"丝绒|天鹅绒|\bvelvet\b|samtband|velours|terciopelo", ("velvet ribbon","Samtband","ruban de velours","cinta de terciopelo")),
    (r"罗纹带|螺纹带|\bgrosgrain\b|ripsband|gros[- ]grain", ("grosgrain ribbon","Ripsband","ruban gros-grain","cinta de grosgrain")),
    (r"铁丝边|金属丝边|\bwired\b|drahtkante", ("wired ribbon","Band mit Drahtkante","ruban à bord armé","cinta con alambre")),
    (r"蝴蝶结|蝴蝶結|\bgift bows?\b|geschenkschleife", ("gift bows","Geschenkschleifen","nœuds cadeaux","lazos de regalo")),
)
GENERIC = ("gift ribbon","Geschenkband","ruban cadeau","cinta de regalo")
PRODUCT_NOUN = re.compile(
    r"(?:丝绒|天鹅绒|雪纱|欧根纱|柯根纱|铁丝边|金属丝边|缎面)带|"
    r"彩[带帶]|丝带|织带|缎带|緞帶|[罗螺]纹带|蝴蝶[结結]|"
    r"\b(?:ribbons?|gift bows?|rubans?|cintas?|geschenkschleifen?|"
    r"(?:geschenk|satin|organza|samt|rips)band|band mit drahtkante)\b"
)


def product_names(product):
    product = unicodedata.normalize("NFKC",product).casefold()
    product = re.sub(r"\b(geschenk|satin|organza|samt|rips)bänder\b", r"\1band", product)
    words = {}
    for part in re.split(r"[、,;/]+|\band\b", product):
        # A material alone is shorthand. "Velvet sofas" does not mean "velvet ribbon".
        part = part.strip()
        match = re.search if PRODUCT_NOUN.search(part) else re.fullmatch
        matches = [
            names for pattern, names in PRODUCTS
            if match(pattern, part) or any(part == name.casefold() for name in names)
        ]
        if not matches and re.search(r"彩带|丝带|织带|彩帶|\bribbons?\b|geschenkband|ruban cadeau|cinta de regalo", part):
            matches = [GENERIC]
        words.update(dict.fromkeys(matches))
    return tuple(words)


def market_name(market):
    key = unicodedata.normalize("NFKC",market).strip().casefold()
    return next(((lang,name) for lang,keys,name in MARKETS if key in keys.split("|")), (None,""))


def suggestions(product, market, mode):
    words = product_names(product)
    if not words:
        return []
    local, country = market_name(market)
    target = AGENCY if mode=="intermediary" else MERCHANT
    rows = []
    for i in range(len(LANGUAGES)) if local is None else dict.fromkeys([local,0]):
        place = country if i else ENGLISH_COUNTRY.get(country,country)
        for terms in words:
            rows.append({"language":LANGUAGES[i],"phrase":" ".join(filter(None,[terms[i],target[i],place]))})
    return rows
