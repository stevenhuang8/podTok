"""OPML subscription-list parsing (the export format of most podcast apps)."""

from urllib.parse import urlsplit, urlunsplit
from xml.etree.ElementTree import ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring

MAX_OPML_BYTES = 1_000_000


class OpmlError(ValueError):
    pass


def parse_opml_feed_urls(data: bytes) -> list[str]:
    """Return the distinct feed URLs (`xmlUrl` of every outline), in document order."""
    if len(data) > MAX_OPML_BYTES:
        raise OpmlError("OPML file is too large")
    try:
        root = fromstring(data)
    except (ParseError, DefusedXmlException) as exc:
        raise OpmlError("OPML file is not valid XML") from exc
    if root.tag.lower() != "opml":
        raise OpmlError("File is not OPML")

    urls: dict[str, None] = {}
    for outline in root.iter("outline"):
        # The attribute is xmlUrl by spec; some apps write xmlurl.
        url = outline.get("xmlUrl") or outline.get("xmlurl")
        if url and url.strip().lower().startswith(("http://", "https://")):
            urls[url.strip()] = None
    return list(urls)


def feed_url_variants(url: str) -> set[str]:
    """Spellings of a feed URL that point at the same feed (scheme, host case, trailing /)."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower()
    path = parts.path.rstrip("/")
    variants = set()
    for scheme in ("http", "https"):
        for p in (path, path + "/"):
            variants.add(urlunsplit((scheme, host, p, parts.query, "")))
    variants.add(url.strip())
    return variants
