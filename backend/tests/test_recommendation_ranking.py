"""Unit tests for recency, hybrid scoring, ranking and cold start (no I/O)."""

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from itertools import product
from typing import Any

import pytest

from app.models.enums import FeedbackType
from app.recommendation.profile import (
    ArticleOpen,
    UserProfile,
    UserSignals,
    build_profile,
)
from app.recommendation.ranking import (
    CONTENT_WEIGHT,
    INFERRED_WEIGHT,
    PREFERENCE_WEIGHT,
    RECENCY_DECAY_PER_DAY,
    RECENCY_HALF_LIFE_DAYS,
    RECENCY_WEIGHT,
    Candidate,
    Ranking,
    RankingMode,
    ScoreComponents,
    hybrid_score,
    rank_candidates,
    recency_score,
)
from app.recommendation.vectors import ArticleDocument, build_tfidf_index

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
TECH, SPORT, MONEY = 10, 20, 30

INDEX = build_tfidf_index(
    [
        ArticleDocument(1, "Rocket launch to the moon", "NASA rocket mission"),
        ArticleDocument(2, "Moon rocket landing", None),
        ArticleDocument(3, "Football cup final", "League match tonight"),
        ArticleDocument(4, "Football transfer window", None),
        ArticleDocument(5, "Stock market rally", "Shares rise on earnings"),
        ArticleDocument(6, "Market shares fall", None),
    ]
)
CATEGORIES = {1: TECH, 2: TECH, 3: SPORT, 4: SPORT, 5: MONEY, 6: MONEY}


def days_ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


def candidate(article_id: int, age_days: float | None) -> Candidate:
    published = None if age_days is None else days_ago(age_days)
    return Candidate(article_id, published, frozenset({CATEGORIES.get(article_id, 0)}))


def ids(ranking: Ranking) -> list[int]:
    return [item.article_id for item in ranking.articles]


def profile_for(**signals: Any) -> UserProfile:
    return build_profile(UserSignals(**signals), INDEX, NOW)


# --- recency -----------------------------------------------------------------------------------


def test_lambda_gives_a_fourteen_day_half_life() -> None:
    assert RECENCY_HALF_LIFE_DAYS == 14.0
    assert RECENCY_DECAY_PER_DAY == pytest.approx(math.log(2) / 14)


def test_a_newly_published_article_scores_one() -> None:
    assert recency_score(NOW, NOW) == 1.0


def test_an_article_fourteen_days_old_scores_one_half() -> None:
    assert recency_score(days_ago(14), NOW) == pytest.approx(0.5)


@pytest.mark.parametrize(
    ("age", "expected"),
    [(7, 2**-0.5), (28, 0.25), (42, 0.125), (1, 2 ** (-1 / 14))],
)
def test_older_articles_decay_exponentially(age: float, expected: float) -> None:
    assert recency_score(days_ago(age), NOW) == pytest.approx(expected)


def test_a_very_old_article_scores_near_zero_but_not_below() -> None:
    score = recency_score(days_ago(3650), NOW)

    assert 0.0 <= score < 1e-50


def test_a_missing_publication_date_scores_zero() -> None:
    assert recency_score(None, NOW) == 0.0


@pytest.mark.parametrize("ahead", [timedelta(seconds=1), timedelta(days=3)])
def test_a_future_publication_date_scores_as_new(ahead: timedelta) -> None:
    assert recency_score(NOW + ahead, NOW) == 1.0


def test_recency_stays_within_zero_and_one_and_never_increases_with_age() -> None:
    ages = [-30, -1, 0, 0.001, 1, 13.9, 14, 100, 1000, 100_000]

    scores = [recency_score(days_ago(age), NOW) for age in ages]

    assert all(0.0 <= score <= 1.0 for score in scores)
    assert scores == sorted(scores, reverse=True)


def test_recency_compares_instants_across_time_zones() -> None:
    india = timezone(timedelta(hours=5, minutes=30))

    assert recency_score(days_ago(14).astimezone(india), NOW) == pytest.approx(0.5)


def test_naive_datetimes_are_rejected() -> None:
    naive = datetime(2026, 12, 1, 12, 0)

    with pytest.raises(ValueError, match="published_at"):
        recency_score(naive, NOW)
    with pytest.raises(ValueError, match="now"):
        recency_score(NOW, naive)


# --- hybrid score --------------------------------------------------------------------------------


def test_fixed_global_coefficients() -> None:
    assert (CONTENT_WEIGHT, PREFERENCE_WEIGHT, INFERRED_WEIGHT, RECENCY_WEIGHT) == (
        0.50,
        0.20,
        0.20,
        0.10,
    )
    assert CONTENT_WEIGHT + PREFERENCE_WEIGHT + INFERRED_WEIGHT + RECENCY_WEIGHT == (
        pytest.approx(1.0)
    )


def test_score_with_every_signal_available() -> None:
    components = ScoreComponents(content=0.8, preference=1.0, inferred=0.0, recency=0.5)

    assert hybrid_score(components) == pytest.approx(0.5 * 0.8 + 0.2 + 0.0 + 0.05)


def test_unavailable_inferred_interest_is_renormalized_away() -> None:
    components = ScoreComponents(
        content=0.8, preference=1.0, inferred=None, recency=0.5
    )

    expected = (0.5 * 0.8 + 0.2 * 1.0 + 0.1 * 0.5) / (0.5 + 0.2 + 0.1)
    assert hybrid_score(components) == pytest.approx(expected)


def test_unavailable_content_is_renormalized_away() -> None:
    components = ScoreComponents(
        content=None, preference=1.0, inferred=1.0, recency=0.5
    )

    assert hybrid_score(components) == pytest.approx((0.2 + 0.2 + 0.05) / 0.5)


def test_without_behavioral_signals_preferences_and_recency_share_the_weight() -> None:
    components = ScoreComponents(
        content=None, preference=1.0, inferred=None, recency=0.5
    )

    assert hybrid_score(components) == pytest.approx((0.2 + 0.05) / 0.3)


def test_recency_alone_is_the_score() -> None:
    components = ScoreComponents(
        content=None, preference=None, inferred=None, recency=0.3
    )

    assert hybrid_score(components) == pytest.approx(0.3)


def test_unavailable_signals_are_not_treated_as_zero() -> None:
    missing = ScoreComponents(content=None, preference=1.0, inferred=None, recency=1.0)
    zero = ScoreComponents(content=0.0, preference=1.0, inferred=0.0, recency=1.0)

    assert hybrid_score(missing) == pytest.approx(1.0)
    assert hybrid_score(zero) == pytest.approx(0.3)


@pytest.mark.parametrize(
    "available", list(product([True, False], repeat=3)), ids=lambda flags: str(flags)
)
def test_renormalized_coefficients_always_sum_to_one(
    available: tuple[bool, bool, bool],
) -> None:
    def value(flag: bool, number: float) -> float | None:
        return number if flag else None

    content, preference, inferred = available
    ones = ScoreComponents(
        value(content, 1.0), value(preference, 1.0), value(inferred, 1.0), 1.0
    )
    zeros = ScoreComponents(
        value(content, 0.0), value(preference, 0.0), value(inferred, 0.0), 0.0
    )

    assert hybrid_score(ones) == pytest.approx(1.0)
    assert hybrid_score(ones) <= 1.0
    assert hybrid_score(zeros) == 0.0


@pytest.mark.parametrize(
    "field", ["content", "preference", "inferred", "recency"], ids=str
)
@pytest.mark.parametrize("bad", [-0.01, 1.01, math.nan])
def test_components_outside_zero_and_one_are_rejected(field: str, bad: float) -> None:
    values = {"content": 0.5, "preference": 0.5, "inferred": 0.5, "recency": 0.5}
    values[field] = bad

    with pytest.raises(ValueError, match=field):
        ScoreComponents(**values)


# --- ranking: cold start ------------------------------------------------------------------------


def test_new_user_without_preferences_gets_the_chronological_order() -> None:
    candidates = [
        candidate(1, 3),
        candidate(2, None),
        candidate(3, 1),
        candidate(4, 1),  # same date as 3: higher id first
        candidate(5, None),
        candidate(6, 10),
    ]

    ranking = rank_candidates(profile_for(), candidates, INDEX, NOW)

    assert ranking.mode is RankingMode.CHRONOLOGICAL
    assert ids(ranking) == [4, 3, 1, 6, 5, 2]


def test_chronological_fallback_reports_recency_only() -> None:
    ranking = rank_candidates(profile_for(), [candidate(1, 14)], INDEX, NOW)

    (item,) = ranking.articles
    assert item.components == ScoreComponents(None, None, None, item.score)
    assert item.score == pytest.approx(0.5)


def test_new_user_with_preferences_sees_selected_categories_first() -> None:
    candidates = [candidate(article_id, article_id) for article_id in range(1, 7)]
    profile = profile_for(preferred_category_ids=frozenset({MONEY}))

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert ranking.mode is RankingMode.PERSONALIZED
    assert ids(ranking) == [5, 6, 1, 2, 3, 4]
    first = ranking.articles[0]
    assert first.components.content is None
    assert first.components.inferred is None
    assert first.components.preference == 1.0


def test_no_interaction_history_skips_behavioral_personalization() -> None:
    profile = profile_for(preferred_category_ids=frozenset({TECH}))

    ranking = rank_candidates(profile, [candidate(1, 1)], INDEX, NOW)

    components = ranking.articles[0].components
    assert components.content is None
    assert components.inferred is None


def test_behavioral_history_personalizes_the_ranking() -> None:
    profile = profile_for(feedback={1: FeedbackType.LIKE})
    candidates = [candidate(2, 20), candidate(3, 0), candidate(5, 0)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert ranking.mode is RankingMode.PERSONALIZED
    assert ids(ranking) == [2, 5, 3]  # similar but older first; then by recency
    assert ranking.articles[0].components.content > 0.0


def test_inferred_interest_lifts_its_category() -> None:
    opens = tuple(ArticleOpen(article_id, days_ago(1)) for article_id in (91, 92, 93))
    profile = profile_for(
        opens=opens, article_categories={a: frozenset({SPORT}) for a in (91, 92, 93)}
    )
    candidates = [candidate(1, 0), candidate(3, 5)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert profile.inferred_category_ids == {SPORT}
    assert ids(ranking) == [3, 1]
    assert ranking.articles[0].components.inferred == 1.0


def test_empty_candidates_give_an_empty_ranking() -> None:
    assert rank_candidates(profile_for(), [], INDEX, NOW).articles == ()


# --- ranking: signals together ----------------------------------------------------------------------


def test_multiple_active_signals_combine_with_the_fixed_coefficients() -> None:
    opens = tuple(ArticleOpen(a, days_ago(2)) for a in (1, 91, 92))
    profile = profile_for(
        preferred_category_ids=frozenset({MONEY}),
        opens=opens,
        article_categories={
            1: frozenset({TECH}),
            91: frozenset({TECH}),
            92: frozenset({TECH}),
        },
    )
    candidates = [candidate(2, 0), candidate(5, 14), candidate(3, 0)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)
    by_id = {item.article_id: item for item in ranking.articles}

    two = by_id[2].components
    assert two.preference == 0.0 and two.inferred == 1.0 and two.recency == 1.0
    assert by_id[2].score == pytest.approx(0.5 * two.content + 0.2 + 0.1)
    five = by_id[5].components
    assert five.content == 0.0 and five.preference == 1.0 and five.inferred == 0.0
    assert by_id[5].score == pytest.approx(0.2 + 0.1 * 0.5)
    assert by_id[3].score == pytest.approx(0.1)
    assert ids(ranking) == [2, 5, 3]


def test_disliked_and_dismissed_articles_are_excluded() -> None:
    profile = profile_for(
        feedback={
            1: FeedbackType.LIKE,
            2: FeedbackType.DISLIKE,
            3: FeedbackType.DISMISS,
        }
    )
    candidates = [candidate(a, a) for a in (1, 2, 3, 4)]

    assert ids(rank_candidates(profile, candidates, INDEX, NOW)) == [1, 4]


def test_exclusions_apply_in_the_chronological_fallback_too() -> None:
    profile = profile_for(feedback={2: FeedbackType.DISMISS, 3: FeedbackType.DISLIKE})
    candidates = [candidate(a, a) for a in (1, 2, 3, 4)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert ranking.mode is RankingMode.CHRONOLOGICAL
    assert ids(ranking) == [1, 4]


def test_a_candidate_outside_the_index_has_zero_content() -> None:
    profile = profile_for(feedback={1: FeedbackType.LIKE})

    ranking = rank_candidates(profile, [candidate(99, 0), candidate(2, 0)], INDEX, NOW)

    by_id = {item.article_id: item.components for item in ranking.articles}
    assert by_id[99].content == 0.0
    assert by_id[2].content > 0.0


def test_equal_scores_fall_back_to_chronological_order() -> None:
    profile = profile_for(preferred_category_ids=frozenset({MONEY}))
    same_time = [candidate(3, 1), candidate(4, 1), candidate(1, 1)]

    assert ids(rank_candidates(profile, same_time, INDEX, NOW)) == [4, 3, 1]


def test_scores_stay_within_zero_and_one() -> None:
    profile = profile_for(
        preferred_category_ids=frozenset({TECH}),
        feedback={1: FeedbackType.LIKE},
        opens=tuple(ArticleOpen(a, days_ago(1)) for a in (2, 91, 92)),
        article_categories={a: frozenset({TECH}) for a in (2, 91, 92)},
    )
    candidates = [
        candidate(a, age) for a, age in zip(range(1, 7), (-2, 0, 1, 30, 400, None))
    ]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert len(ranking.articles) == 6
    assert all(0.0 <= item.score <= 1.0 for item in ranking.articles)


def test_ranking_is_deterministic_and_independent_of_candidate_order() -> None:
    profile = profile_for(
        preferred_category_ids=frozenset({SPORT}), feedback={1: FeedbackType.LIKE}
    )
    candidates = [
        candidate(a, age) for a, age in zip(range(1, 7), (5, 1, 1, 9, None, 3))
    ]

    first = rank_candidates(profile, candidates, INDEX, NOW)
    second = rank_candidates(profile, list(reversed(candidates)), INDEX, NOW)

    assert first == second


# --- opened articles are deprioritized (FR-39) ------------------------------------------


def opens_of(*article_ids: int, days: float = 1) -> tuple[ArticleOpen, ...]:
    return tuple(ArticleOpen(article_id, days_ago(days)) for article_id in article_ids)


def without_opens(profile: UserProfile) -> UserProfile:
    """The same profile, but ranking as if nothing had been opened."""
    return replace(profile, opened_article_ids=frozenset())


def test_unopened_candidates_rank_before_opened_ones() -> None:
    profile = profile_for(preferred_category_ids=frozenset({MONEY}), opens=opens_of(5))
    candidates = [candidate(5, 0), candidate(3, 9), candidate(1, 30)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    by_id = {item.article_id: item for item in ranking.articles}
    assert ranking.mode is RankingMode.PERSONALIZED
    assert ids(ranking) == [3, 1, 5]
    # A grouping, not a penalty: the opened article keeps the best score.
    assert by_id[5].score > by_id[3].score > by_id[1].score


def test_each_group_keeps_the_hybrid_order() -> None:
    profile = profile_for(
        preferred_category_ids=frozenset({SPORT}), opens=opens_of(1, 2, 6)
    )
    candidates = [
        candidate(article_id, age)
        for article_id, age in zip(range(1, 7), (0, 3, 2, 1, 0, 5), strict=True)
    ]

    grouped = rank_candidates(profile, candidates, INDEX, NOW)
    ungrouped = rank_candidates(without_opens(profile), candidates, INDEX, NOW)

    opened = profile.opened_article_ids
    expected = [i for i in ids(ungrouped) if i not in opened] + [
        i for i in ids(ungrouped) if i in opened
    ]
    assert ids(grouped) == expected
    assert set(ids(grouped)[:3]) == {3, 4, 5}
    assert set(grouped.articles) == set(ungrouped.articles)  # same scores
    for group in (grouped.articles[:3], grouped.articles[3:]):
        scores = [item.score for item in group]
        assert scores == sorted(scores, reverse=True)


def test_equal_scores_in_the_opened_group_fall_back_to_chronological_order() -> None:
    # Opened articles outside the index: no content signal, so 95-97 tie.
    profile = profile_for(
        preferred_category_ids=frozenset({MONEY}), opens=opens_of(95, 96, 97)
    )
    candidates = [candidate(a, 1) for a in (95, 97, 96)] + [candidate(5, 9)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert profile.content_vector is None
    assert len({item.score for item in ranking.articles[1:]}) == 1
    assert ids(ranking) == [5, 97, 96, 95]


def test_a_liked_and_opened_article_is_opened_but_its_like_still_counts() -> None:
    profile = profile_for(feedback={1: FeedbackType.LIKE}, opens=opens_of(1))
    liked_only = profile_for(feedback={1: FeedbackType.LIKE})
    candidates = [candidate(1, 0), candidate(2, 5), candidate(3, 0)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    by_id = {item.article_id: item.components for item in ranking.articles}
    assert ids(ranking) == [2, 3, 1]
    assert by_id[2].content > 0.0  # the like still points the profile at 2
    assert by_id[1].content == pytest.approx(1.0)
    assert profile.content_vector is not None
    assert (profile.content_vector != liked_only.content_vector).nnz == 0


def test_chronological_fallback_puts_opened_articles_last() -> None:
    # Opened articles outside the index: no content profile, too few opens for
    # an inferred interest, no preferences, so there is nothing to personalize.
    profile = profile_for(opens=opens_of(97, 98))
    candidates = [
        candidate(97, 0),
        candidate(3, 2),
        candidate(98, 1),
        candidate(4, None),
        candidate(5, 5),
    ]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert profile.content_vector is None
    assert profile.inferred_category_ids == frozenset()
    assert ranking.mode is RankingMode.CHRONOLOGICAL
    assert ids(ranking) == [3, 5, 4, 97, 98]


def test_chronological_fallback_keeps_chronological_order_in_each_group() -> None:
    profile = profile_for(opens=opens_of(95, 96, 97))  # three opens, no categories
    candidates = [
        candidate(a, age)
        for a, age in ((95, 3), (96, None), (97, 1), (1, 4), (2, None), (3, 0))
    ]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)
    plain = rank_candidates(without_opens(profile), candidates, INDEX, NOW)

    assert ranking.mode is plain.mode is RankingMode.CHRONOLOGICAL
    assert ids(plain) == [3, 97, 95, 1, 96, 2]
    assert ids(ranking) == [3, 1, 2, 97, 95, 96]


def test_opened_articles_with_a_dislike_or_dismissal_stay_excluded() -> None:
    profile = profile_for(
        feedback={
            1: FeedbackType.DISLIKE,
            2: FeedbackType.DISMISS,
            5: FeedbackType.LIKE,
        },
        opens=opens_of(1, 2, 5),
    )
    candidates = [candidate(a, a) for a in range(1, 7)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert ranking.mode is RankingMode.PERSONALIZED
    assert 1 not in ids(ranking) and 2 not in ids(ranking)
    assert ids(ranking)[-1] == 5


def test_exclusions_with_opens_apply_in_the_chronological_fallback() -> None:
    profile = profile_for(
        feedback={97: FeedbackType.DISMISS, 98: FeedbackType.DISLIKE},
        opens=opens_of(97, 98, 99),
    )
    candidates = [candidate(a, 1) for a in (97, 98, 99)] + [candidate(3, 2)]

    ranking = rank_candidates(profile, candidates, INDEX, NOW)

    assert ranking.mode is RankingMode.CHRONOLOGICAL
    assert ids(ranking) == [3, 99]


def test_duplicate_candidates_are_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate candidate article id 1"):
        rank_candidates(profile_for(), [candidate(1, 1), candidate(1, 2)], INDEX, NOW)


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError, match="now"):
        rank_candidates(profile_for(), [], INDEX, datetime(2026, 12, 8))
