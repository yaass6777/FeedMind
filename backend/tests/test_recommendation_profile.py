"""Unit tests for user interest profiles and inferred category interests (no I/O)."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import numpy as np
import pytest
from scipy import sparse

from app.models.enums import FeedbackType
from app.recommendation.profile import (
    INFERRED_INTEREST_MIN_ARTICLES,
    INFERRED_INTEREST_WINDOW,
    ArticleOpen,
    UserSignals,
    build_profile,
    content_profile_vector,
    inferred_category_ids,
    latest_opens,
)
from app.recommendation.vectors import (
    ArticleDocument,
    build_tfidf_index,
    cosine_score,
)

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
LIKE, DISLIKE, DISMISS = FeedbackType.LIKE, FeedbackType.DISLIKE, FeedbackType.DISMISS

INDEX = build_tfidf_index(
    [
        ArticleDocument(1, "Rocket launch to the moon", "NASA rocket mission"),
        ArticleDocument(2, "Moon rocket landing", None),
        ArticleDocument(3, "Football cup final", "League match tonight"),
        ArticleDocument(4, "Football transfer window", None),
        ArticleDocument(5, "Stock market rally", "Shares rise on earnings"),
        ArticleDocument(6, "The and of", None),  # no usable tokens: zero vector
        ArticleDocument(7, "Moon rocket landing", None),  # same text as 2
    ]
)


def opened(article_id: int, days_ago: float) -> ArticleOpen:
    return ArticleOpen(article_id, NOW - timedelta(days=days_ago))


def similarity(vector: sparse.csr_matrix | None, article_id: int) -> float:
    assert vector is not None
    return cosine_score(vector, INDEX.vector(article_id))


# --- inferred category interests: the threshold ----------------------------------------------

TECH, SPORT, MONEY = 10, 20, 30
CATEGORIES = {
    1: frozenset({TECH}),
    2: frozenset({TECH}),
    3: frozenset({TECH}),
    4: frozenset({TECH}),
    5: frozenset({TECH, SPORT}),
    6: frozenset({SPORT, MONEY}),
    7: frozenset({SPORT, MONEY}),
    8: frozenset({SPORT, MONEY}),
}


def test_threshold_constants_follow_the_specification() -> None:
    assert INFERRED_INTEREST_MIN_ARTICLES == 3
    assert timedelta(days=30) == INFERRED_INTEREST_WINDOW


def test_no_opens_means_no_inferred_interest() -> None:
    assert inferred_category_ids([], CATEGORIES, NOW) == frozenset()


def test_two_distinct_articles_do_not_activate_a_category() -> None:
    opens = [opened(1, 1), opened(2, 2)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == frozenset()


def test_three_distinct_articles_activate_a_category() -> None:
    opens = [opened(1, 1), opened(2, 2), opened(3, 3)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}


def test_more_than_three_distinct_articles_keep_it_active() -> None:
    opens = [opened(article_id, article_id) for article_id in (1, 2, 3, 4)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}


def test_repeated_opens_of_one_article_count_once() -> None:
    opens = [opened(1, days) for days in (1, 2, 3, 4, 5)] + [opened(2, 1)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == frozenset()


def test_an_article_counts_for_each_of_its_categories() -> None:
    opens = [opened(6, 1), opened(7, 2), opened(8, 3)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {SPORT, MONEY}


def test_a_multi_category_article_completes_only_categories_at_the_threshold() -> None:
    opens = [opened(1, 1), opened(2, 1), opened(5, 1)]  # 5 is TECH and SPORT

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}


def test_articles_without_categories_are_ignored() -> None:
    opens = [opened(1, 1), opened(2, 1), opened(99, 1)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == frozenset()


# --- inferred category interests: the rolling window -----------------------------------------


def test_opens_outside_the_window_do_not_count() -> None:
    opens = [opened(1, 31), opened(2, 45), opened(3, 365)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == frozenset()


def test_one_open_outside_the_window_leaves_the_category_inactive() -> None:
    opens = [opened(1, 1), opened(2, 29), opened(3, 31)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == frozenset()


@pytest.mark.parametrize(
    ("offset", "active"),
    [
        (timedelta(0), True),  # exactly 30 days ago: inside (>= window start)
        (timedelta(microseconds=-1), True),  # just inside
        (timedelta(microseconds=1), False),  # just outside
        (timedelta(seconds=1), False),
    ],
)
def test_window_boundary(offset: timedelta, active: bool) -> None:
    edge = NOW - INFERRED_INTEREST_WINDOW - offset
    opens = [opened(1, 1), opened(2, 1), ArticleOpen(3, edge)]

    expected = {TECH} if active else frozenset()
    assert inferred_category_ids(opens, CATEGORIES, NOW) == expected


def test_window_is_exactly_720_hours() -> None:
    edge = NOW - timedelta(hours=720)
    opens = [ArticleOpen(article_id, edge) for article_id in (1, 2, 3)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}
    assert inferred_category_ids(opens, CATEGORIES, NOW + timedelta(seconds=1)) == (
        frozenset()
    )


def test_the_most_recent_open_of_an_article_decides() -> None:
    opens = [opened(1, 40), opened(1, 2), opened(2, 1), opened(3, 1)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}


def test_opens_after_now_are_inside_the_window() -> None:
    opens = [opened(1, -1), opened(2, 0), opened(3, 1)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}


def test_time_zones_are_compared_as_instants() -> None:
    india = timezone(timedelta(hours=5, minutes=30))
    edge = (NOW - INFERRED_INTEREST_WINDOW).astimezone(india)
    opens = [opened(1, 1), opened(2, 1), ArticleOpen(3, edge)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        inferred_category_ids([], CATEGORIES, datetime(2026, 12, 8, 12, 0))


def test_latest_opens_keeps_each_article_once() -> None:
    opens = [opened(1, 5), opened(2, 3), opened(1, 1), opened(1, 9)]

    assert latest_opens(opens) == {1: NOW - timedelta(days=1), 2: NOW - timedelta(3)}


# --- open timestamps must be timezone-aware ---------------------------------------------------

NAIVE = datetime(2026, 12, 1, 12, 0)


def test_a_naive_open_timestamp_is_rejected() -> None:
    with pytest.raises(ValueError, match="opened_at must be a timezone-aware"):
        ArticleOpen(1, NAIVE)


def test_mixed_aware_and_naive_opens_are_rejected() -> None:
    def mixed() -> Iterator[ArticleOpen]:
        yield opened(1, 1)
        yield ArticleOpen(1, NAIVE)  # the same article: once a comparison error
        yield opened(2, 1)

    with pytest.raises(ValueError, match="opened_at"):
        inferred_category_ids(mixed(), CATEGORIES, NOW)
    with pytest.raises(ValueError, match="opened_at"):
        UserSignals(opens=tuple(mixed()))


def test_opens_in_different_time_zones_compare_as_instants() -> None:
    india = timezone(timedelta(hours=5, minutes=30))
    pacific = timezone(timedelta(hours=-8))
    earlier = (NOW - timedelta(hours=2)).astimezone(india)  # 15:30 on the clock
    later = NOW.astimezone(pacific)  # 04:00 on the clock, but two hours later
    opens = [ArticleOpen(1, later), ArticleOpen(1, earlier), opened(2, 3), opened(3, 4)]

    assert earlier.replace(tzinfo=None) > later.replace(tzinfo=None)
    assert latest_opens(opens)[1] == later
    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}


def test_aware_boundary_open_in_another_zone_still_counts() -> None:
    edge = (NOW - INFERRED_INTEREST_WINDOW).astimezone(timezone(timedelta(hours=-8)))
    opens = [opened(1, 1), opened(2, 1), ArticleOpen(3, edge)]

    assert inferred_category_ids(opens, CATEGORIES, NOW) == {TECH}
    later_now = NOW + timedelta(microseconds=1)
    assert inferred_category_ids(opens, CATEGORIES, later_now) == frozenset()


# --- content profile vector ----------------------------------------------------------------------


def test_no_positive_articles_means_no_content_profile() -> None:
    assert content_profile_vector(INDEX, positive_ids=[]) is None


def test_a_positive_article_points_the_profile_at_similar_articles() -> None:
    vector = content_profile_vector(INDEX, positive_ids=[1])

    assert vector is not None
    assert vector.shape == (1, len(INDEX.vocabulary))
    assert similarity(vector, 1) == pytest.approx(1.0)
    assert similarity(vector, 2) > 0.0
    assert similarity(vector, 3) == 0.0


def test_profile_is_sparse_and_non_negative() -> None:
    vector = content_profile_vector(INDEX, positive_ids=[1, 3], negative_ids=[2])

    assert vector is not None
    assert sparse.issparse(vector)
    assert vector.format == "csr"
    assert (vector.data > 0).all()


def test_each_positive_article_has_equal_influence() -> None:
    vector = content_profile_vector(INDEX, positive_ids=[1, 3])

    assert similarity(vector, 1) == pytest.approx(similarity(vector, 3))


def test_negative_articles_pull_the_profile_away() -> None:
    liked_only = content_profile_vector(INDEX, positive_ids=[1])
    with_dislike = content_profile_vector(INDEX, positive_ids=[1], negative_ids=[2])

    assert similarity(with_dislike, 2) < similarity(liked_only, 2)


def test_profile_is_the_clipped_difference_of_summed_vectors() -> None:
    vector = content_profile_vector(INDEX, positive_ids=[1, 3], negative_ids=[2, 4])

    dense = INDEX.vectors([1, 3]).toarray().sum(axis=0)
    dense -= INDEX.vectors([2, 4]).toarray().sum(axis=0)
    assert vector is not None
    np.testing.assert_allclose(vector.toarray()[0], np.maximum(dense, 0.0))


def test_terms_only_on_the_negative_side_are_dropped() -> None:
    vector = content_profile_vector(INDEX, positive_ids=[1], negative_ids=[2])

    assert vector is not None
    terms = {INDEX.vocabulary[column] for column in vector.indices}
    assert "landing" not in terms  # only in the disliked article
    assert {"launch", "nasa", "mission"} <= terms  # only in the liked one


def test_negatives_equal_to_the_positives_leave_no_profile() -> None:
    assert content_profile_vector(INDEX, positive_ids=[2], negative_ids=[7]) is None


def test_negatives_alone_give_no_profile() -> None:
    assert content_profile_vector(INDEX, positive_ids=[], negative_ids=[3]) is None


def test_articles_missing_from_the_index_are_skipped() -> None:
    with_missing = content_profile_vector(
        INDEX, positive_ids=[1, 99], negative_ids=[98]
    )
    without = content_profile_vector(INDEX, positive_ids=[1])

    assert with_missing is not None and without is not None
    np.testing.assert_array_equal(with_missing.toarray(), without.toarray())
    assert content_profile_vector(INDEX, positive_ids=[99]) is None


def test_zero_vectors_contribute_nothing() -> None:
    assert content_profile_vector(INDEX, positive_ids=[6]) is None


def test_an_empty_index_gives_no_profile() -> None:
    empty = build_tfidf_index([])
    stop_words_only = build_tfidf_index([ArticleDocument(1, "the and of", None)])

    assert content_profile_vector(empty, positive_ids=[1]) is None
    assert content_profile_vector(stop_words_only, positive_ids=[1]) is None


def test_an_article_cannot_be_positive_and_negative() -> None:
    with pytest.raises(ValueError, match="both"):
        content_profile_vector(INDEX, positive_ids=[1, 2], negative_ids=[2])


def test_content_profile_is_deterministic_and_order_independent() -> None:
    first = content_profile_vector(INDEX, positive_ids=[1, 3, 5], negative_ids=[4])
    second = content_profile_vector(INDEX, positive_ids=[5, 1, 3], negative_ids=[4])

    assert first is not None and second is not None
    np.testing.assert_array_equal(first.toarray(), second.toarray())
    np.testing.assert_array_equal(first.indices, second.indices)


# --- build_profile: one signal at a time ----------------------------------------------------------


def test_no_interaction_history_gives_an_empty_profile() -> None:
    profile = build_profile(UserSignals(), INDEX, NOW)

    assert profile.preferred_category_ids == frozenset()
    assert profile.inferred_category_ids == frozenset()
    assert profile.content_vector is None
    assert profile.excluded_article_ids == frozenset()
    assert profile.opened_article_ids == frozenset()


def test_opened_article_ids_cover_every_open_whatever_the_feedback() -> None:
    signals = UserSignals(
        feedback={1: LIKE, 2: DISLIKE, 3: DISMISS, 4: LIKE},
        opens=(opened(1, 1), opened(2, 1), opened(3, 40), opened(3, 1), opened(5, 2)),
    )

    profile = build_profile(signals, INDEX, NOW)

    assert profile.opened_article_ids == {1, 2, 3, 5}  # 4 was liked, not opened
    assert profile.excluded_article_ids == {2, 3}


def test_explicit_preferences_apply_immediately_without_a_threshold() -> None:
    profile = build_profile(
        UserSignals(preferred_category_ids=frozenset({SPORT, MONEY})), INDEX, NOW
    )

    assert profile.preferred_category_ids == {SPORT, MONEY}
    assert profile.inferred_category_ids == frozenset()
    assert profile.content_vector is None


def test_preferences_and_inferred_interests_are_kept_apart() -> None:
    signals = UserSignals(
        preferred_category_ids=frozenset({SPORT}),
        opens=(opened(1, 1), opened(2, 1)),
        article_categories=CATEGORIES,
    )

    profile = build_profile(signals, INDEX, NOW)

    assert profile.preferred_category_ids == {SPORT}
    assert profile.inferred_category_ids == frozenset()  # only 2 TECH opens


def test_a_like_is_an_immediate_positive_content_signal() -> None:
    profile = build_profile(UserSignals(feedback={1: LIKE}), INDEX, NOW)

    assert similarity(profile.content_vector, 2) > 0.0
    assert similarity(profile.content_vector, 3) == 0.0
    assert profile.inferred_category_ids == frozenset()  # likes are not opens
    assert profile.excluded_article_ids == frozenset()


def test_opened_articles_are_a_positive_content_signal() -> None:
    profile = build_profile(UserSignals(opens=(opened(3, 100),)), INDEX, NOW)

    assert similarity(profile.content_vector, 4) > 0.0
    assert similarity(profile.content_vector, 1) == 0.0


def test_opened_articles_feed_inferred_interests() -> None:
    signals = UserSignals(
        opens=(opened(1, 1), opened(2, 2), opened(3, 3)),
        article_categories=CATEGORIES,
    )

    assert build_profile(signals, INDEX, NOW).inferred_category_ids == {TECH}


def test_a_like_and_an_open_of_one_article_count_once() -> None:
    both = build_profile(
        UserSignals(feedback={1: LIKE}, opens=(opened(1, 1),)), INDEX, NOW
    )
    like_only = build_profile(UserSignals(feedback={1: LIKE}), INDEX, NOW)

    assert both.content_vector is not None and like_only.content_vector is not None
    np.testing.assert_array_equal(
        both.content_vector.toarray(), like_only.content_vector.toarray()
    )


def test_a_dislike_is_excluded_and_negative() -> None:
    profile = build_profile(UserSignals(feedback={1: LIKE, 2: DISLIKE}), INDEX, NOW)
    liked_only = build_profile(UserSignals(feedback={1: LIKE}), INDEX, NOW)

    assert profile.excluded_article_ids == {2}
    assert similarity(profile.content_vector, 2) < similarity(
        liked_only.content_vector, 2
    )


def test_a_dislike_alone_excludes_but_gives_no_content_profile() -> None:
    profile = build_profile(UserSignals(feedback={3: DISLIKE}), INDEX, NOW)

    assert profile.excluded_article_ids == {3}
    assert profile.content_vector is None


def test_a_dislike_overrides_an_open_of_the_same_article() -> None:
    profile = build_profile(
        UserSignals(feedback={3: DISLIKE}, opens=(opened(3, 1),)), INDEX, NOW
    )

    assert profile.content_vector is None  # negative only, nothing positive left
    assert profile.excluded_article_ids == {3}


def test_a_dismissal_only_excludes_the_article() -> None:
    profile = build_profile(UserSignals(feedback={3: DISMISS}), INDEX, NOW)

    assert profile.excluded_article_ids == {3}
    assert profile.content_vector is None  # not a negative signal either


def test_a_dismissal_keeps_the_open_signal_and_the_category() -> None:
    signals = UserSignals(
        feedback={3: DISMISS},
        opens=(opened(1, 1), opened(2, 1), opened(3, 1)),
        article_categories=CATEGORIES,
    )

    profile = build_profile(signals, INDEX, NOW)

    assert profile.excluded_article_ids == {3}
    assert profile.inferred_category_ids == {TECH}
    assert similarity(profile.content_vector, 4) > 0.0  # article 3's open counts


def test_inferred_interests_count_opens_whatever_the_feedback() -> None:
    """Spec 11.7 counts opens; a dislike rejects the article, not its category."""
    signals = UserSignals(
        feedback={1: DISLIKE},
        opens=(opened(1, 1), opened(2, 1), opened(3, 1)),
        article_categories=CATEGORIES,
    )

    assert build_profile(signals, INDEX, NOW).inferred_category_ids == {TECH}


# --- build_profile: combinations and determinism --------------------------------------------------


def test_multiple_positive_and_negative_interactions() -> None:
    signals = UserSignals(
        preferred_category_ids=frozenset({MONEY}),
        feedback={1: LIKE, 4: DISLIKE, 5: DISMISS, 6: LIKE},
        opens=(opened(3, 2), opened(2, 3), opened(4, 1)),
        article_categories=CATEGORIES,
    )

    profile = build_profile(signals, INDEX, NOW)

    assert profile.preferred_category_ids == {MONEY}
    assert profile.inferred_category_ids == {TECH}  # 2, 3 and 4 were opened
    assert profile.excluded_article_ids == {4, 5}
    expected = content_profile_vector(
        INDEX, positive_ids=[1, 2, 3, 6], negative_ids=[4]
    )
    assert expected is not None and profile.content_vector is not None
    np.testing.assert_array_equal(profile.content_vector.toarray(), expected.toarray())


def test_profile_construction_is_deterministic() -> None:
    signals = UserSignals(
        preferred_category_ids=frozenset({SPORT}),
        feedback={1: LIKE, 4: DISLIKE},
        opens=(opened(3, 2), opened(2, 3), opened(5, 1)),
        article_categories=CATEGORIES,
    )
    reordered = UserSignals(
        preferred_category_ids=frozenset({SPORT}),
        feedback={4: DISLIKE, 1: LIKE},
        opens=(opened(5, 1), opened(2, 3), opened(3, 2)),
        article_categories=CATEGORIES,
    )

    first, second = (build_profile(s, INDEX, NOW) for s in (signals, reordered))

    assert first.inferred_category_ids == second.inferred_category_ids == {TECH}
    assert first.excluded_article_ids == second.excluded_article_ids
    assert first.content_vector is not None and second.content_vector is not None
    np.testing.assert_array_equal(
        first.content_vector.toarray(), second.content_vector.toarray()
    )
