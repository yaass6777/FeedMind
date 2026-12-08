"""Parse RSS/Atom feed content into normalized article entries.

Pure parsing: the content is passed in as bytes (or text), never a URL, so
feedparser performs no network or file access. No database, no I/O.

Each feed entry becomes either a ``ParsedEntry`` (ready to store) or a
``SkippedEntry`` (with a stable reason), in feed order. A malformed feed never
raises: whatever feedparser can recover is returned and the problem is reported
in ``ParseResult.error``.
"""

import io
import xml.sax
from dataclasses import dataclass
from datetime import UTC, datetime
from time import struct_time
from typing import Any

import feedparser

from app.ingestion.normalize import canonicalize_url, clean_text

# Approved limits: description policy and articles.author VARCHAR(255).
DESCRIPTION_MAX_LENGTH = 1000
AUTHOR_MAX_LENGTH = 255
_ELLIPSIS = "…"
_ERROR_MAX_LENGTH = 200

# What feedparser or its XML/codec layers could still raise for hostile or
# broken input (it normally reports problems through ``bozo`` instead).
# RecursionError (a RuntimeError) covers pathologically deep nesting;
# UnicodeError and codec LookupError cover encoding problems.
_PARSER_ERRORS = (
    ValueError,
    TypeError,
    LookupError,
    AttributeError,
    RuntimeError,
    xml.sax.SAXException,
)

# Maximum UTF-8 size of ``canonical_url`` and ``external_guid``, the two values
# in PostgreSQL btree indexes (``uq_articles_canonical_url`` and
# ``uq_article_sources_source_id_external_guid``). An index row over ~2704 bytes
# is rejected by the database; 2048 leaves a wide safety margin.
MAX_INDEXED_VALUE_BYTES = 2048

# Stable skip reasons, listed in the order the checks run.
MISSING_TITLE = "missing_title"
MISSING_URL = "missing_url"
UNUSABLE_URL = "unusable_url"  # also covers control characters (incl. NUL) in the URL
URL_TOO_LONG = "url_too_long"  # canonical_url over MAX_INDEXED_VALUE_BYTES
INVALID_CHARACTERS = "invalid_characters"  # NUL in title, description, author or guid
GUID_TOO_LONG = "guid_too_long"  # external_guid over MAX_INDEXED_VALUE_BYTES


@dataclass(frozen=True, slots=True)
class ParsedEntry:
    """A valid feed entry, normalized and ready to be stored as an article."""

    title: str
    original_url: str  # the entry link as given (surrounding whitespace removed)
    canonical_url: str  # ``canonicalize_url(original_url)``
    description: str | None  # plain text, at most DESCRIPTION_MAX_LENGTH chars
    author: str | None  # plain text, at most AUTHOR_MAX_LENGTH chars
    published_at: datetime | None  # timezone-aware UTC
    external_guid: str | None  # RSS <guid> / Atom <id>, verbatim (trimmed)


@dataclass(frozen=True, slots=True)
class SkippedEntry:
    """An entry that cannot be stored. ``index`` is its position in the feed."""

    index: int
    # MISSING_TITLE, MISSING_URL, UNUSABLE_URL, URL_TOO_LONG, INVALID_CHARACTERS
    # or GUID_TOO_LONG
    reason: str


@dataclass(frozen=True, slots=True)
class ParseResult:
    entries: tuple[ParsedEntry, ...]
    skipped: tuple[SkippedEntry, ...]
    # True when feedparser reported a problem (e.g. invalid XML, wrong declared
    # encoding). Entries recovered from such a feed are still returned.
    is_malformed: bool
    error: str | None  # short description of the problem, if any
    # feedparser's documented ``version``: the recognised feed format (such as
    # "rss20", "atom10" or "rss10"), or None when the document is not RSS/Atom.
    # It is set for empty and for damaged feeds too.
    feed_format: str | None = None

    @property
    def is_feed(self) -> bool:
        """True if the document was recognised as RSS or Atom."""
        return self.feed_format is not None

    @property
    def total_entries(self) -> int:
        """Entries found in the feed, valid or not."""
        return len(self.entries) + len(self.skipped)


def _collapse_whitespace(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    return text or None


def _text_field(entry: Any, field: str) -> str | None:
    """Plain text of a feedparser text construct (title, summary, ...).

    feedparser has already decoded entities in ``text/plain`` values, so those
    only get whitespace normalized (a literal ``a<b`` must stay). Anything else
    (``text/html``, ``application/xhtml+xml``) is cleaned with ``clean_text``.
    """
    value = entry.get(field)
    if not isinstance(value, str):
        return None
    detail = entry.get(f"{field}_detail") or {}
    if detail.get("type") == "text/plain":
        return _collapse_whitespace(value)
    return clean_text(value)


def _truncate(text: str | None, max_length: int) -> str | None:
    """Shorten to at most ``max_length`` characters, ending in an ellipsis.

    Cuts at the last space when one falls in the final fifth of the allowed
    length, so a word is not split; otherwise cuts hard.
    """
    if text is None or len(text) <= max_length:
        return text
    limit = max_length - len(_ELLIPSIS)
    cut = text[:limit]
    space = cut.rfind(" ")
    if space >= limit * 4 // 5:
        cut = cut[:space]
    return cut.rstrip() + _ELLIPSIS


def _entry_url(entry: Any) -> str | None:
    """The entry link, if the feed supplies one.

    feedparser sets ``link`` from the entry's link element, or from an RSS
    ``<guid>`` only when the guid is a permalink (``isPermaLink`` absent or
    ``"true"``, per RSS 2.0). A ``<guid isPermaLink="false">`` is never a link.
    """
    link = entry.get("link")
    if not isinstance(link, str):
        return None
    return link.strip() or None


def _description(entry: Any) -> str | None:
    """The explicitly supplied RSS ``<description>`` or Atom ``<summary>`` only.

    FeedMind stores metadata and descriptions, never article bodies. When a feed
    has no description/summary, feedparser fills ``summary`` from RSS
    ``content:encoded`` or Atom ``<content>``; that value has no
    ``summary_detail``, whereas a genuine description or summary always does. So
    a missing ``summary_detail`` means "not supplied" and the result is ``None``.
    """
    if not isinstance(dict.get(entry, "summary_detail"), dict):
        return None
    return _truncate(_text_field(entry, "summary"), DESCRIPTION_MAX_LENGTH)


def _author(entry: Any) -> str | None:
    """Author(s), cleaned and joined with ", ".

    An author's cleaned name is used; if it has no name, its cleaned email address
    is used instead. Duplicates are dropped (order kept) and the result is limited
    to AUTHOR_MAX_LENGTH characters.
    """
    authors = []
    for author in entry.get("authors") or []:
        if not isinstance(author, dict):
            continue
        value = clean_text(author.get("name")) or clean_text(author.get("email"))
        if value:
            authors.append(value)
    if not authors:
        return None
    return _truncate(", ".join(dict.fromkeys(authors)), AUTHOR_MAX_LENGTH)


def _utc_datetime(value: Any) -> datetime | None:
    """Convert feedparser's parsed date (a UTC ``struct_time``) to an aware UTC
    datetime, or ``None`` if absent or out of range."""
    if not isinstance(value, struct_time):
        return None
    try:
        return datetime(*value[:6], tzinfo=UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def _published_at(entry: Any) -> datetime | None:
    """The publication date; Atom's ``updated`` is used when ``published`` is
    missing. Unparseable dates give ``None``: no date is ever invented.

    ``dict.get`` reads the values feedparser actually stored. FeedParserDict's own
    lookup would silently map a missing ``updated_parsed`` to ``published_parsed``
    (a deprecated compatibility fallback that also emits a warning).
    """
    return _utc_datetime(dict.get(entry, "published_parsed")) or _utc_datetime(
        dict.get(entry, "updated_parsed")
    )


def _external_guid(entry: Any) -> str | None:
    """RSS ``<guid>`` or Atom ``<id>`` as a trimmed string (not treated as a URL)."""
    guid = entry.get("id")
    if not isinstance(guid, str):
        return None
    return guid.strip() or None


def _utf8_length(value: str) -> int:
    return len(value.encode("utf-8"))


def _has_nul(*values: str | None) -> bool:
    return any(value is not None and "\x00" in value for value in values)


def _parse_entry(entry: Any, index: int) -> ParsedEntry | SkippedEntry:
    """Validate one entry. Checks run in a fixed order and the first failure
    decides the skip reason: title, link, usable URL, URL length, NUL characters,
    GUID length. Values are checked exactly as they would be stored (after
    cleaning and truncation); an invalid value is never altered or stripped."""
    title = _text_field(entry, "title")
    if title is None:
        return SkippedEntry(index=index, reason=MISSING_TITLE)
    original_url = _entry_url(entry)
    if original_url is None:
        return SkippedEntry(index=index, reason=MISSING_URL)
    canonical_url = canonicalize_url(original_url)
    if canonical_url is None:
        return SkippedEntry(index=index, reason=UNUSABLE_URL)
    if _utf8_length(canonical_url) > MAX_INDEXED_VALUE_BYTES:
        return SkippedEntry(index=index, reason=URL_TOO_LONG)
    description = _description(entry)
    author = _author(entry)
    external_guid = _external_guid(entry)
    if _has_nul(title, description, author, external_guid):
        return SkippedEntry(index=index, reason=INVALID_CHARACTERS)
    if external_guid is not None and _utf8_length(external_guid) > (
        MAX_INDEXED_VALUE_BYTES
    ):
        return SkippedEntry(index=index, reason=GUID_TOO_LONG)
    return ParsedEntry(
        title=title,
        original_url=original_url,
        canonical_url=canonical_url,
        description=description,
        author=author,
        published_at=_published_at(entry),
        external_guid=external_guid,
    )


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"[:_ERROR_MAX_LENGTH]


def parse_feed(content: bytes | str, *, content_type: str | None = None) -> ParseResult:
    """Parse RSS/Atom ``content`` into normalized entries, in feed order.

    ``content`` is the response body; ``content_type`` (the HTTP Content-Type
    header, if known) helps feedparser pick the character encoding. Text input is
    encoded as UTF-8. The content is wrapped in a stream so feedparser can never
    interpret it as a URL or file path to open.

    Never raises for bad content: unparseable input gives an empty result with
    ``is_malformed`` set and a short ``error``.
    """
    data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    headers = {"content-type": content_type} if content_type else None
    try:
        parsed = feedparser.parse(
            io.BytesIO(data),
            response_headers=headers,
            sanitize_html=True,
            resolve_relative_uris=True,
        )
    except _PARSER_ERRORS as error:  # defensive: feedparser normally uses bozo
        return ParseResult(
            entries=(), skipped=(), is_malformed=True, error=_describe(error)
        )

    entries: list[ParsedEntry] = []
    skipped: list[SkippedEntry] = []
    for index, entry in enumerate(parsed.get("entries") or []):
        outcome = _parse_entry(entry, index)
        if isinstance(outcome, ParsedEntry):
            entries.append(outcome)
        else:
            skipped.append(outcome)

    bozo_exception = parsed.get("bozo_exception") if parsed.get("bozo") else None
    return ParseResult(
        entries=tuple(entries),
        skipped=tuple(skipped),
        is_malformed=bool(parsed.get("bozo")),
        error=_describe(bozo_exception) if bozo_exception is not None else None,
        feed_format=parsed.get("version") or None,
    )
