"""Unit tests for the RSS/Atom parser (no network, no database).

Feeds come from local fixtures in tests/fixtures/feeds/ or inline strings.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.ingestion import parser
from app.ingestion.parser import (
    AUTHOR_MAX_LENGTH,
    DESCRIPTION_MAX_LENGTH,
    GUID_TOO_LONG,
    INVALID_CHARACTERS,
    MAX_INDEXED_VALUE_BYTES,
    MISSING_TITLE,
    MISSING_URL,
    UNUSABLE_URL,
    URL_TOO_LONG,
    ParsedEntry,
    ParseResult,
    SkippedEntry,
    parse_feed,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "feeds"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def rss(*items: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"'
        ' xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        "<channel><title>T</title><link>https://ex.com/</link>"
        + "".join(f"<item>{item}</item>" for item in items)
        + "</channel></rss>"
    )


def atom(*entries: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom"><title>A</title>'
        "<id>urn:feed</id><updated>2026-11-10T00:00:00Z</updated>"
        + "".join(f"<entry>{entry}</entry>" for entry in entries)
        + "</feed>"
    )


def only_entry(content: str | bytes) -> ParsedEntry:
    result = parse_feed(content)
    assert result.skipped == ()
    (entry,) = result.entries
    return entry


# --- Valid RSS ----------------------------------------------------------------------------


def test_valid_rss_feed_is_fully_normalized() -> None:
    result = parse_feed(fixture("rss_valid.xml"), content_type="application/rss+xml")

    assert isinstance(result, ParseResult)
    assert (result.is_malformed, result.error, result.skipped) == (False, None, ())
    assert result.total_entries == 3
    first, second, third = result.entries
    assert first == ParsedEntry(
        title="First story: chips & batteries",
        original_url="https://news.example.com/2026/11/first-story?utm_source=rss&id=101",
        canonical_url="https://news.example.com/2026/11/first-story?id=101",
        description="A short summary of the first story.",
        author="Asha Rao",
        published_at=datetime(2026, 11, 10, 4, 30, tzinfo=UTC),
        external_guid="example-guid-101",
    )
    assert second.author == "News Desk"  # name from "email (name)"; email dropped
    assert second.external_guid == "https://news.example.com/?p=102"
    assert second.original_url == "https://news.example.com/2026/11/second-story"
    assert second.published_at == datetime(2026, 11, 9, 23, 15, 30, tzinfo=UTC)
    assert third.canonical_url == "https://news.example.com/2026/11/third-story"
    assert third.original_url.endswith("#comments")  # original kept as given
    assert third.description is None and third.author is None


# --- Valid Atom ------------------------------------------------------------------------------


def test_valid_atom_feed_is_fully_normalized() -> None:
    result = parse_feed(fixture("atom_valid.xml"), content_type="application/atom+xml")

    assert (result.is_malformed, result.skipped) == (False, ())
    first, second = result.entries
    assert first == ParsedEntry(
        title="Telescope spots a distant galaxy",
        original_url="https://blog.example.org/posts/telescope",  # rel=alternate
        canonical_url="https://blog.example.org/posts/telescope",
        description="Astronomers report a new finding.",
        author="Dr. Mei Lin, Omar Haddad",
        published_at=datetime(2026, 11, 10, 7, 30, tzinfo=UTC),  # <published>
        external_guid="tag:blog.example.org,2026:post-1",
    )
    assert second.published_at == datetime(2026, 11, 9, 23, 45, tzinfo=UTC)  # <updated>
    assert second.description == "Plain summary text."


# --- Order -----------------------------------------------------------------------------------


def test_multiple_entries_keep_feed_order() -> None:
    items = [
        f"<title>Story {n}</title><link>https://ex.com/{n}</link>" for n in range(12)
    ]

    result = parse_feed(rss(*items))

    assert [entry.title for entry in result.entries] == [
        f"Story {n}" for n in range(12)
    ]
    assert [entry.canonical_url for entry in result.entries] == [
        f"https://ex.com/{n}" for n in range(12)
    ]


def test_skipped_entries_report_their_feed_position() -> None:
    result = parse_feed(
        rss(
            "<title>ok 0</title><link>https://ex.com/0</link>",
            "<link>https://ex.com/1</link>",
            "<title>ok 2</title><link>https://ex.com/2</link>",
            "<title>no link 3</title>",
        )
    )

    assert [e.title for e in result.entries] == ["ok 0", "ok 2"]
    assert result.skipped == (
        SkippedEntry(index=1, reason=MISSING_TITLE),
        SkippedEntry(index=3, reason=MISSING_URL),
    )


# --- Titles ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title_xml",
    [
        "",  # element absent
        "<title></title>",
        "<title>   </title>",
        "<title>&lt;b&gt;&lt;/b&gt;</title>",  # markup only, no text
    ],
)
def test_missing_or_empty_title_is_skipped(title_xml: str) -> None:
    result = parse_feed(rss(f"{title_xml}<link>https://ex.com/a</link>"))

    assert result.entries == ()
    assert result.skipped == (SkippedEntry(index=0, reason=MISSING_TITLE),)


def test_title_html_and_whitespace_are_cleaned() -> None:
    entry = only_entry(
        atom(
            '<title type="html">  &lt;b&gt;Big&lt;/b&gt;\n   news  </title>'
            '<link href="https://ex.com/a"/><id>x</id>'
        )
    )

    assert entry.title == "Big news"


def test_plain_text_title_keeps_literal_angle_brackets() -> None:
    entry = only_entry(
        rss("<title>Why a&lt;b and   b&gt;c</title><link>https://ex.com/a</link>")
    )

    assert entry.title == "Why a<b and b>c"


# --- URLs ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "item",
    [
        "<title>No link</title>",
        "<title>Empty link</title><link></link>",
        "<title>Blank link</title><link>   </link>",
        '<title>Non-permalink guid</title><guid isPermaLink="false">abc-123</guid>',
    ],
)
def test_missing_link_is_skipped(item: str) -> None:
    result = parse_feed(rss(item))

    assert result.skipped == (SkippedEntry(index=0, reason=MISSING_URL),)


@pytest.mark.parametrize(
    "link",
    [
        "mailto:editor@ex.com",
        "ftp://ex.com/file",
        "javascript:alert(1)",
        "https://user:pw@ex.com/a",
        "https://ex.com:abc/a",
        "not a url",
    ],
)
def test_unusable_link_is_skipped(link: str) -> None:
    result = parse_feed(rss(f"<title>Bad</title><link>{link}</link>"))

    assert result.skipped == (SkippedEntry(index=0, reason=UNUSABLE_URL),)


def test_relative_atom_link_without_base_is_unusable() -> None:
    result = parse_feed(
        atom('<title>Rel</title><link href="/relative/path"/><id>x</id>')
    )

    assert result.skipped == (SkippedEntry(index=0, reason=UNUSABLE_URL),)


@pytest.mark.parametrize("guid_attr", ["", ' isPermaLink="true"'])
def test_permalink_guid_is_used_as_the_link_when_no_link_element(
    guid_attr: str,
) -> None:
    entry = only_entry(
        rss(f"<title>G</title><guid{guid_attr}>https://ex.com/post/9</guid>")
    )

    assert entry.original_url == "https://ex.com/post/9"
    assert entry.external_guid == "https://ex.com/post/9"


def test_original_and_canonical_urls_are_kept_separately() -> None:
    entry = only_entry(
        rss("<title>U</title><link>  HTTPS://Ex.COM:443/a?fbclid=1&amp;x=2#top </link>")
    )

    assert entry.original_url == "HTTPS://Ex.COM:443/a?fbclid=1&x=2#top"
    assert entry.canonical_url == "https://ex.com/a?x=2"


# --- Descriptions ----------------------------------------------------------------------------


def test_missing_description_is_none() -> None:
    entry = only_entry(rss("<title>T</title><link>https://ex.com/a</link>"))

    assert entry.description is None


def test_html_description_is_cleaned() -> None:
    entry = only_entry(
        rss(
            "<title>T</title><link>https://ex.com/a</link>"
            "<description>&lt;div&gt;&lt;p&gt;Line one&lt;/p&gt;&lt;p&gt;Line&amp;nbsp;two"
            " &amp;amp; more&lt;/p&gt;&lt;script&gt;bad()&lt;/script&gt;&lt;/div&gt;</description>"
        )
    )

    assert entry.description == "Line one Line two & more"


def test_atom_summary_is_the_description() -> None:
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            '<summary type="html">&lt;p&gt;Atom &lt;i&gt;summary&lt;/i&gt;&lt;/p&gt;</summary>'
        )
    )

    assert entry.description == "Atom summary"


def test_rss_body_content_is_never_used_as_the_description() -> None:
    """feedparser fills ``summary`` from content:encoded when there is no
    <description>; FeedMind must not store article bodies, so that is ignored."""
    with_both = only_entry(
        rss(
            "<title>T</title><link>https://ex.com/a</link>"
            "<description>Short</description>"
            "<content:encoded>&lt;p&gt;Long body&lt;/p&gt;</content:encoded>"
        )
    )
    content_only = only_entry(
        rss(
            "<title>T</title><link>https://ex.com/b</link>"
            "<content:encoded>&lt;p&gt;Long body&lt;/p&gt;</content:encoded>"
        )
    )
    empty_description = only_entry(
        rss(
            "<title>T</title><link>https://ex.com/c</link><description></description>"
            "<content:encoded>Long body</content:encoded>"
        )
    )

    assert with_both.description == "Short"  # the explicit description wins
    assert content_only.description is None
    assert empty_description.description is None  # empty explicit, no body fallback


def test_atom_content_is_never_used_as_the_description() -> None:
    content_only = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>a</id>'
            '<content type="html">&lt;p&gt;Full article body&lt;/p&gt;</content>'
        )
    )
    with_both = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/b"/><id>b</id>'
            "<summary>The summary</summary><content>Full article body</content>"
        )
    )
    summary_only = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/c"/><id>c</id>'
            "<summary>The summary</summary>"
        )
    )

    assert content_only.description is None
    assert with_both.description == "The summary"
    assert summary_only.description == "The summary"


def test_no_stored_description_contains_body_text() -> None:
    result = parse_feed(
        rss(
            "<title>T</title><link>https://ex.com/a</link>"
            "<content:encoded>SECRET-BODY-TEXT</content:encoded>"
        )
    )

    assert all(
        e.description is None or "SECRET-BODY-TEXT" not in e.description
        for e in result.entries
    )


def test_description_is_truncated_to_1000_characters() -> None:
    long_text = " ".join(f"word{n:04d}" for n in range(400))  # 3,599 characters

    entry = only_entry(
        rss(
            f"<title>T</title><link>https://ex.com/a</link><description>{long_text}</description>"
        )
    )

    assert DESCRIPTION_MAX_LENGTH == 1000
    assert len(entry.description) <= 1000
    assert entry.description.endswith("…")
    assert long_text.startswith(entry.description.removesuffix("…"))
    assert not entry.description.removesuffix("…").endswith(" ")
    # Cut on a word boundary: the last kept word is complete.
    assert entry.description.removesuffix("…").split()[-1] in long_text.split()


def test_description_of_exactly_1000_characters_is_not_truncated() -> None:
    text = "x" * 1000

    entry = only_entry(
        rss(
            f"<title>T</title><link>https://ex.com/a</link><description>{text}</description>"
        )
    )

    assert entry.description == text


def test_truncation_without_spaces_cuts_hard() -> None:
    entry = only_entry(
        rss(
            f"<title>T</title><link>https://ex.com/a</link><description>{'y' * 5000}</description>"
        )
    )

    assert entry.description == "y" * 999 + "…"


# --- Authors ----------------------------------------------------------------------------------


def test_missing_author_is_none() -> None:
    entry = only_entry(rss("<title>T</title><link>https://ex.com/a</link>"))

    assert entry.author is None


def test_email_is_used_when_the_author_has_no_name() -> None:
    rss_entry = only_entry(
        rss(
            "<title>T</title><link>https://ex.com/a</link><author>someone@ex.com</author>"
        )
    )
    atom_entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            "<author><email>  Writer@Ex.com </email></author>"
        )
    )

    assert rss_entry.author == "someone@ex.com"
    assert atom_entry.author == "Writer@Ex.com"  # cleaned, case preserved


def test_name_is_preferred_over_email() -> None:
    entry = only_entry(
        rss(
            "<title>T</title><link>https://ex.com/a</link>"
            "<author>jane@ex.com (Jane Doe)</author>"
        )
    )

    assert entry.author == "Jane Doe"


def test_author_with_neither_name_nor_email_is_none() -> None:
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            "<author><name>  </name><email></email></author>"
        )
    )

    assert entry.author is None


def test_author_html_and_whitespace_are_cleaned() -> None:
    entry = only_entry(
        rss(
            "<title>T</title><link>https://ex.com/a</link>"
            "<dc:creator>  &lt;b&gt;Jane&lt;/b&gt;\n   Doe  </dc:creator>"
        )
    )

    assert entry.author == "Jane Doe"


def test_author_is_limited_to_255_characters() -> None:
    long_name = " ".join(["Verylongname"] * 40)  # 519 characters

    entry = only_entry(
        rss(
            f"<title>T</title><link>https://ex.com/a</link><dc:creator>{long_name}</dc:creator>"
        )
    )

    assert AUTHOR_MAX_LENGTH == 255
    assert len(entry.author) <= 255
    assert entry.author.endswith("…")


def test_multiple_atom_authors_are_joined_without_duplicates() -> None:
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            "<author><name>Ann</name></author><author><name>Ben</name></author>"
            "<author><name>Ann</name></author>"
        )
    )

    assert entry.author == "Ann, Ben"


def test_authors_mix_emails_and_names_and_deduplicate_either() -> None:
    """Email-only authors listed before named ones (see the limitation below)."""
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            "<author><email>b@ex.com</email></author>"
            "<author><email>b@ex.com</email></author>"
            "<author><name>Ann</name><email>ann@ex.com</email></author>"
            "<author><name>Ann</name></author>"
        )
    )

    assert entry.author == "b@ex.com, Ann"


def test_several_email_only_authors_are_all_kept() -> None:
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            "<author><email>a@ex.com</email></author>"
            "<author><email>b@ex.com</email></author>"
        )
    )

    assert entry.author == "a@ex.com, b@ex.com"


def test_feedparser_merges_a_nameless_atom_author_into_the_previous_one() -> None:
    """Documents a feedparser limitation, not parser logic: an email-only
    <author> that follows a named one arrives as that author's email (same name),
    so only the name can be reported."""
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            "<author><name>Ann</name></author>"
            "<author><email>late@ex.com</email></author>"
        )
    )

    assert entry.author == "Ann"


def test_email_only_authors_respect_the_255_character_limit() -> None:
    emails = "".join(
        f"<author><email>writer{n:03d}@example.com</email></author>" for n in range(40)
    )

    entry = only_entry(
        atom(f'<title>T</title><link href="https://ex.com/a"/><id>x</id>{emails}')
    )

    assert len(entry.author) <= 255
    assert entry.author.endswith("…")
    assert entry.author.startswith("writer000@example.com, writer001@example.com")


# --- Publication dates -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("date_xml", "expected"),
    [
        (
            "<pubDate>Tue, 10 Nov 2026 10:00:00 +0530</pubDate>",
            datetime(2026, 11, 10, 4, 30, tzinfo=UTC),
        ),
        (
            "<pubDate>Tue, 10 Nov 2026 10:00:00 GMT</pubDate>",
            datetime(2026, 11, 10, 10, 0, tzinfo=UTC),
        ),
        (
            "<pubDate>Tue, 10 Nov 2026 01:00:00 -0800</pubDate>",
            datetime(2026, 11, 10, 9, 0, tzinfo=UTC),
        ),
        (
            "<pubDate>Tue, 10 Nov 2026 10:00:00 EST</pubDate>",
            datetime(2026, 11, 10, 15, 0, tzinfo=UTC),
        ),
    ],
)
def test_rss_dates_are_normalized_to_utc(date_xml: str, expected: datetime) -> None:
    entry = only_entry(rss(f"<title>T</title><link>https://ex.com/a</link>{date_xml}"))

    assert entry.published_at == expected
    assert entry.published_at.tzinfo is UTC


@pytest.mark.parametrize(
    ("date_xml", "expected"),
    [
        (
            "<published>2026-11-10T09:30:00+02:00</published>",
            datetime(2026, 11, 10, 7, 30, tzinfo=UTC),
        ),
        (
            "<published>2026-11-10T09:30:00Z</published>",
            datetime(2026, 11, 10, 9, 30, tzinfo=UTC),
        ),
        (
            "<updated>2026-11-10T09:30:00-05:00</updated>",
            datetime(2026, 11, 10, 14, 30, tzinfo=UTC),
        ),
    ],
)
def test_atom_dates_are_normalized_to_utc(date_xml: str, expected: datetime) -> None:
    entry = only_entry(
        atom(f'<title>T</title><link href="https://ex.com/a"/><id>x</id>{date_xml}')
    )

    assert entry.published_at == expected
    assert entry.published_at.tzinfo is UTC


def test_published_is_preferred_over_updated() -> None:
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>x</id>'
            "<published>2026-01-01T00:00:00Z</published><updated>2026-06-01T00:00:00Z</updated>"
        )
    )

    assert entry.published_at == datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.filterwarnings("error::DeprecationWarning")
def test_feedparser_deprecated_date_fallback_is_not_used() -> None:
    """Reading only stored date keys avoids feedparser's updated->published
    compatibility mapping (and its DeprecationWarning, made an error here)."""
    entry = only_entry(
        rss("<title>T</title><link>https://ex.com/a</link><pubDate>garbage</pubDate>")
    )

    assert entry.published_at is None


@pytest.mark.parametrize(
    "date_xml",
    [
        "",  # missing
        "<pubDate></pubDate>",
        "<pubDate>not a date</pubDate>",
        "<pubDate>Someday soon</pubDate>",
        "<pubDate>32 Foo 2026 99:99:99 ZZZ</pubDate>",
    ],
)
def test_missing_or_invalid_dates_are_none(date_xml: str) -> None:
    entry = only_entry(rss(f"<title>T</title><link>https://ex.com/a</link>{date_xml}"))

    assert entry.published_at is None


@pytest.mark.parametrize("value", [None, "2026-11-10", (2026, 11, 10)])
def test_utc_conversion_rejects_non_struct_times(value: object) -> None:
    assert parser._utc_datetime(value) is None


# --- GUIDs -------------------------------------------------------------------------------------


def test_rss_guid_is_extracted_verbatim() -> None:
    entry = only_entry(
        rss(
            '<title>T</title><link>https://ex.com/a</link><guid isPermaLink="false">  ID-42/X  </guid>'
        )
    )

    assert entry.external_guid == "ID-42/X"
    assert entry.original_url == "https://ex.com/a"  # the guid is not the link


def test_atom_id_is_extracted() -> None:
    entry = only_entry(
        atom(
            '<title>T</title><link href="https://ex.com/a"/><id>urn:uuid:1234-abcd</id>'
        )
    )

    assert entry.external_guid == "urn:uuid:1234-abcd"


@pytest.mark.parametrize(
    "content",
    [
        rss("<title>T</title><link>https://ex.com/a</link>"),
        rss("<title>T</title><link>https://ex.com/a</link><guid></guid>"),
        atom('<title>T</title><link href="https://ex.com/a"/>'),
    ],
)
def test_missing_guid_is_none(content: str) -> None:
    assert only_entry(content).external_guid is None


# --- Malformed feeds ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"   ",
        b"not xml at all",
        b"\x00\x01\x02 binary junk",
        b"<html><body>Not a feed</body></html>",
        b"<rss><channel><title>Unclosed",
        b'<?xml version="1.0"?><rss version="2.0"><channel></channel></rss>',  # no entries
    ],
)
def test_malformed_or_empty_content_never_raises(content: bytes) -> None:
    result = parse_feed(content)

    assert result.entries == ()
    assert result.total_entries == 0
    if result.is_malformed:
        assert result.error and len(result.error) <= 200


def test_invalid_xml_is_reported_as_malformed() -> None:
    result = parse_feed(b"not xml at all")

    assert result.is_malformed is True
    assert result.error.startswith("SAXParseException")


def test_truncated_feed_keeps_the_entries_it_could_recover() -> None:
    content = (
        '<?xml version="1.0"?><rss version="2.0"><channel>'
        "<item><title>Complete</title><link>https://ex.com/ok</link></item>"
        "<item><title>Cut off"
    )

    result = parse_feed(content)

    assert result.is_malformed is True
    assert [entry.title for entry in result.entries][:1] == ["Complete"]


def test_text_input_that_looks_like_a_url_is_never_fetched() -> None:
    """Content is wrapped in a stream, so feedparser cannot treat it as a URL."""
    result = parse_feed("https://example.com/feed.xml")

    assert result.entries == ()
    assert result.is_malformed is True


def test_declared_encoding_is_honoured() -> None:
    content = (
        '<?xml version="1.0" encoding="ISO-8859-1"?><rss version="2.0"><channel>'
        "<item><title>Caf\xe9 news</title><link>https://ex.com/a</link></item>"
        "</channel></rss>"
    ).encode("latin-1")

    assert only_entry(content).title == "Café news"


# --- Mixed valid and invalid -----------------------------------------------------------------------


def test_feed_with_valid_and_invalid_entries_keeps_the_valid_ones() -> None:
    result = parse_feed(
        rss(
            "<title>Good one</title><link>https://ex.com/1</link>",
            "<title></title><link>https://ex.com/2</link>",
            "<title>No link</title>",
            "<title>Bad scheme</title><link>ftp://ex.com/4</link>",
            "<title>Good two</title><link>https://ex.com/5?utm_medium=x</link>",
        )
    )

    assert [(e.title, e.canonical_url) for e in result.entries] == [
        ("Good one", "https://ex.com/1"),
        ("Good two", "https://ex.com/5"),
    ]
    assert result.skipped == (
        SkippedEntry(index=1, reason=MISSING_TITLE),
        SkippedEntry(index=2, reason=MISSING_URL),
        SkippedEntry(index=3, reason=UNUSABLE_URL),
    )
    assert result.total_entries == 5
    assert result.is_malformed is False


# --- Google News -------------------------------------------------------------------------------------


def test_google_news_urls_are_preserved_not_resolved() -> None:
    result = parse_feed(fixture("google_news.xml"), content_type="application/xml")

    first, second = result.entries
    assert first.original_url == (
        "https://news.google.com/rss/articles/CBMiTestTokenOne0123456789abcdef?oc=5"
    )
    assert first.canonical_url == first.original_url  # oc kept, still Google
    assert second.canonical_url == (
        "https://news.google.com/rss/articles/CBMiTestTokenTwo9876543210fedcba?oc=5&hl=en-US"
    )
    for entry in result.entries:
        assert entry.canonical_url.startswith("https://news.google.com/rss/articles/")
        assert "example-wire.com" not in entry.canonical_url  # publisher not invented


def test_google_news_fields() -> None:
    first, _ = parse_feed(fixture("google_news.xml")).entries

    assert (
        first.title == "Markets rally after rate decision - Example Wire"
    )  # suffix kept
    assert first.external_guid == "CBMiTestTokenOne0123456789abcdef"
    assert first.description == "Markets rally after rate decision Example Wire"
    assert first.published_at == datetime(2026, 11, 13, 22, 26, 58, tzinfo=UTC)
    assert first.author is None


# --- Input integrity: NUL characters and indexed-value size -----------------------------------

GOOD_ITEM = "<title>Good</title><link>https://ex.com/good</link>"
URL_PREFIX = "https://ex.com/"  # 15 bytes


def utf8(value: str) -> int:
    return len(value.encode("utf-8"))


def item(
    *,
    title: str = "Title",
    link: str = "https://ex.com/a",
    description: str | None = None,
    author: str | None = None,
    guid: str | None = None,
) -> str:
    parts = [f"<title>{title}</title>", f"<link>{link}</link>"]
    if description is not None:
        parts.append(f"<description>{description}</description>")
    if author is not None:
        parts.append(f"<author>{author}</author>")
    if guid is not None:
        parts.append(f"<guid>{guid}</guid>")
    return "".join(parts)


def test_integrity_constants_and_reasons() -> None:
    assert MAX_INDEXED_VALUE_BYTES == 2048
    assert (MISSING_TITLE, MISSING_URL, UNUSABLE_URL) == (
        "missing_title",
        "missing_url",
        "unusable_url",
    )
    assert URL_TOO_LONG == "url_too_long"
    assert INVALID_CHARACTERS == "invalid_characters"
    assert GUID_TOO_LONG == "guid_too_long"


NUL_FIELDS = {
    "title": lambda nul: item(title=f"A{nul}B"),
    "description": lambda nul: item(description=f"x{nul}y"),
    "author": lambda nul: item(author=f"a@b.com (N{nul}m)"),
    "guid": lambda nul: item(guid=f"g{nul}1"),
}


@pytest.mark.parametrize(
    "nul", ["&#0;", "&#x0;", "\x00"], ids=["decimal", "hex", "raw"]
)
@pytest.mark.parametrize("field", list(NUL_FIELDS))
def test_nul_in_a_persisted_text_field_rejects_the_entry(field: str, nul: str) -> None:
    content = rss(GOOD_ITEM, NUL_FIELDS[field](nul), GOOD_ITEM.replace("good", "two"))

    for source in (content, content.encode("utf-8")):
        result = parse_feed(source)

        assert result.skipped == (SkippedEntry(index=1, reason=INVALID_CHARACTERS),)
        assert [e.canonical_url for e in result.entries] == [
            "https://ex.com/good",
            "https://ex.com/two",
        ]
        assert result.total_entries == 3
        # The existing malformed-feed semantics are unchanged: NUL is invalid XML.
        assert result.is_malformed is True
        assert result.error is not None
        for entry in result.entries:
            for value in (entry.title, entry.description, entry.author):
                assert value is None or "\x00" not in value


@pytest.mark.parametrize("nul", ["&#0;", "\x00"], ids=["reference", "raw"])
def test_nul_in_an_atom_entry_rejects_it(nul: str) -> None:
    result = parse_feed(
        atom(
            f"<title>A{nul}B</title><id>urn:a</id><link href='https://ex.com/a'/>",
            "<title>Fine</title><id>urn:b</id><link href='https://ex.com/b'/>",
            f"<title>C</title><id>urn:x{nul}y</id><link href='https://ex.com/c'/>",
        )
    )

    assert result.skipped == (
        SkippedEntry(index=0, reason=INVALID_CHARACTERS),
        SkippedEntry(index=2, reason=INVALID_CHARACTERS),
    )
    assert [e.canonical_url for e in result.entries] == ["https://ex.com/b"]
    assert result.total_entries == 3


def test_nul_in_the_link_is_still_an_unusable_url() -> None:
    for nul in ("&#0;", "\x00"):
        result = parse_feed(rss(GOOD_ITEM, item(link=f"https://ex.com/a{nul}b")))

        assert result.skipped == (SkippedEntry(index=1, reason=UNUSABLE_URL),)
        assert len(result.entries) == 1


def test_nul_is_never_stripped_or_altered() -> None:
    # The rejected entry is gone entirely; nothing like "AB" or "g1" is stored.
    result = parse_feed(
        rss(item(title="A&#0;B", guid="g&#0;1", link="https://ex.com/z"))
    )

    assert result.entries == ()
    assert result.skipped == (SkippedEntry(index=0, reason=INVALID_CHARACTERS),)


def test_html_escaped_nul_in_a_description_is_not_nul() -> None:
    # Entity-escaped markup is decoded by the HTML cleaner to U+FFFD, never NUL.
    entry = only_entry(rss(item(description="&lt;p&gt;x&amp;#0;y&lt;/p&gt;")))

    assert entry.description is not None
    assert "\x00" not in entry.description


def test_other_control_characters_are_not_rejected() -> None:
    # PostgreSQL stores these; only NUL is invalid for TEXT.
    entry = only_entry(rss(item(title="A&#1;B")))

    assert entry.title == "A\x01B"


def test_nul_cut_off_by_truncation_is_not_persisted_so_entry_is_valid() -> None:
    long_description = "word " * 400 + "&#0;"  # NUL lies beyond the 1000-char cut
    long_author = "n" * 400 + "&#0;"  # NUL lies beyond the 255-char cut

    result = parse_feed(rss(item(description=long_description, author=long_author)))

    (entry,) = result.entries
    assert result.skipped == ()
    assert entry.description is not None and len(entry.description) <= 1000
    assert entry.author is not None and len(entry.author) <= 255
    assert "\x00" not in entry.description + entry.author


def test_nul_within_the_stored_prefix_of_a_truncated_value_rejects_the_entry() -> None:
    result = parse_feed(rss(item(description="a&#0;" + "word " * 400)))

    assert result.skipped == (SkippedEntry(index=0, reason=INVALID_CHARACTERS),)


# URL: "https://ex.com/" is 15 bytes, so a path of 2033 bytes gives exactly 2048.
@pytest.mark.parametrize(
    "path",
    [
        "a" * 2033,
        "日" * 677 + "é",  # 677 * 3 + 2 = 2033 bytes
        "😀" * 508 + "a" * 1,  # 508 * 4 + 1 = 2033 bytes
    ],
    ids=["ascii", "multibyte-mixed", "four-byte"],
)
def test_canonical_url_of_exactly_2048_bytes_is_accepted(path: str) -> None:
    entry = only_entry(rss(item(link=URL_PREFIX + path)))

    assert utf8(entry.canonical_url) == MAX_INDEXED_VALUE_BYTES


@pytest.mark.parametrize(
    "path",
    [
        "a" * 2034,
        "日" * 678,  # 15 + 2034 = 2049 bytes
        "日" * 677 + "éé",  # 2051 bytes
        "😀" * 509,  # 2051 bytes
        "a" * 5000,
    ],
    ids=["ascii", "multibyte", "multibyte-mixed", "four-byte", "huge"],
)
def test_canonical_url_over_2048_bytes_is_rejected(path: str) -> None:
    result = parse_feed(rss(GOOD_ITEM, item(link=URL_PREFIX + path), GOOD_ITEM))

    assert result.skipped == (SkippedEntry(index=1, reason=URL_TOO_LONG),)
    assert len(result.entries) == 2
    assert result.total_entries == 3
    assert result.is_malformed is False
    assert result.error is None


def test_url_limit_counts_bytes_not_characters() -> None:
    path = "日" * 700  # 715 characters but 2115 bytes
    assert len(URL_PREFIX + path) < MAX_INDEXED_VALUE_BYTES

    result = parse_feed(rss(item(link=URL_PREFIX + path)))

    assert result.skipped == (SkippedEntry(index=0, reason=URL_TOO_LONG),)


def test_the_canonical_url_is_checked_not_the_original_url() -> None:
    tracking = "&".join(f"utm_term={i}" for i in range(400))
    link = f"https://ex.com/a?{tracking}"
    assert utf8(link) > MAX_INDEXED_VALUE_BYTES

    entry = only_entry(rss(item(link=link.replace("&", "&amp;"))))

    assert entry.canonical_url == "https://ex.com/a"
    assert entry.original_url == link  # no limit on original_url


def test_a_very_long_title_is_not_limited() -> None:
    entry = only_entry(rss(item(title="t" * 100_000)))

    assert len(entry.title) == 100_000


@pytest.mark.parametrize(
    "guid",
    [
        "g" * 2048,
        "日" * 682 + "é",  # 682 * 3 + 2 = 2048 bytes
        "😀" * 512,  # 512 * 4 = 2048 bytes
    ],
    ids=["ascii", "multibyte-mixed", "four-byte"],
)
def test_guid_of_exactly_2048_bytes_is_accepted(guid: str) -> None:
    assert utf8(guid) == MAX_INDEXED_VALUE_BYTES

    entry = only_entry(rss(item(guid=guid)))

    assert entry.external_guid == guid


@pytest.mark.parametrize(
    "guid",
    [
        "g" * 2049,
        "日" * 683,  # 2049 bytes
        "日" * 1000,  # 1000 characters but 3000 bytes
        "😀" * 513,  # 2052 bytes
        "g" * 5000,
    ],
    ids=["ascii", "multibyte", "chars-below-limit", "four-byte", "huge"],
)
def test_guid_over_2048_bytes_is_rejected(guid: str) -> None:
    result = parse_feed(rss(GOOD_ITEM, item(guid=guid), GOOD_ITEM))

    assert result.skipped == (SkippedEntry(index=1, reason=GUID_TOO_LONG),)
    assert len(result.entries) == 2
    assert result.total_entries == 3
    assert result.is_malformed is False
    assert result.error is None


def test_atom_id_over_the_limit_is_rejected() -> None:
    result = parse_feed(
        atom(
            f"<title>A</title><id>{'i' * 2049}</id><link href='https://ex.com/a'/>",
            f"<title>B</title><id>{'i' * 2048}</id><link href='https://ex.com/b'/>",
        )
    )

    assert result.skipped == (SkippedEntry(index=0, reason=GUID_TOO_LONG),)
    assert [e.canonical_url for e in result.entries] == ["https://ex.com/b"]


def test_guid_whitespace_is_trimmed_before_the_size_check() -> None:
    entry = only_entry(rss(item(guid=" " + "g" * 2048 + " ")))

    assert entry.external_guid == "g" * 2048


# --- Validation precedence ---


LONG_URL = URL_PREFIX + "a" * 2034
LONG_GUID = "g" * 2049


@pytest.mark.parametrize(
    ("entry_xml", "reason"),
    [
        # missing title beats everything
        (item(title="", link=LONG_URL, guid=LONG_GUID), MISSING_TITLE),
        (item(title="", link="ftp://ex.com/x"), MISSING_TITLE),
        # missing link beats unusable/length/NUL/guid problems
        (
            '<title>A&#0;</title><guid isPermaLink="false">' + LONG_GUID + "</guid>",
            MISSING_URL,
        ),
        # unusable URL beats URL length, NUL and GUID length
        (
            item(title="A&#0;", link="ftp://ex.com/x", guid=LONG_GUID),
            UNUSABLE_URL,
        ),
        (item(link="https://ex.com/a&#0;b", guid=LONG_GUID), UNUSABLE_URL),
        # URL length beats NUL and GUID length
        (item(title="A&#0;", link=LONG_URL, guid=LONG_GUID), URL_TOO_LONG),
        (item(description="x&#0;", link=LONG_URL), URL_TOO_LONG),
        # NUL beats GUID length
        (item(title="A&#0;", guid=LONG_GUID), INVALID_CHARACTERS),
        (item(author="a&#0;", guid=LONG_GUID), INVALID_CHARACTERS),
        (item(guid="g&#0;" + "g" * 3000), INVALID_CHARACTERS),
        # GUID length alone
        (item(guid=LONG_GUID), GUID_TOO_LONG),
    ],
)
def test_validation_precedence(entry_xml: str, reason: str) -> None:
    result = parse_feed(rss(entry_xml))

    assert result.entries == ()
    assert result.skipped == (SkippedEntry(index=0, reason=reason),)
    assert result.total_entries == 1


def test_skipped_indices_and_total_entries_with_all_reasons() -> None:
    result = parse_feed(
        rss(
            GOOD_ITEM,  # 0 valid
            item(title="A&#0;B"),  # 1 invalid_characters
            "<title>Two</title><link>https://ex.com/two</link>",  # 2 valid
            item(link=LONG_URL),  # 3 url_too_long
            item(guid=LONG_GUID),  # 4 guid_too_long
            "<title></title><link>https://ex.com/e</link>",  # 5 missing_title
            "<title>Six</title><link>https://ex.com/six</link>",  # 6 valid
            "<title>No link</title>",  # 7 missing_url
            item(link="ftp://ex.com/x"),  # 8 unusable_url
            item(description="d&#0;"),  # 9 invalid_characters
        )
    )

    assert [e.title for e in result.entries] == ["Good", "Two", "Six"]
    assert result.skipped == (
        SkippedEntry(index=1, reason=INVALID_CHARACTERS),
        SkippedEntry(index=3, reason=URL_TOO_LONG),
        SkippedEntry(index=4, reason=GUID_TOO_LONG),
        SkippedEntry(index=5, reason=MISSING_TITLE),
        SkippedEntry(index=7, reason=MISSING_URL),
        SkippedEntry(index=8, reason=UNUSABLE_URL),
        SkippedEntry(index=9, reason=INVALID_CHARACTERS),
    )
    assert result.total_entries == 10
    assert result.is_malformed is True  # from the NUL character references only


def test_size_rejections_do_not_mark_a_feed_malformed() -> None:
    result = parse_feed(rss(item(link=LONG_URL), item(guid=LONG_GUID)))

    assert result.entries == ()
    assert [s.reason for s in result.skipped] == [URL_TOO_LONG, GUID_TOO_LONG]
    assert result.total_entries == 2
    assert result.is_malformed is False
    assert result.error is None


def test_valid_fixtures_are_unaffected_by_the_integrity_checks() -> None:
    for name in ("rss_valid.xml", "atom_valid.xml", "google_news.xml"):
        result = parse_feed(fixture(name))

        assert not any(
            s.reason in {INVALID_CHARACTERS, URL_TOO_LONG, GUID_TOO_LONG}
            for s in result.skipped
        ), name
        assert result.is_malformed is False, name


# --- Feed format recognition ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "feed_format"),
    [
        ('<rss version="2.0"><channel><title>t</title></channel></rss>', "rss20"),
        ("<rss><channel/></rss>", "rss"),
        ('<feed xmlns="http://www.w3.org/2005/Atom"><title>t</title></feed>', "atom10"),
        (
            (
                '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
                'xmlns="http://purl.org/rss/1.0/"><channel/></rdf:RDF>'
            ),
            "rss10",
        ),
    ],
    ids=["rss2", "rss-unversioned", "atom", "rss1-rdf"],
)
def test_an_empty_feed_is_recognised(content: str, feed_format: str) -> None:
    result = parse_feed(content)

    assert (result.feed_format, result.is_feed) == (feed_format, True)
    assert result.total_entries == 0
    assert result.is_malformed is False


@pytest.mark.parametrize(
    "content",
    [
        '<?xml version="1.0"?><root><a/></root>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>',
        "<html><body><p>Maintenance</p></body></html>",
        '<svg xmlns="http://www.w3.org/2000/svg"/>',
        '<opml version="2.0"><body/></opml>',
        '{"error": "unavailable"}',
        "Service unavailable",
        "",
    ],
    ids=["xml", "sitemap", "html", "svg", "opml", "json", "text", "empty"],
)
def test_other_documents_are_not_feeds(content: str) -> None:
    result = parse_feed(content)

    assert (result.feed_format, result.is_feed) == (None, False)


@pytest.mark.parametrize("content_type", ["application/rss+xml", "text/html", None])
def test_recognition_does_not_depend_on_the_content_type(
    content_type: str | None,
) -> None:
    feed = rss("<title>T</title><link>https://ex.com/1</link>")

    assert parse_feed(feed, content_type=content_type).feed_format == "rss20"
    assert parse_feed("<root/>", content_type=content_type).feed_format is None


def test_a_damaged_feed_is_still_recognised_as_a_feed() -> None:
    result = parse_feed(
        '<rss version="2.0"><channel><item><title>T</title>'
        "<link>https://ex.com/1</link></item>"
    )

    assert (result.is_feed, result.is_malformed, len(result.entries)) == (True, True, 1)


def test_the_fixtures_report_their_format() -> None:
    formats = {
        name: parse_feed(fixture(name)).feed_format
        for name in ("rss_valid.xml", "atom_valid.xml", "google_news.xml")
    }

    assert formats == {
        "rss_valid.xml": "rss20",
        "atom_valid.xml": "atom10",
        "google_news.xml": "rss20",
    }


# --- Determinism ---------------------------------------------------------------------------------------


def test_parsing_is_deterministic() -> None:
    content = fixture("rss_valid.xml")

    assert parse_feed(content) == parse_feed(content)


def test_text_and_bytes_input_give_the_same_result() -> None:
    content = fixture("atom_valid.xml")

    assert parse_feed(content.decode("utf-8")) == parse_feed(content)
