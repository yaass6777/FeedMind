"""Pure normalization helpers for RSS/Atom ingestion.

No I/O of any kind: no network requests, no redirects followed, no database.
Every function is deterministic and returns ``None`` for input it cannot use, so
callers have a single "unusable" signal to act on.

Canonical URLs (master specification 6.4): ``canonical_url`` is the identity used
for article deduplication, while ``original_url`` keeps the publisher's URL as
given. Canonicalization must not remove query parameters the publisher needs, so
only a fixed list of tracking parameters is dropped (see ``canonicalize_url``).
"""

from html.parser import HTMLParser
from urllib.parse import unquote_plus, urlsplit

# Tracking parameters removed from canonical URLs. Matching is case-insensitive.
TRACKING_PARAMETER_PREFIXES = ("utm_",)
TRACKING_PARAMETERS = frozenset({"fbclid", "gclid", "dclid", "mc_cid", "mc_eid"})

_SUPPORTED_SCHEMES = {"http": 80, "https": 443}  # scheme -> default port


def is_tracking_parameter(name: str) -> bool:
    """True if the (raw, possibly percent-encoded) parameter name is tracking."""
    decoded = unquote_plus(name).casefold()
    return decoded in TRACKING_PARAMETERS or decoded.startswith(
        TRACKING_PARAMETER_PREFIXES
    )


def _strip_tracking_parameters(query: str) -> str:
    """Drop tracking parameters; keep every other item exactly, in order.

    Items are split on ``&`` only and kept in their original raw (encoded) form;
    values are never decoded or re-encoded. Empty items (``a=1&&b=2`` or a
    trailing ``&``) carry no information and are dropped.
    """
    kept = [
        item
        for item in query.split("&")
        if item and not is_tracking_parameter(item.partition("=")[0])
    ]
    return "&".join(kept)


def canonicalize_url(url: str | None) -> str | None:
    """Return the canonical form of an article URL, or ``None`` if unusable.

    Rules:

    - Surrounding whitespace is ignored. ``None``, empty input, and URLs with
      internal whitespace or control characters are unusable.
    - Only absolute ``http``/``https`` URLs with a hostname are supported;
      anything else (``mailto:``, ``ftp:``, relative URLs, ...) is unusable.
    - URLs containing credentials (``user:pass@host``) are unusable: they are never
      legitimate article links and must not be stored.
    - Scheme and hostname are lower-cased. A default port (80 for http, 443 for
      https) is removed; any other port is kept (as a number). An invalid port
      makes the URL unusable.
    - The path is kept exactly (case, trailing slash, percent-encoding); an empty
      path becomes ``/``, which is equivalent for http(s).
    - Tracking parameters are removed (``utm_*``, ``fbclid``, ``gclid``,
      ``dclid``, ``mc_cid``, ``mc_eid``; names matched case-insensitively). All
      other query parameters are kept unchanged and in their original order,
      including Google News's ``oc``.
    - The fragment is removed.

    Nothing is resolved or rewritten: a Google News redirect URL stays a Google
    News URL.
    """
    if url is None:
        return None
    candidate = url.strip()
    if not candidate or any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in candidate
    ):
        return None

    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError:  # e.g. unbalanced IPv6 brackets or a non-numeric port
        return None

    scheme = parts.scheme.lower()
    host = parts.hostname  # already lower-cased by urlsplit; None if absent
    if scheme not in _SUPPORTED_SCHEMES or not host:
        return None
    if parts.username is not None or parts.password is not None:
        return None

    netloc = f"[{host}]" if ":" in host else host  # re-bracket IPv6 literals
    if port is not None and port != _SUPPORTED_SCHEMES[scheme]:
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    query = _strip_tracking_parameters(parts.query)
    return f"{scheme}://{netloc}{path}" + (f"?{query}" if query else "")


# Elements whose text content is never visible prose.
_IGNORED_ELEMENTS = frozenset({"script", "style", "template", "noscript"})
# Elements that separate words visually; replaced by a space so text does not
# run together ("<p>a</p><p>b</p>" becomes "a b", not "ab").
_BREAKING_ELEMENTS = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
        "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
        "header", "hr", "img", "li", "main", "nav", "ol", "p", "pre", "section",
        "table", "td", "th", "tr", "ul",
    }
)  # fmt: skip


class _TextExtractor(HTMLParser):
    """Collects visible text; entities are decoded by ``convert_charrefs``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in _IGNORED_ELEMENTS:
            self._ignored_depth += 1
        elif tag in _BREAKING_ELEMENTS:
            self.chunks.append(" ")

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        if tag in _BREAKING_ELEMENTS:
            self.chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _IGNORED_ELEMENTS:
            self._ignored_depth = max(0, self._ignored_depth - 1)
        elif tag in _BREAKING_ELEMENTS:
            self.chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self.chunks.append(data)


def clean_text(value: str | None) -> str | None:
    """Plain text from feed-provided text that may contain HTML.

    Markup is removed (``script``/``style``-like elements with their contents),
    HTML entities are decoded once, and all whitespace (including newlines and
    non-breaking spaces) is collapsed to single spaces and trimmed. ``None``, and
    input that is empty once cleaned, return ``None``.

    Entity-escaped markup such as ``&lt;b&gt;`` is decoded to the literal text
    ``<b>``; it was text in the feed, so it stays text and is not stripped again.
    """
    if value is None:
        return None
    extractor = _TextExtractor()
    extractor.feed(value)
    extractor.close()
    text = " ".join("".join(extractor.chunks).split())
    return text or None
