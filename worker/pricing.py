"""Research price evidence from Yandex Search API using book metadata only."""

import base64
import re
import unicodedata
from datetime import date
from urllib.error import URLError
from urllib.parse import urlsplit, urlunsplit
from xml.etree import ElementTree

SEARCH_URL = "https://searchapi.api.cloud.yandex.net/v2/web/search"
SOURCES = {
    False: (("chitai-gorod.ru", "Читай-город"), ("labirint.ru", "Лабиринт")),
    True: (("alib.ru", "Alib"), ("libex.ru", "Libex")),
}
PRICE = re.compile(
    r"(?<![\d.,])(?P<amount>(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d{1,8})(?:[.,]\d{1,2})?)"
    r"\s*(?:₽|руб\b\.?)", re.I,
)
DIGITAL = re.compile(r"электронная книга|аудиокнига|цифровая версия", re.I)


def normalized(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")))


def _same_edition(fields, headline, evidence):
    title = normalized(fields.get("title") or "")
    isbn = re.sub(r"[^\dX]", "", (fields.get("isbn") or "").upper())
    compact = re.sub(r"[\s\-]", "", evidence.upper())
    if len(isbn) in (10, 13) and re.search(rf"(?<![0-9X]){re.escape(isbn)}(?![0-9X])", compact):
        return not title or f" {title} " in f" {normalized(evidence)} "
    author = normalized(fields.get("author") or "")
    surnames = [part for part in author.split() if len(part) >= 4]
    if not title or not surnames or f" {title} " not in f" {normalized(headline)} ":
        return False
    words = set(normalized(evidence).split())
    if not any(part in words for part in surnames):
        return False
    year = fields.get("year")
    publisher = normalized(fields.get("publisher") or "")
    return bool(
        (year or publisher)
        and (not year or str(year) in words)
        and (not publisher or f" {publisher} " in f" {normalized(evidence)} ")
    )


def _single_price(text):
    prices = set()
    for match in PRICE.finditer(text):
        if re.search(r"\b(?:от|до)\s*$", text[max(0, match.start() - 5):match.start()], re.I):
            continue
        amount = "".join(re.findall(r"[\d.,]+", match.group("amount"))).replace(",", ".")
        price = round(float(amount))
        if 1 <= price <= 10_000_000:
            prices.add(price)
    return prices.pop() if len(prices) == 1 else None


def extract_references(raw_xml, fields, domain, name, condition):
    root = ElementTree.fromstring(raw_xml)
    error = root.find(".//error")
    if error is not None and error.get("code") not in {"15", "32"}:
        raise ValueError("Search returned an XML error")
    matches = {}
    reference = None
    for item in root.iter("doc"):
        headline_node = item.find("title")
        headline = " ".join(headline_node.itertext()) if headline_node is not None else ""
        parts = [" ".join(child.itertext()) for child in item
                 if child.tag in {"passages", "headline", "snippet", "description"}]
        details = " ".join(parts)
        url = urlsplit(item.findtext("url", "").strip())
        host = url.hostname or ""
        belongs_to_source = host == domain or host.endswith("." + domain)
        if (
            url.scheme != "https" or not belongs_to_source or url.username or url.password
            or url.path in {"", "/"} or DIGITAL.search(headline)
            or not _same_edition(fields, headline, f"{headline} {details}")
        ):
            continue
        link = urlunsplit((url.scheme, url.netloc, url.path, "", ""))
        if len(link) > 1000:
            continue
        if reference is None:
            snippets = [" ".join(p.itertext()) for p in item.findall(".//passage")] + parts
            for snippet in snippets:
                annotation = re.search(r"\b(?:аннотация|описание книги)\s*[:—]\s*(.+)", snippet, re.I | re.S)
                if annotation:
                    text = re.split(r"\b(?:доставка|купить|отзывы)\b|…", annotation.group(1), maxsplit=1, flags=re.I)[0].strip()
                    if len(text.split()) >= 8:
                        reference = {"text": text[:2400], "source": {"source": name, "url": link}}
                        break
        if condition is None:
            continue
        if condition == "used" and re.search(r"\b(?:новая|новое)\s+(?:книга|издание)\b", details, re.I):
            continue
        price = _single_price(details)
        if price is not None:
            matches.setdefault(link, {"source": name, "url": link, "price_rub": price, "condition": condition})
    return list(matches.values()), reference


def search_listings(json_request, api_key, folder, fields, has_damage):
    if not api_key or not folder:
        return {"status": "disabled"}, None
    if not fields.get("title") or not (fields.get("isbn") or fields.get("author")):
        return {"status": "not_found", "checked_on": date.today().isoformat()}, None
    condition = None if has_damage is None else ("used" if has_damage else "new")
    result = {"status": "not_found", "checked_on": date.today().isoformat(), "offers": []}
    succeeded = False
    reference = None
    for domain, source in SOURCES[has_damage is True]:
        title = normalized(fields["title"])
        author = normalized(fields.get("author") or "")
        isbn = re.sub(r"[^\dX]", "", (fields.get("isbn") or "").upper())
        query = f'"{title[:180]}" {isbn or author[:90]} цена купить site:{domain}'
        payload = {
            "query": {"searchType": "SEARCH_TYPE_RU", "queryText": query, "fixTypoMode": "FIX_TYPO_MODE_OFF"},
            "groupSpec": {"groupsOnPage": "8", "docsInGroup": "1"},
            "maxPassages": "3", "region": "225", "l10N": "LOCALIZATION_RU",
            "folderId": folder, "responseFormat": "FORMAT_XML",
        }
        try:
            response = json_request(SEARCH_URL, headers={"Authorization": "Api-Key " + api_key}, body=payload, timeout=16)
            data = base64.b64decode(response["rawData"], validate=True)
            offers, description = extract_references(data, fields, domain, source, condition)
            result["offers"].extend(offers[:4])
            reference = reference or description
            succeeded = True
        except (URLError, OSError, KeyError, TypeError, ValueError, ElementTree.ParseError):
            print(f"Price search unavailable: {source}.", flush=True)
    if result["offers"]:
        result["status"] = "found"
    elif not succeeded:
        result["status"] = "unavailable"
    return result, reference
