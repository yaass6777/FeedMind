"""Unit tests for the curated source seed migration (no database needed).

The migration module is loaded directly. Its data is checked against the approved
catalog and the agreed validation rules, and upgrade()/downgrade() are compiled
to SQL with an offline (as_sql) migration context: nothing connects anywhere.
"""

import importlib.util
import io
import ipaddress
import re
from collections import Counter
from pathlib import Path
from types import ModuleType
from urllib.parse import urlsplit

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations

BACKEND_DIR = Path(__file__).resolve().parents[1]
(MIGRATION_PATH,) = (BACKEND_DIR / "migrations" / "versions").glob(
    "*293e82362418_seed_initial_sources.py"
)
CATEGORY_SLUGS = {
    "technology",
    "programming",
    "artificial-intelligence",
    "finance",
    "science",
    "business",
    "general-news",
    "sports",
}
DESCRIPTION_MAX_LENGTH = 300
NAME_MAX_LENGTH = 150  # sources.name VARCHAR(150)

# The approved catalog: (name, feed_url, website_url, description, category_slug).
APPROVED_CATALOG = [
    (
        "TechCrunch",
        "https://techcrunch.com/feed/",
        "https://techcrunch.com/",
        "Technology and startup news from TechCrunch.",
        "technology",
    ),
    (
        "The Verge",
        "https://www.theverge.com/rss/index.xml",
        "https://www.theverge.com/",
        "Technology, science and culture coverage from The Verge.",
        "technology",
    ),
    (
        "The Indian Express Technology",
        "https://indianexpress.com/section/technology/feed/",
        "https://indianexpress.com/",
        "Technology news from The Indian Express.",
        "technology",
    ),
    (
        "GitHub Blog",
        "https://github.blog/feed/",
        "https://github.blog/",
        "Engineering, product and open-source updates from GitHub.",
        "programming",
    ),
    (
        "Stack Overflow Blog",
        "https://stackoverflow.blog/feed/",
        "https://stackoverflow.blog/",
        "Articles on software development from Stack Overflow.",
        "programming",
    ),
    (
        "freeCodeCamp News",
        "https://www.freecodecamp.org/news/rss/",
        "https://www.freecodecamp.org/news/",
        "Programming tutorials and articles from freeCodeCamp.",
        "programming",
    ),
    (
        "OpenAI News",
        "https://openai.com/news/rss.xml",
        "https://openai.com/news",
        "Announcements and research updates from OpenAI.",
        "artificial-intelligence",
    ),
    (
        "Google DeepMind Blog",
        "https://deepmind.google/blog/rss.xml",
        "https://deepmind.google/blog/",
        "Research and product news from Google DeepMind.",
        "artificial-intelligence",
    ),
    (
        "Hugging Face Blog",
        "https://huggingface.co/blog/feed.xml",
        "https://huggingface.co/blog",
        "Machine-learning articles and releases from Hugging Face.",
        "artificial-intelligence",
    ),
    (
        "Reuters Finance (via Google News)",
        "https://news.google.com/rss/search?q=site:reuters.com+finance+when:7d&hl=en-US&gl=US&ceid=US:en",
        "https://www.reuters.com/",
        (
            "Reuters finance coverage collected by a Google News search. "
            "Not an official Reuters feed."
        ),
        "finance",
    ),
    (
        "Bloomberg Markets",
        "https://www.bloomberg.com/feeds/markets/news.rss",
        "https://www.bloomberg.com/markets",
        "Markets news from Bloomberg.",
        "finance",
    ),
    (
        "Mint Markets",
        "https://www.livemint.com/rss/markets",
        "https://www.livemint.com/",
        "Indian stock-market and investing news from Mint.",
        "finance",
    ),
    (
        "NASA News",
        "https://www.nasa.gov/news-release/feed/",
        "https://www.nasa.gov/",
        "News releases from NASA.",
        "science",
    ),
    (
        "ScienceDaily",
        "https://www.sciencedaily.com/rss/top/science.xml",
        "https://www.sciencedaily.com/",
        "Top science news from ScienceDaily.",
        "science",
    ),
    (
        "Science News",
        "https://www.sciencenews.org/feed",
        "https://www.sciencenews.org/",
        "Science journalism from Science News.",
        "science",
    ),
    (
        "BBC Business",
        "https://feeds.bbci.co.uk/news/business/rss.xml",
        "https://www.bbc.co.uk/news/business",
        "Business news from the BBC.",
        "business",
    ),
    (
        "Mint Companies",
        "https://www.livemint.com/rss/companies",
        "https://www.livemint.com/",
        "Company and corporate news from Mint.",
        "business",
    ),
    (
        "The Indian Express Business",
        "https://indianexpress.com/section/business/feed/",
        "https://indianexpress.com/",
        "Business news from The Indian Express.",
        "business",
    ),
    (
        "BBC News",
        "https://feeds.bbci.co.uk/news/rss.xml",
        "https://www.bbc.co.uk/news",
        "Top stories from BBC News.",
        "general-news",
    ),
    (
        "The Hindu",
        "https://www.thehindu.com/feeder/default.rss",
        "https://www.thehindu.com/",
        "Latest national and international news from The Hindu.",
        "general-news",
    ),
    (
        "Google News India",
        "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en",
        "https://news.google.com/?hl=en-IN&gl=IN&ceid=IN:en",
        "India top stories collected by Google News from many publishers.",
        "general-news",
    ),
    (
        "BBC Sport",
        "https://feeds.bbci.co.uk/sport/rss.xml",
        "https://www.bbc.co.uk/sport",
        "Sports news from BBC Sport.",
        "sports",
    ),
    (
        "The Indian Express Sports",
        "https://indianexpress.com/section/sports/feed/",
        "https://indianexpress.com/",
        "Sports news from The Indian Express.",
        "sports",
    ),
    (
        "Cricbuzz (via Google News)",
        "https://news.google.com/rss/search?q=site:cricbuzz.com+when:7d&hl=en-IN&gl=IN&ceid=IN:en",
        "https://www.cricbuzz.com/",
        (
            "Cricbuzz cricket coverage collected by a Google News search. "
            "Not an official Cricbuzz feed."
        ),
        "sports",
    ),
]


def load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("seed_sources", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def module() -> ModuleType:
    return load_migration()


@pytest.fixture
def seeds(module: ModuleType) -> list[dict]:
    return list(module.SEED_SOURCES)


def offline_sql(module: ModuleType, function_name: str) -> str:
    """Compile upgrade()/downgrade() to PostgreSQL without connecting."""
    buffer = io.StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": buffer, "literal_binds": True},
    )
    with Operations.context(context):
        getattr(module, function_name)()
    return buffer.getvalue()


def assert_public_https(url: str) -> None:
    parts = urlsplit(url)
    assert parts.scheme == "https", url
    host = parts.hostname or ""
    assert host and host == host.lower(), url
    with pytest.raises(ValueError):
        ipaddress.ip_address(host)  # not an IP literal
    assert host != "localhost" and not host.endswith((".localhost", ".local")), url
    assert "." in host, url
    assert parts.username is None and parts.password is None, url
    assert not parts.fragment, url


# --- Revision ----------------------------------------------------------------------


def test_revision_follows_the_category_seed(module: ModuleType) -> None:
    assert module.revision == "293e82362418"
    assert module.down_revision == "61c116438233"


# --- The data is exactly the approved catalog -----------------------------------


def test_seed_data_matches_the_approved_catalog_exactly(seeds: list[dict]) -> None:
    actual = [
        (
            s["name"],
            s["feed_url"],
            s["website_url"],
            s["description"],
            s["category_slug"],
        )
        for s in seeds
    ]

    assert actual == APPROVED_CATALOG


def test_exactly_24_records(seeds: list[dict]) -> None:
    assert len(seeds) == 24


def test_exactly_three_sources_per_category(seeds: list[dict]) -> None:
    counts = Counter(s["category_slug"] for s in seeds)

    assert set(counts) == CATEGORY_SLUGS  # all 8 categories, nothing else
    assert all(count == 3 for count in counts.values()), counts


def test_records_have_exactly_the_expected_fields(seeds: list[dict]) -> None:
    for seed in seeds:
        assert set(seed) == {
            "name",
            "feed_url",
            "website_url",
            "description",
            "category_slug",
            "is_active",
        }


# --- Validation rules ------------------------------------------------------------------


def test_feed_urls_are_unique(seeds: list[dict]) -> None:
    urls = [s["feed_url"] for s in seeds]

    assert len(set(urls)) == len(urls)


def test_feed_urls_are_unique_after_normalisation(
    module: ModuleType, seeds: list[dict]
) -> None:
    """The database constraint is exact-string; the migration's key is stricter."""
    keys = [module.normalize_feed_url(s["feed_url"]) for s in seeds]

    assert len(set(keys)) == len(keys)


def test_approved_feed_urls_are_already_in_normalized_form(
    module: ModuleType, seeds: list[dict]
) -> None:
    """Normalization changes none of the 24 approved URLs (they are stored as-is)."""
    for seed in seeds:
        assert module.normalize_feed_url(seed["feed_url"]) == seed["feed_url"]


# --- normalize_feed_url --------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://TechCrunch.COM/feed/", "https://techcrunch.com/feed/"),
        (
            "Https://WWW.TheVerge.com/rss/index.xml",
            "https://www.theverge.com/rss/index.xml",
        ),
        (
            "https://NEWS.Google.com/rss?hl=en-IN",
            "https://news.google.com/rss?hl=en-IN",
        ),
        ("https://Example.COM:8443/Feed", "https://example.com:8443/Feed"),
        ("https://User:Pass@Example.COM/x", "https://User:Pass@example.com/x"),
        ("https://[2001:DB8::1]/rss", "https://[2001:db8::1]/rss"),
        # Raw port text is kept exactly (no integer round-trip).
        ("https://Example.COM:08443/Feed", "https://example.com:08443/Feed"),
        ("https://Example.COM:/Feed", "https://example.com:/Feed"),  # empty port
        ("https://[2001:DB8::1]:08443/rss", "https://[2001:db8::1]:08443/rss"),
        ("https://[2001:DB8::1]:/rss", "https://[2001:db8::1]:/rss"),
        (
            "HTTPS://Us%45r:P%40ss@Example.COM:0443/x",  # userinfo kept, %-escapes too
            "https://Us%45r:P%40ss@example.com:0443/x",
        ),
        ("https://a@b@Example.COM/x", "https://a@b@example.com/x"),  # last @ splits
    ],
)
def test_normalization_lowercases_only_scheme_and_hostname(
    module: ModuleType, url: str, expected: str
) -> None:
    assert module.normalize_feed_url(url) == expected


@pytest.mark.parametrize(
    "authority",
    [
        "example.com:8443",
        "example.com:08443",
        "example.com:",
        "user:pass@example.com:08443",
        "[2001:db8::1]:08443",
        "[2001:db8::1]:",
    ],
)
def test_already_normalized_authorities_are_returned_unchanged(
    module: ModuleType, authority: str
) -> None:
    url = f"https://{authority}/feed?q=A#Top"

    assert module.normalize_feed_url(url) == url


@pytest.mark.parametrize(
    "url",
    ["https://[2001:db8::1/rss", "mailto:someone@example.com", "example.com/rss"],
)
def test_malformed_or_non_authority_urls_are_compared_exactly(
    module: ModuleType, url: str
) -> None:
    assert module.normalize_feed_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/Path/To/FEED.xml",  # path case
        "https://example.com/rss?Q=Site:Reuters.com&HL=en-US",  # query case
        "https://example.com/feed/",  # trailing slash kept
        "https://example.com/feed",  # no slash is not added
        "https://example.com/feed?",  # an empty "?" is kept
        "https://example.com/feed#Section",  # fragment kept
        "https://example.com/a%2Fb?x=%41",  # percent-encoding untouched
    ],
)
def test_normalization_preserves_everything_after_the_host(
    module: ModuleType, url: str
) -> None:
    """Already lower-case scheme/host, so the result must be identical."""
    assert module.normalize_feed_url(url) == url
    shouted = "HTTPS://EXAMPLE.COM" + url.removeprefix("https://example.com")
    assert module.normalize_feed_url(shouted) == url


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("https://techcrunch.com/feed/", "https://techcrunch.com/feed"),  # slash
        ("https://techcrunch.com/feed/", "https://techcrunch.com/FEED/"),  # path case
        ("https://example.com/rss?hl=en-US", "https://example.com/rss?hl=EN-US"),
        ("https://example.com/rss?a=1&b=2", "https://example.com/rss?b=2&a=1"),
        ("https://example.com/rss", "https://example.com:8443/rss"),  # port
        ("https://example.com/feed", "https://example.com/feed?"),  # empty query
        ("https://example.com/feed", "http://example.com/feed"),  # scheme itself
        # Different raw port representations stay distinct.
        ("https://example.com:8443/rss", "https://example.com:08443/rss"),
        ("https://example.com/rss", "https://example.com:/rss"),  # empty port
        ("https://example.com:/rss", "https://example.com:443/rss"),
        ("https://[2001:db8::1]:8443/rss", "https://[2001:db8::1]:08443/rss"),
        ("https://user@example.com/rss", "https://User@example.com/rss"),  # userinfo
    ],
)
def test_logically_different_urls_stay_different(
    module: ModuleType, first: str, second: str
) -> None:
    assert module.normalize_feed_url(first) != module.normalize_feed_url(second)


def test_names_are_unique_ignoring_case(seeds: list[dict]) -> None:
    names = [s["name"].casefold() for s in seeds]

    assert len(set(names)) == len(names)


def test_names_are_1_to_150_characters(seeds: list[dict]) -> None:
    for seed in seeds:
        assert seed["name"] == seed["name"].strip()
        assert 1 <= len(seed["name"]) <= NAME_MAX_LENGTH


def test_feed_and_website_urls_are_public_https(seeds: list[dict]) -> None:
    for seed in seeds:
        assert_public_https(seed["feed_url"])
        assert_public_https(seed["website_url"])


def test_category_slugs_are_valid(seeds: list[dict]) -> None:
    for seed in seeds:
        assert seed["category_slug"] in CATEGORY_SLUGS
        assert re.fullmatch(r"[a-z]+(-[a-z]+)*", seed["category_slug"])


def test_descriptions_are_present_and_at_most_300_characters(seeds: list[dict]) -> None:
    for seed in seeds:
        assert seed["description"] == seed["description"].strip()
        assert 1 <= len(seed["description"]) <= DESCRIPTION_MAX_LENGTH


def test_all_sources_are_initially_active(seeds: list[dict]) -> None:
    assert all(seed["is_active"] is True for seed in seeds)


def test_google_news_feeds_identify_themselves_as_aggregator_feeds(
    seeds: list[dict],
) -> None:
    aggregated = [
        s for s in seeds if urlsplit(s["feed_url"]).hostname == "news.google.com"
    ]

    assert len(aggregated) == 3
    for seed in aggregated:
        assert "Google News" in seed["description"]
        assert "Google News" in seed["name"]
    # Publisher-specific Google News searches must say they are not official.
    for seed in aggregated:
        if "site:" in seed["feed_url"]:
            assert "(via Google News)" in seed["name"]
            assert "Not an official" in seed["description"]


def test_google_finance_is_not_a_source(seeds: list[dict]) -> None:
    for seed in seeds:
        assert "google finance" not in seed["name"].casefold()
        for url in (seed["feed_url"], seed["website_url"]):
            assert "google.com/finance" not in url


def test_no_worker_bookkeeping_or_ids_are_seeded(seeds: list[dict]) -> None:
    forbidden = {
        "id",
        "created_at",
        "last_attempted_at",
        "last_successful_at",
        "etag",
        "last_modified",
        "category_id",  # resolved by slug, never hard-coded
    }

    for seed in seeds:
        assert not forbidden & set(seed)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda s: s.append(dict(s[0], name="Another name")), "duplicate feed URL"),
        (
            lambda s: s.append(
                dict(s[0], feed_url="HTTPS://TechCrunch.COM/feed/", name="Another name")
            ),
            (
                r"duplicate feed URL\(s\): https://techcrunch\.com/feed/ = "
                r"HTTPS://TechCrunch\.COM/feed/"
            ),
        ),
        (
            lambda s: s.append(
                dict(s[0], feed_url="https://other.example.com/rss", name="TECHCRUNCH")
            ),
            "duplicate name",
        ),
    ],
    ids=["exact-feed-url", "normalized-feed-url", "name-ignoring-case"],
)
def test_upgrade_refuses_invalid_seed_data(
    module: ModuleType, mutation, message: str
) -> None:
    data = list(module.SEED_SOURCES)
    mutation(data)
    module.SEED_SOURCES = tuple(data)

    with pytest.raises(RuntimeError, match=message):
        module.validate_seed_data()
    with pytest.raises(RuntimeError, match=message):
        offline_sql(module, "upgrade")


# --- Offline SQL ---------------------------------------------------------------------------


def test_upgrade_is_one_insert_of_24_rows_with_categories_by_slug(
    module: ModuleType,
) -> None:
    sql = offline_sql(module, "upgrade")

    assert sql.count("INSERT INTO sources") == 1
    assert sql.count("(SELECT categories.id") == 24
    for slug in CATEGORY_SLUGS:
        assert sql.count(f"WHERE categories.slug = '{slug}'") == 3
    assert "categories.id =" not in sql  # no hard-coded category IDs
    for seed in module.SEED_SOURCES:
        assert f"'{seed['feed_url']}'" in sql


def test_upgrade_never_overwrites_skips_or_deletes(module: ModuleType) -> None:
    """SQL keywords only (the seeded descriptions contain words like "updates")."""
    sql = offline_sql(module, "upgrade")
    statements = [s.strip() for s in sql.split(";") if s.strip()]

    assert len(statements) == 1
    assert statements[0].startswith("INSERT INTO sources ")
    for pattern in (
        r"\bON\s+CONFLICT\b",
        r"\bDO\s+NOTHING\b",
        r"\bUPDATE\s+\w+\s+SET\b",
        r"\bDELETE\s+FROM\b",
        r"\bTRUNCATE\b",
    ):
        assert not re.search(pattern, sql, re.IGNORECASE), pattern


def test_upgrade_does_not_set_generated_or_worker_columns(module: ModuleType) -> None:
    insert = offline_sql(module, "upgrade").split("VALUES", 1)[0]

    assert insert.strip() == (
        "INSERT INTO sources (name, feed_url, website_url, description, "
        "category_id, is_active)"
    )


def test_offline_downgrade_guards_references_then_deletes_only_seed_rows(
    module: ModuleType,
) -> None:
    sql = offline_sql(module, "downgrade")
    guard, delete = sql.split("END $$;", 1)

    assert guard.lstrip().startswith("DO $$ BEGIN IF")
    for table in ("user_sources", "article_sources", "source_fetch_logs"):
        assert f"FROM {table} r JOIN sources s" in guard
    assert "RAISE EXCEPTION" in guard
    delete = delete.strip()
    assert delete.startswith("DELETE FROM sources WHERE sources.feed_url IN (")
    for seed in module.SEED_SOURCES:
        assert f"'{seed['feed_url']}'" in delete  # colons survive (site:...)
    assert delete.count("', '") == 23  # exactly the 24 seed URLs
    assert "CASCADE" not in sql.upper() and "TRUNCATE" not in sql.upper()


def test_migration_does_not_import_application_code() -> None:
    source = MIGRATION_PATH.read_text(encoding="utf-8")

    assert "from app" not in source and "import app" not in source
    assert "httpx" not in source and "feedparser" not in source  # no network I/O
