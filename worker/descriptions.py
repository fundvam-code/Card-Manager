"""Find a description that can be traced to a catalogue or a public library."""

import html
import re
import time
from urllib.error import URLError
from urllib.parse import urlencode

if __package__:
    from .pricing import normalized
else:
    from pricing import normalized

OPEN_LIBRARY = "https://openlibrary.org"
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def library_description(json_request, fields):
    isbn = re.sub(r"[^0-9X]", "", (fields.get("isbn") or "").upper())
    title = normalized(fields.get("title") or "")
    author = normalized(fields.get("author") or "")
    if not title:
        return None
    try:
        if re.fullmatch(r"(?:97[89]\d{10}|\d{9}[\dX])", isbn):
            edition = json_request(f"{OPEN_LIBRARY}/isbn/{isbn}.json", timeout=10)
            if normalized(edition.get("title", "")) != title:
                return None
            prefix = edition.get("key") or f"/isbn/{isbn}"
            if not re.fullmatch(r"(?:/books/OL\d+M|/isbn/[0-9X]+)", prefix):
                return None
            if result := _library_reference(edition, prefix):
                return result
            keys = [item.get("key", "") for item in edition.get("works", [])]
        elif author:
            params = urlencode({
                "title": fields["title"], "author": fields["author"],
                "fields": "key,title,author_name", "limit": 8,
            })
            search = json_request(f"{OPEN_LIBRARY}/search.json?{params}", timeout=10)
            keys = [
                item.get("key", "")
                for item in search.get("docs", [])
                if normalized(item.get("title", "")) == title
                and author in [normalized(name) for name in item.get("author_name", [])]
            ]
        else:
            return None
        keys = {key for key in keys if re.fullmatch(r"/works/OL\d+W", key)}
        if len(keys) != 1:
            return None
        key = keys.pop()
        time.sleep(1)  # The public API's anonymous request rate is one request per second.
        return _library_reference(json_request(f"{OPEN_LIBRARY}{key}.json", timeout=10), key)
    except (URLError, OSError, TypeError, ValueError, AttributeError):
        return None


def _library_reference(record, key):
    description = record.get("description")
    if isinstance(description, dict):
        description = description.get("value")
    if not isinstance(description, str):
        return None
    text = html.unescape(re.sub(r"<[^>]+>", " ", description)).strip()
    if len(text.split()) < 8:
        return None
    return {"text": text[:2400], "source": {"source": "Open Library", "url": OPEN_LIBRARY + key}}


def excerpt_options(text):
    pieces = SENTENCE_SPLIT.split(text.strip())
    return [part.strip()[:1000] for part in pieces if len(part.split()) >= 6][:8]


def select_excerpt(options, index):
    if not options:
        return None
    chosen = options[index] if type(index) is int and 0 <= index < len(options) else options[0]
    words = chosen.split()
    return (" ".join(words[:25]) + ("…" if len(words) > 25 else ""))[:700]
