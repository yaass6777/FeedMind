"""Recommendation inputs and ranking against real PostgreSQL (opt-in).

feedmind_test only. Everything runs inside the ``test_db`` fixture's
always-rolled-back transaction; setup helpers commit, which only releases the
session's SAVEPOINT. Existing articles are deleted and the seeded sources
deactivated first (rolled back too), so each test controls its articles. The
seeded categories 1-8 are used as they are.
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from itertools import count

import pytest
from conftest import statements_during
from sqlalchemy import Connection, select, text
from sqlalchemy.orm import Session

from app.models import (
    Article,
    ArticleCategory,
    ArticleSource,
    Feedback,
    FeedbackType,
    ReadingHistory,
    Source,
    User,
    UserPreference,
    UserSource,
)
from app.recommendation.profile import build_profile
from app.recommendation.ranking import Ranking, RankingMode
from app.recommendation.vectors import TfidfIndex, build_tfidf_index
from app.repositories import article_read as article_read_repository
from app.repositories import feedback as feedback_repository
from app.repositories import reading_history as reading_history_repository
from app.services import article as article_service
from app.services import recommendation as recommendation_service

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
TECH, PROGRAMMING, AI = 1, 2, 3
_sequence = count(1)


@pytest.fixture
def session(test_db: Connection) -> Iterator[Session]:
    test_db.execute(text("DELETE FROM articles"))
    test_db.execute(text("UPDATE sources SET is_active = false"))
    with Session(bind=test_db, join_transaction_mode="create_savepoint") as session:
        yield session


# --- Builders ---------------------------------------------------------------------------


def make_user(session: Session) -> User:
    token = next(_sequence)
    user = User(
        name=f"Reader {token}",
        email=f"recommend-{token}@example.com",
        password_hash="not-a-real-hash",
    )
    session.add(user)
    session.commit()
    return user


def make_source(session: Session) -> Source:
    token = next(_sequence)
    source = Source(
        name=f"Source {token}",
        feed_url=f"https://feeds.example.com/recommend/{token}/rss",
        category_id=TECH,
    )
    session.add(source)
    session.commit()
    return source


def make_article(
    session: Session,
    title: str,
    *,
    days_old: float | None = 0,
    sources: tuple[Source, ...] = (),
    categories: tuple[int, ...] = (),
) -> Article:
    token = next(_sequence)
    url = f"https://news.example.com/{token}"
    article = Article(
        canonical_url=url,
        original_url=url,
        title=title,
        published_at=None if days_old is None else NOW - timedelta(days=days_old),
    )
    session.add(article)
    session.flush()
    for source in sources:
        session.add(ArticleSource(article_id=article.id, source_id=source.id))
    for category_id in categories:
        session.add(ArticleCategory(article_id=article.id, category_id=category_id))
    session.commit()
    return article


def follow(session: Session, user: User, *sources: Source) -> None:
    for source in sources:
        session.add(UserSource(user_id=user.id, source_id=source.id))
    session.commit()


def prefer(session: Session, user: User, *category_ids: int) -> None:
    for category_id in category_ids:
        session.add(UserPreference(user_id=user.id, category_id=category_id))
    session.commit()


def give_feedback(
    session: Session, user: User, article: Article, kind: FeedbackType
) -> None:
    session.add(Feedback(user_id=user.id, article_id=article.id, feedback_type=kind))
    session.commit()


def open_article(
    session: Session, user: User, article: Article, *, days_ago: float = 1
) -> None:
    opened = NOW - timedelta(days=days_ago)
    session.add(
        ReadingHistory(
            user_id=user.id,
            article_id=article.id,
            first_opened_at=opened,
            last_opened_at=opened,
        )
    )
    session.commit()


def mark_read_only(session: Session, user: User, article: Article) -> None:
    session.add(
        ReadingHistory(
            user_id=user.id, article_id=article.id, is_read=True, read_at=NOW
        )
    )
    session.commit()


def current_index(session: Session) -> TfidfIndex:
    return build_tfidf_index(session.scalars(select(Article)).all())


def rank(session: Session, user: User) -> Ranking:
    return recommendation_service.rank_for_user(
        session, user_id=user.id, index=current_index(session), now=NOW
    )


def ranked_titles(session: Session, ranking: Ranking) -> list[str]:
    titles = {
        row.id: row.title for row in session.execute(select(Article.id, Article.title))
    }
    return [titles[item.article_id] for item in ranking.articles]


@pytest.fixture
def reader(session: Session) -> User:
    return make_user(session)


@pytest.fixture
def other(session: Session) -> User:
    return make_user(session)


# --- Repository queries -----------------------------------------------------------------


def test_feedback_types_are_listed_for_the_user_only(
    session: Session, reader: User, other: User
) -> None:
    liked, disliked = make_article(session, "a"), make_article(session, "b")
    give_feedback(session, reader, liked, FeedbackType.LIKE)
    give_feedback(session, reader, disliked, FeedbackType.DISLIKE)
    give_feedback(session, other, liked, FeedbackType.DISMISS)

    assert feedback_repository.list_types_for_user(session, user_id=reader.id) == {
        liked.id: FeedbackType.LIKE,
        disliked.id: FeedbackType.DISLIKE,
    }


def test_opens_leave_out_rows_that_were_only_marked_read(
    session: Session, reader: User, other: User
) -> None:
    opened, read_only = make_article(session, "a"), make_article(session, "b")
    open_article(session, reader, opened, days_ago=2)
    mark_read_only(session, reader, read_only)
    open_article(session, other, read_only)

    opens = reading_history_repository.list_opens_for_user(session, user_id=reader.id)

    assert opens == [(opened.id, NOW - timedelta(days=2))]


def test_category_ids_by_article(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = make_article(session, "a", categories=(TECH, AI))
    one = make_article(session, "b", categories=(AI,))
    none = make_article(session, "c")
    monkeypatch.setattr(article_read_repository, "LOOKUP_CHUNK_SIZE", 1)

    found = article_read_repository.category_ids_by_article(
        session, article_ids=[none.id, one.id, both.id, one.id]
    )

    assert found == {both.id: {TECH, AI}, one.id: {AI}}
    assert (
        article_read_repository.category_ids_by_article(session, article_ids=[]) == {}
    )


def test_candidates_are_followed_articles_once_without_dismissed_ones(
    session: Session, reader: User
) -> None:
    one, two, unfollowed = (
        make_source(session),
        make_source(session),
        make_source(session),
    )
    follow(session, reader, one, two)
    shared = make_article(session, "shared", days_old=1, sources=(one, two))
    disliked = make_article(session, "disliked", days_old=2, sources=(one,))
    dismissed = make_article(session, "dismissed", days_old=3, sources=(two,))
    undated = make_article(session, "undated", days_old=None, sources=(one,))
    make_article(session, "elsewhere", sources=(unfollowed,))
    give_feedback(session, reader, disliked, FeedbackType.DISLIKE)
    give_feedback(session, reader, dismissed, FeedbackType.DISMISS)

    candidates = article_read_repository.list_candidates(session, user_id=reader.id)

    # Dislikes are dropped by the ranking, not by the candidate query.
    assert candidates == [
        (shared.id, NOW - timedelta(days=1)),
        (disliked.id, NOW - timedelta(days=2)),
        (undated.id, None),
    ]


# --- Ranking: cold start ----------------------------------------------------------------


def test_followed_sources_without_history_or_preferences_rank_chronologically(
    session: Session, reader: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    make_article(session, "Old rocket news", days_old=5, sources=(source,))
    make_article(session, "Undated football", days_old=None, sources=(source,))
    make_article(session, "Fresh market report", days_old=0, sources=(source,))
    make_article(
        session, "Unfollowed story", days_old=0, sources=(make_source(session),)
    )

    ranking = rank(session, reader)

    assert ranking.mode is RankingMode.CHRONOLOGICAL
    assert ranked_titles(session, ranking) == [
        "Fresh market report",
        "Old rocket news",
        "Undated football",
    ]
    feed = article_service.get_feed(
        session,
        user_id=reader.id,
        category_id=None,
        source_id=None,
        is_read=None,
        limit=100,
        offset=0,
    )
    assert [item.article_id for item in ranking.articles] == [
        record.article.id for record in feed.items
    ]


def test_a_new_user_with_preferences_sees_selected_categories_first(
    session: Session, reader: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    prefer(session, reader, AI)
    make_article(
        session, "Newest chip launch", days_old=0, sources=(source,), categories=(TECH,)
    )
    make_article(
        session, "Model release", days_old=6, sources=(source,), categories=(AI,)
    )

    ranking = rank(session, reader)

    assert ranking.mode is RankingMode.PERSONALIZED
    assert ranked_titles(session, ranking) == ["Model release", "Newest chip launch"]
    assert ranking.articles[0].components.content is None  # no behavior yet


def test_a_user_without_follows_has_no_candidates(
    session: Session, reader: User
) -> None:
    prefer(session, reader, AI)
    make_article(session, "Anything", sources=(make_source(session),), categories=(AI,))

    assert rank(session, reader).articles == ()


# --- Ranking: behavioral history ------------------------------------------------------------


def test_behavioral_history_drives_the_ranking(
    session: Session, reader: User, other: User
) -> None:
    source, elsewhere = make_source(session), make_source(session)
    follow(session, reader, source)
    follow(session, other, source)
    # Three distinct AI articles opened within 30 days: AI becomes an inferred
    # interest. They come from an unfollowed source, so they are not candidates.
    for days, title in (
        (1, "Neural networks"),
        (10, "Language models"),
        (30, "GPU chips"),
    ):
        read = make_article(session, title, sources=(elsewhere,), categories=(AI,))
        open_article(session, reader, read, days_ago=days)
    liked = make_article(session, "Rocket engine test", sources=(elsewhere,))
    give_feedback(session, reader, liked, FeedbackType.LIKE)

    make_article(
        session,
        "Rocket engine upgrade",
        days_old=8,
        sources=(source,),
        categories=(TECH,),
    )
    make_article(
        session,
        "Language models in schools",
        days_old=4,
        sources=(source,),
        categories=(AI,),
    )
    make_article(
        session,
        "Cooking pasta",
        days_old=0,
        sources=(source,),
        categories=(PROGRAMMING,),
    )
    disliked = make_article(
        session, "Rocket crash", days_old=0, sources=(source,), categories=(TECH,)
    )
    dismissed = make_article(
        session, "Old AI story", days_old=1, sources=(source,), categories=(AI,)
    )
    give_feedback(session, reader, disliked, FeedbackType.DISLIKE)
    give_feedback(session, reader, dismissed, FeedbackType.DISMISS)

    ranking = rank(session, reader)

    assert ranking.mode is RankingMode.PERSONALIZED
    assert ranked_titles(session, ranking) == [
        "Language models in schools",
        "Rocket engine upgrade",
        "Cooking pasta",
    ]
    first = ranking.articles[0].components
    assert first.inferred == 1.0
    assert first.content > 0.0
    assert first.preference is None
    # The other follower has no history: plain chronological order, all five.
    assert rank(session, other).mode is RankingMode.CHRONOLOGICAL
    assert len(rank(session, other).articles) == 5


def test_opened_articles_rank_after_unopened_ones(
    session: Session, reader: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    prefer(session, reader, AI)
    seen = make_article(
        session, "Model release", days_old=0, sources=(source,), categories=(AI,)
    )
    open_article(session, reader, seen, days_ago=0.5)
    make_article(
        session, "Chip news", days_old=3, sources=(source,), categories=(TECH,)
    )
    make_article(
        session, "Old model notes", days_old=10, sources=(source,), categories=(AI,)
    )
    marked = make_article(session, "Marked read", days_old=1, sources=(source,))
    mark_read_only(session, reader, marked)  # read state is not an open

    ranking = rank(session, reader)

    # Unopened by score (P and C for the AI article, then recency); opened last.
    assert ranked_titles(session, ranking) == [
        "Old model notes",
        "Marked read",
        "Chip news",
        "Model release",
    ]
    assert ranking.articles[-1].score == max(item.score for item in ranking.articles)


def test_an_open_just_outside_the_window_does_not_activate_a_category(
    session: Session, reader: User
) -> None:
    elsewhere = make_source(session)
    window = timedelta(days=30)
    for offset in (timedelta(days=1), timedelta(days=2), window + timedelta(seconds=1)):
        read = make_article(session, "Plain", sources=(elsewhere,), categories=(AI,))
        open_article(session, reader, read, days_ago=offset / timedelta(days=1))

    signals = recommendation_service.load_signals(session, user_id=reader.id)
    profile_inactive = build_profile(signals, current_index(session), NOW)
    profile_active = build_profile(
        signals, current_index(session), NOW - timedelta(seconds=1)
    )

    assert profile_inactive.inferred_category_ids == frozenset()
    assert profile_active.inferred_category_ids == {AI}


def test_ranking_reads_and_never_writes(
    session: Session, test_db: Connection, reader: User
) -> None:
    source = make_source(session)
    follow(session, reader, source)
    prefer(session, reader, AI)
    article = make_article(session, "Story", sources=(source,), categories=(AI,))
    open_article(session, reader, article)
    index = current_index(session)

    statements = statements_during(
        test_db,
        lambda: recommendation_service.rank_for_user(
            session, user_id=reader.id, index=index, now=NOW
        ),
    )

    assert statements
    assert all(statement.upper().startswith("SELECT") for statement in statements)
