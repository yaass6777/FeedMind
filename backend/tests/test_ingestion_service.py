"""Pure rules of the ingestion service: entry selection and de-duplication.

No database and no network; the transaction flow is covered by
``test_postgres_ingestion_service.py``.
"""

from datetime import UTC, datetime, timedelta

from app.ingestion.parser import ParsedEntry
from app.services.ingestion import (
    MAX_ENTRIES_PER_FETCH,
    deduplicate_entries,
    select_entries,
)

BASE = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def entry(
    name: str, *, hours: int | None = None, guid: str | None = None, url: str = ""
) -> ParsedEntry:
    link = url or f"https://news.example.com/{name}"
    return ParsedEntry(
        title=name,
        original_url=link,
        canonical_url=link,
        description=None,
        author=None,
        published_at=None if hours is None else BASE + timedelta(hours=hours),
        external_guid=guid,
    )


def titles(entries: list[ParsedEntry]) -> list[str]:
    return [item.title for item in entries]


def test_the_cap_is_one_hundred() -> None:
    assert MAX_ENTRIES_PER_FETCH == 100


def test_entries_are_ordered_newest_first_with_undated_last() -> None:
    entries = [
        entry("undated-1"),
        entry("old", hours=1),
        entry("new", hours=3),
        entry("undated-2"),
        entry("middle", hours=2),
    ]

    assert titles(select_entries(entries)) == [
        "new",
        "middle",
        "old",
        "undated-1",
        "undated-2",
    ]


def test_equal_dates_and_undated_entries_keep_feed_order() -> None:
    entries = [
        entry("u-b"),
        entry("same-b", hours=5),
        entry("u-a"),
        entry("same-a", hours=5),
        entry("newer", hours=6),
        entry("same-c", hours=5),
    ]

    assert titles(select_entries(entries)) == [
        "newer",
        "same-b",
        "same-a",
        "same-c",
        "u-b",
        "u-a",
    ]


def test_the_newest_hundred_are_kept_whatever_their_feed_position() -> None:
    # Oldest first in the feed, so "first 100" and "newest 100" differ.
    entries = [entry(f"e{hour}", hours=hour) for hour in range(130)]

    selected = select_entries(entries)

    assert len(selected) == 100
    assert titles(selected) == [f"e{hour}" for hour in range(129, 29, -1)]


def test_undated_entries_only_fill_the_room_left_by_dated_ones() -> None:
    undated = [entry(f"u{index}") for index in range(10)]
    dated = [entry(f"d{hour}", hours=hour) for hour in range(95)]

    selected = select_entries(undated + dated)

    assert len(selected) == 100
    assert titles(selected)[95:] == ["u0", "u1", "u2", "u3", "u4"]


def test_a_feed_without_dates_keeps_its_first_hundred_entries() -> None:
    entries = [entry(f"u{index}") for index in range(120)]

    assert titles(select_entries(entries)) == [f"u{index}" for index in range(100)]


def test_selection_does_not_modify_its_input() -> None:
    entries = (entry("a", hours=1), entry("b", hours=2))

    select_entries(entries)

    assert titles(list(entries)) == ["a", "b"]


def test_a_repeated_guid_keeps_the_first_occurrence() -> None:
    entries = [entry("first", guid="g"), entry("second", guid="g")]

    assert titles(deduplicate_entries(entries)) == ["first"]


def test_a_repeated_canonical_url_keeps_the_first_occurrence() -> None:
    entries = [
        entry("first", url="https://news.example.com/x", guid="a"),
        entry("second", url="https://news.example.com/x", guid="b"),
        entry("third", url="https://news.example.com/x"),
    ]

    assert titles(deduplicate_entries(entries)) == ["first"]


def test_entries_without_a_guid_are_not_duplicates_of_each_other() -> None:
    entries = [entry("a"), entry("b"), entry("c")]

    assert titles(deduplicate_entries(entries)) == ["a", "b", "c"]


def test_a_dropped_entry_does_not_reserve_its_other_identifier() -> None:
    entries = [
        entry("kept", guid="g1"),
        entry("dropped", guid="g1", url="https://news.example.com/shared"),
        entry("also-kept", guid="g2", url="https://news.example.com/shared"),
    ]

    assert titles(deduplicate_entries(entries)) == ["kept", "also-kept"]
