"""Unit tests for the pure ingestion normalization helpers (no I/O)."""

import pytest

from app.ingestion.normalize import (
    TRACKING_PARAMETERS,
    canonicalize_url,
    clean_text,
    is_tracking_parameter,
)

# --- canonicalize_url: ordinary URLs ------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/news/story", "https://example.com/news/story"),
        ("http://example.com/news/story", "http://example.com/news/story"),
        ("https://example.com/news/story/", "https://example.com/news/story/"),
        ("https://example.com/a?id=7", "https://example.com/a?id=7"),
    ],
)
def test_ordinary_urls_are_unchanged(url: str, expected: str) -> None:
    assert canonicalize_url(url) == expected


def test_http_and_https_stay_distinct() -> None:
    """No scheme upgrade: http and https may be different resources."""
    assert canonicalize_url("http://example.com/a") != canonicalize_url(
        "https://example.com/a"
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://EXAMPLE.COM/Story", "https://example.com/Story"),
        ("Http://News.Example.Org/a", "http://news.example.org/a"),
        ("https://[2001:DB8::1]/x", "https://[2001:db8::1]/x"),
    ],
)
def test_scheme_and_hostname_are_lowercased_but_path_case_is_kept(
    url: str, expected: str
) -> None:
    assert canonicalize_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com:443/a", "https://example.com/a"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("https://example.com:0443/a", "https://example.com/a"),  # numeric port
        ("https://[2001:db8::1]:443/x", "https://[2001:db8::1]/x"),
        ("https://example.com:8443/a", "https://example.com:8443/a"),
        ("http://example.com:443/a", "http://example.com:443/a"),  # not http's default
        ("https://example.com:80/a", "https://example.com:80/a"),  # not https's default
    ],
)
def test_default_ports_are_removed_and_others_kept(url: str, expected: str) -> None:
    assert canonicalize_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/a#section-2", "https://example.com/a"),
        ("https://example.com/a?id=1#top", "https://example.com/a?id=1"),
        ("https://example.com/a#", "https://example.com/a"),
    ],
)
def test_fragments_are_removed(url: str, expected: str) -> None:
    assert canonicalize_url(url) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com", "https://example.com/"),
        ("https://example.com?id=1", "https://example.com/?id=1"),
        ("https://example.com/", "https://example.com/"),
    ],
)
def test_empty_path_becomes_root(url: str, expected: str) -> None:
    assert canonicalize_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/Path/With/CASE",
        "https://example.com/a%20b/c%2Fd",  # percent-encoding untouched
        "https://example.com/feed/",
        "https://example.com/feed",
        "https://example.com/a/./b/../c",  # dot segments are not resolved
    ],
)
def test_paths_are_preserved_exactly(url: str) -> None:
    assert canonicalize_url(url) == url


def test_url_without_query_parameters() -> None:
    assert canonicalize_url("https://example.com/story") == "https://example.com/story"


def test_surrounding_whitespace_is_ignored() -> None:
    assert canonicalize_url("  https://example.com/a \n") == "https://example.com/a"


# --- canonicalize_url: tracking parameters ------------------------------------------------


@pytest.mark.parametrize(
    "parameter",
    [
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "utm_anything_else",
        "utm_",
        "fbclid",
        "gclid",
        "dclid",
        "mc_cid",
        "mc_eid",
    ],
)
def test_each_tracking_parameter_is_removed(parameter: str) -> None:
    url = f"https://example.com/a?id=7&{parameter}=tracked"

    assert canonicalize_url(url) == "https://example.com/a?id=7"


@pytest.mark.parametrize(
    "parameter",
    ["UTM_SOURCE", "Utm_Medium", "FBCLID", "GClid", "DCLID", "MC_CID", "Mc_Eid"],
)
def test_tracking_parameter_names_match_case_insensitively(parameter: str) -> None:
    assert canonicalize_url(f"https://example.com/a?{parameter}=x&id=7") == (
        "https://example.com/a?id=7"
    )


def test_percent_encoded_tracking_parameter_names_are_recognised() -> None:
    assert canonicalize_url("https://example.com/a?%75tm_source=x&id=1") == (
        "https://example.com/a?id=1"
    )


def test_multiple_tracking_parameters_are_all_removed() -> None:
    url = (
        "https://example.com/a?utm_source=rss&id=7&utm_medium=feed"
        "&fbclid=abc&page=2&gclid=x&mc_cid=1&mc_eid=2&dclid=3"
    )

    assert canonicalize_url(url) == "https://example.com/a?id=7&page=2"


def test_only_tracking_parameters_leaves_no_query() -> None:
    url = "https://example.com/a?utm_source=x&fbclid=y"

    assert canonicalize_url(url) == "https://example.com/a"


@pytest.mark.parametrize(
    "query",
    [
        "id=7",
        "id=7&page=2",
        "b=2&a=1",  # original order kept, not sorted
        "q=a+b&lang=EN",  # values kept raw, case included
        "x=%2F%3D",  # encoding untouched
        "flag",  # parameter without a value
        "empty=",
        "source=rss&campaign=x",  # names that merely resemble tracking
        "utm=1&xutm_source=2&my_fbclid=3",  # not the listed names or prefix
        "oc=5",
    ],
)
def test_ordinary_query_parameters_are_preserved(query: str) -> None:
    url = f"https://example.com/a?{query}"

    assert canonicalize_url(url) == url


def test_empty_query_items_are_dropped() -> None:
    assert canonicalize_url("https://example.com/a?b=1&&c=2&") == (
        "https://example.com/a?b=1&c=2"
    )
    assert canonicalize_url("https://example.com/a?") == "https://example.com/a"


def test_is_tracking_parameter() -> None:
    assert all(is_tracking_parameter(name) for name in TRACKING_PARAMETERS)
    assert is_tracking_parameter("UTM_Source")
    assert not is_tracking_parameter("oc")
    assert not is_tracking_parameter("id")


# --- canonicalize_url: Google News ----------------------------------------------------------

GOOGLE_NEWS_URL = "https://news.google.com/rss/articles/CBMiWkFVX3lxTE1fZXhhbXBsZQ?oc=5"


def test_google_news_oc_parameter_is_preserved() -> None:
    assert canonicalize_url(GOOGLE_NEWS_URL) == GOOGLE_NEWS_URL


def test_google_news_urls_stay_google_news_urls() -> None:
    url = (
        "HTTPS://News.Google.com/rss/articles/CBMiWkFVX3lxTE1fZXhhbXBsZQ"
        "?oc=5&utm_source=rss#x"
    )

    assert canonicalize_url(url) == GOOGLE_NEWS_URL
    assert canonicalize_url(url).startswith("https://news.google.com/rss/articles/")


def test_google_news_query_feed_url_keeps_its_search_parameters() -> None:
    url = "https://news.google.com/rss/search?q=site:reuters.com+finance&hl=en-US&gl=US&ceid=US:en"

    assert canonicalize_url(url) == url


# --- canonicalize_url: unusable input ---------------------------------------------------------


@pytest.mark.parametrize("url", [None, "", "   ", "\n\t"])
def test_missing_or_blank_input_is_unusable(url: str | None) -> None:
    assert canonicalize_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "mailto:editor@example.com",
        "ftp://example.com/feed.xml",
        "javascript:alert(1)",
        "data:text/html,hello",
        "file:///etc/passwd",
        "tel:+15551234567",
        "urn:uuid:1234",
        "feed://example.com/rss",
    ],
)
def test_unsupported_schemes_are_unusable(url: str) -> None:
    assert canonicalize_url(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "/relative/path",
        "relative/path",
        "//example.com/no-scheme",
        "example.com/no-scheme",
        "https://",
        "https:///path-only",
        "https://example.com:abc/x",  # non-numeric port
        "https://example.com:99999/x",  # port out of range
        "https://[2001:db8::1/x",  # unbalanced IPv6 bracket
        "https://example.com/a b",  # internal whitespace
        "https://example.com/a\tb",
        "https://exa\nmple.com/",
        "https://example.com/\x00",  # control character
        "https://user:secret@example.com/a",  # credentials
        "https://user@example.com/a",
    ],
)
def test_malformed_urls_are_unusable(url: str) -> None:
    assert canonicalize_url(url) is None


def test_canonicalization_is_idempotent() -> None:
    url = "HTTPS://Example.COM:443/a?utm_source=x&id=1#f"
    once = canonicalize_url(url)

    assert once == "https://example.com/a?id=1"
    assert canonicalize_url(once) == once


# --- clean_text ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Plain text headline", "Plain text headline"),
        ("Already clean.", "Already clean."),
        ("Unicode – em dash and ‘quotes’", "Unicode – em dash and ‘quotes’"),
    ],
)
def test_plain_text_is_unchanged(value: str, expected: str) -> None:
    assert clean_text(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("<b>Bold</b> statement", "Bold statement"),
        ('<a href="https://example.com">Link text</a>', "Link text"),
        ("<p>First</p><p>Second</p>", "First Second"),
        ("Line one<br>Line two<br/>Line three", "Line one Line two Line three"),
        ("<ul><li>One</li><li>Two</li></ul>", "One Two"),
        ('Before<img src="x.jpg" alt="ignored">after', "Before after"),
        ("<div><span>Nested</span> <em>tags</em></div>", "Nested tags"),
        ("Unclosed <b>bold and <i>italic", "Unclosed bold and italic"),
        ("<!-- a comment -->Visible", "Visible"),
    ],
)
def test_html_tags_are_removed(value: str, expected: str) -> None:
    assert clean_text(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "<script>alert('x')</script>Safe text",
        "<style>p { color: red }</style>Safe text",
        "Safe <noscript>hidden</noscript>text",
    ],
)
def test_script_and_style_contents_are_dropped(value: str) -> None:
    assert clean_text(value) == "Safe text"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Tom &amp; Jerry", "Tom & Jerry"),
        ("&quot;Quoted&quot; &#39;single&#39;", "\"Quoted\" 'single'"),
        ("It&#8217;s &#x2014; fine", "It’s — fine"),
        ("Non&nbsp;breaking&nbsp;space", "Non breaking space"),
        ("&lt;b&gt;literal&lt;/b&gt;", "<b>literal</b>"),  # escaped markup is text
        ("&amp;amp;", "&amp;"),  # decoded exactly once
    ],
)
def test_html_entities_are_decoded(value: str, expected: str) -> None:
    assert clean_text(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Too   many    spaces", "Too many spaces"),
        ("Line one\nLine two\n\nLine three", "Line one Line two Line three"),
        ("\t Tabs \t and\r\nnewlines \n", "Tabs and newlines"),
        ("  leading and trailing  ", "leading and trailing"),
        ("non breaking em space", "non breaking em space"),
    ],
)
def test_whitespace_is_collapsed_and_trimmed(value: str, expected: str) -> None:
    assert clean_text(value) == expected


@pytest.mark.parametrize(
    "value", ["", "   ", "\n\t ", "<p></p>", "<br><br/>", "&nbsp;"]
)
def test_empty_values_become_none(value: str) -> None:
    assert clean_text(value) is None


def test_none_input_returns_none() -> None:
    assert clean_text(None) is None


def test_mixed_html_and_whitespace() -> None:
    value = """
        <div class="summary">
            <p>  NASA&#8217;s   <strong>new</strong>
            telescope&nbsp;spots</p>
            <p>a distant &amp; ancient galaxy.</p>
            <script>track()</script>
        </div>
    """

    assert clean_text(value) == "NASA’s new telescope spots a distant & ancient galaxy."


def test_google_news_style_description() -> None:
    value = (
        '<a href="https://news.google.com/rss/articles/X?oc=5" target="_blank">'
        "Markets rally after rate decision</a>&nbsp;&nbsp;"
        '<font color="#6f6f6f">Reuters</font>'
    )

    assert clean_text(value) == "Markets rally after rate decision Reuters"
