"""Run the offline comparison of master spec 11.11 on the illustrative dataset.

Usage, from ``backend/``::

    python -m app.recommendation.evaluation            # K = 5 and K = 10
    python -m app.recommendation.evaluation --k 5 --per-user

For each user, every approach ranks the same candidates (the catalog minus the
user's own history) at the same moment (``dataset.now``), using one TF-IDF
index built over the whole catalog, as the API builds it over every stored
article. The four approaches:

1. ``chronological``: newest first (undated last, then higher id first): the
   ranking's cold-start fallback, which is also the order of ``sort=latest``.
2. ``category``: articles in one of the user's selected categories first, then
   the rest, each group newest first. With no selected category this is the
   chronological order.
3. ``content``: TF-IDF content-based filtering alone. Candidates are ordered by
   the cosine similarity ``C`` between the user's content profile (liked and
   opened articles minus disliked ones, as in the hybrid ranking) and each
   article; ties, and users without a content profile, fall back to the
   chronological order.
4. ``hybrid``: the production ranking, ``rank_candidates`` on ``build_profile``
   (``0.50 C + 0.20 P + 0.20 I + 0.10 R`` with renormalization).

Per-user metrics are averaged over users (macro average); catalog coverage is
measured once over all users' lists, against the whole catalog.
"""

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from app.recommendation.evaluation.dataset import (
    DATASET,
    EvaluationDataset,
    EvaluationUser,
)
from app.recommendation.evaluation.metrics import (
    catalog_coverage_at_k,
    diversity_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)
from app.recommendation.profile import UserProfile, UserSignals, build_profile
from app.recommendation.ranking import Candidate, rank_candidates
from app.recommendation.vectors import (
    ArticleDocument,
    TfidfIndex,
    build_tfidf_index,
    cosine_similarities,
)

DEFAULT_K: Final = (5, 10)

_NO_SIGNALS: Final = UserProfile(
    preferred_category_ids=frozenset(),
    inferred_category_ids=frozenset(),
    content_vector=None,
    excluded_article_ids=frozenset(),
    opened_article_ids=frozenset(),
)


@dataclass(frozen=True, slots=True)
class Context:
    """What an approach may use to rank one user's candidates."""

    user: EvaluationUser
    candidates: list[Candidate]
    index: TfidfIndex
    now: datetime
    signals: UserSignals


type Approach = Callable[[Context], list[int]]


def chronological(context: Context) -> list[int]:
    """Newest first: the ranking with no signals (its cold-start fallback)."""
    ranking = rank_candidates(
        _NO_SIGNALS, context.candidates, context.index, context.now
    )
    return [ranked.article_id for ranked in ranking.articles]


def category(context: Context) -> list[int]:
    """Selected-category articles first, each group newest first."""
    preferred = context.user.preferred_category_ids
    categories = {c.article_id: c.category_ids for c in context.candidates}
    # sorted() is stable, so the chronological order holds within each group.
    return sorted(
        chronological(context),
        key=lambda article_id: not categories[article_id] & preferred,
    )


def content(context: Context) -> list[int]:
    """By cosine similarity to the user's content profile, ties newest first."""
    order = chronological(context)
    profile = build_profile(context.signals, context.index, context.now)
    if profile.content_vector is None:
        return order
    similarities = cosine_similarities(
        profile.content_vector, context.index.vectors(order)
    )[0]
    score = dict(zip(order, (float(s) for s in similarities), strict=True))
    return sorted(order, key=lambda article_id: -score[article_id])


def hybrid(context: Context) -> list[int]:
    """The production hybrid ranking."""
    profile = build_profile(context.signals, context.index, context.now)
    ranking = rank_candidates(profile, context.candidates, context.index, context.now)
    return [ranked.article_id for ranked in ranking.articles]


APPROACHES: Final[dict[str, tuple[str, Approach]]] = {
    "chronological": ("Chronological baseline", chronological),
    "category": ("Explicit category baseline", category),
    "content": ("TF-IDF content-based", content),
    "hybrid": ("TF-IDF + hybrid ranking", hybrid),
}


@dataclass(frozen=True, slots=True)
class UserResult:
    approach: str
    user: str
    ranking: tuple[int, ...]
    precision: float
    recall: float
    ndcg: float
    diversity: float


@dataclass(frozen=True, slots=True)
class ApproachSummary:
    approach: str
    precision: float
    recall: float
    ndcg: float
    diversity: float
    coverage: float


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    k: int
    summaries: tuple[ApproachSummary, ...]
    users: tuple[UserResult, ...]


def contexts(dataset: EvaluationDataset) -> list[Context]:
    """One context per user, all sharing one index of the whole catalog."""
    index = build_tfidf_index(
        ArticleDocument(id=a.id, title=a.title, description=a.description)
        for a in dataset.articles
    )
    categories = dataset.article_categories()
    result = []
    for user in dataset.users:
        candidates = [
            Candidate(
                article_id=article.id,
                published_at=article.published_at,
                category_ids=article.category_ids,
            )
            for article in dataset.candidate_articles(user)
        ]
        signals = UserSignals(
            preferred_category_ids=user.preferred_category_ids,
            feedback=user.feedback,
            opens=user.opens,
            article_categories={
                item.article_id: categories[item.article_id] for item in user.opens
            },
        )
        result.append(Context(user, candidates, index, dataset.now, signals))
    return result


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def evaluate(k: int, dataset: EvaluationDataset = DATASET) -> EvaluationReport:
    """Every approach's metrics at ``k`` on ``dataset``."""
    dataset.validate()
    if not dataset.users:
        raise ValueError("the dataset has no users")
    categories = dataset.article_categories()
    catalog = list(categories)
    user_contexts = contexts(dataset)
    summaries, user_results = [], []
    for name, (_, approach) in APPROACHES.items():
        results = []
        for context in user_contexts:
            ranking = approach(context)
            relevant = context.user.relevant_article_ids
            results.append(
                UserResult(
                    approach=name,
                    user=context.user.name,
                    ranking=tuple(ranking),
                    precision=precision_at_k(ranking, relevant, k),
                    recall=recall_at_k(ranking, relevant, k),
                    ndcg=ndcg_at_k(ranking, relevant, k),
                    diversity=diversity_at_k(ranking, categories, k),
                )
            )
        summaries.append(
            ApproachSummary(
                approach=name,
                precision=_mean([r.precision for r in results]),
                recall=_mean([r.recall for r in results]),
                ndcg=_mean([r.ndcg for r in results]),
                diversity=_mean([r.diversity for r in results]),
                coverage=catalog_coverage_at_k(
                    [r.ranking for r in results], catalog, k
                ),
            )
        )
        user_results.extend(results)
    return EvaluationReport(k=k, summaries=tuple(summaries), users=tuple(user_results))


def format_report(report: EvaluationReport, *, per_user: bool = False) -> str:
    """The report as Markdown tables."""
    k = report.k
    lines = [
        f"K = {k}",
        "",
        (
            f"| Approach | Precision@{k} | Recall@{k} | NDCG@{k} | Diversity@{k}"
            f" | Coverage@{k} |"
        ),
        "|---|---:|---:|---:|---:|---:|",
    ]
    for s in report.summaries:
        label = APPROACHES[s.approach][0]
        lines.append(
            f"| {label} | {s.precision:.3f} | {s.recall:.3f} | {s.ndcg:.3f}"
            f" | {s.diversity:.3f} | {s.coverage:.3f} |"
        )
    if per_user:
        lines += [
            "",
            (
                f"| Approach | User | Precision@{k} | Recall@{k} | NDCG@{k}"
                f" | Diversity@{k} | Top {k} |"
            ),
            "|---|---|---:|---:|---:|---:|---|",
        ]
        for r in report.users:
            top = ", ".join(str(article_id) for article_id in r.ranking[:k])
            lines.append(
                f"| {r.approach} | {r.user} | {r.precision:.3f} | {r.recall:.3f}"
                f" | {r.ndcg:.3f} | {r.diversity:.3f} | {top} |"
            )
    return "\n".join(lines)


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("K must be at least 1")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.recommendation.evaluation",
        description="Offline comparison of FeedMind's recommendation approaches"
        " on a small, illustrative, manually labelled dataset.",
    )
    parser.add_argument(
        "--k", type=_positive, nargs="+", default=list(DEFAULT_K), help="cut-offs"
    )
    parser.add_argument(
        "--per-user", action="store_true", help="also print every user's metrics"
    )
    args = parser.parse_args(argv)

    dataset = DATASET
    labels = sum(len(user.relevant_article_ids) for user in dataset.users)
    print("FeedMind offline recommendation evaluation (master spec 11.11)")
    print(
        f"Illustrative dataset, not real user data: {len(dataset.articles)} articles,"
        f" {len(dataset.categories)} categories, {len(dataset.users)} users,"
        f" {labels} relevant labels; evaluated at {dataset.now.isoformat()}."
    )
    print(
        "Means over users; coverage over the whole catalog. With this few users"
        " and labels, differences are indicative only."
    )
    for k in args.k:
        print()
        print(format_report(evaluate(k, dataset), per_user=args.per_user))
    return 0
