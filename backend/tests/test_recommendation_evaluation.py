"""Offline evaluation (master spec 11.11): metrics, dataset, approaches, runner."""

import ast
import dataclasses
import math
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from conftest import BACKEND_DIR

from app.models.enums import FeedbackType
from app.recommendation.evaluation import runner
from app.recommendation.evaluation.dataset import (
    DATASET,
    GENERAL_NEWS,
    SPORTS,
    EvaluationArticle,
    EvaluationDataset,
    EvaluationUser,
)
from app.recommendation.evaluation.metrics import (
    catalog_coverage_at_k,
    category_distance,
    diversity_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)
from app.recommendation.profile import ArticleOpen, build_profile
from app.recommendation.ranking import rank_candidates

# --- Metrics ----------------------------------------------------------------------------


def test_precision_counts_relevant_items_in_the_top_k() -> None:
    ranked = [1, 2, 3, 4, 5]
    relevant = {2, 4, 9}

    assert precision_at_k(ranked, relevant, 5) == pytest.approx(2 / 5)
    assert precision_at_k(ranked, relevant, 2) == pytest.approx(1 / 2)
    assert precision_at_k(ranked, relevant, 1) == 0.0


def test_precision_counts_missing_positions_as_not_relevant() -> None:
    assert precision_at_k([1], {1}, 5) == pytest.approx(1 / 5)
    assert precision_at_k([], {1}, 3) == 0.0


def test_precision_without_relevant_items_is_zero() -> None:
    assert precision_at_k([1, 2], set(), 2) == 0.0


def test_recall_is_the_share_of_relevant_items_found() -> None:
    ranked = [1, 2, 3, 4, 5]
    relevant = {2, 4, 9}

    assert recall_at_k(ranked, relevant, 5) == pytest.approx(2 / 3)
    assert recall_at_k(ranked, relevant, 1) == 0.0
    assert recall_at_k([9, 4, 2], relevant, 3) == 1.0


def test_ndcg_discounts_by_position() -> None:
    # DCG = 1/log2(3) + 1/log2(4); ideal = 1 + 1/log2(3).
    expected = (1 / math.log2(3) + 1 / 2) / (1 + 1 / math.log2(3))

    assert ndcg_at_k([1, 2, 3], {2, 3}, 3) == pytest.approx(expected)
    assert ndcg_at_k([2, 3, 1], {2, 3}, 3) == pytest.approx(1.0)
    assert ndcg_at_k([1, 4, 5], {2, 3}, 3) == 0.0


def test_ndcg_ideal_uses_at_most_k_relevant_items() -> None:
    # One relevant item: the ideal list has it first.
    assert ndcg_at_k([9, 1], {1}, 5) == pytest.approx(1 / math.log2(3))
    # More relevant items than k: a top k of relevant items is ideal.
    assert ndcg_at_k([1, 2], {1, 2, 3, 4}, 2) == pytest.approx(1.0)


@pytest.mark.parametrize("metric", [recall_at_k, ndcg_at_k])
def test_recall_and_ndcg_are_undefined_without_relevant_items(
    metric: Callable[..., float],
) -> None:
    with pytest.raises(ValueError, match="undefined without relevant items"):
        metric([1, 2], set(), 2)


@pytest.mark.parametrize(
    "metric", [precision_at_k, recall_at_k, ndcg_at_k], ids=lambda m: m.__name__
)
def test_ranking_metrics_validate_k_and_duplicates(
    metric: Callable[..., float],
) -> None:
    with pytest.raises(ValueError, match="k must be at least 1"):
        metric([1, 2], {1}, 0)
    with pytest.raises(ValueError, match="each item once"):
        metric([1, 2, 1], {1}, 3)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ({1}, {1}, 0.0),
        ({1}, {2}, 1.0),
        ({1, 2}, {2, 3}, 2 / 3),
        ({1, 2}, {1, 2}, 0.0),
        (set(), set(), 0.0),
        ({1}, set(), 1.0),
    ],
)
def test_category_distance_is_the_jaccard_distance(
    first: set[int], second: set[int], expected: float
) -> None:
    assert category_distance(first, second) == pytest.approx(expected)
    assert category_distance(second, first) == pytest.approx(expected)


def test_diversity_is_the_mean_pairwise_distance_of_the_top_k() -> None:
    categories = {1: {10}, 2: {10}, 3: {20}, 4: {30}}

    # Pairs (1,2)=0, (1,3)=1, (2,3)=1.
    assert diversity_at_k([1, 2, 3, 4], categories, 3) == pytest.approx(2 / 3)
    assert diversity_at_k([1, 2], categories, 5) == 0.0
    assert diversity_at_k([3, 4], categories, 2) == 1.0


def test_diversity_needs_two_items() -> None:
    assert diversity_at_k([1], {1: {10}}, 5) == 0.0
    assert diversity_at_k([1, 2], {1: {10}, 2: {20}}, 1) == 0.0


def test_diversity_treats_unknown_articles_as_uncategorized() -> None:
    assert diversity_at_k([1, 2], {1: {10}}, 2) == 1.0
    assert diversity_at_k([1, 2], {}, 2) == 0.0


def test_catalog_coverage_is_the_share_of_items_recommended_to_anyone() -> None:
    rankings = [[1, 2, 5], [2, 3, 6]]
    catalog = range(1, 11)

    assert catalog_coverage_at_k(rankings, catalog, 2) == pytest.approx(3 / 10)
    assert catalog_coverage_at_k(rankings, catalog, 1) == pytest.approx(2 / 10)
    assert catalog_coverage_at_k(rankings, catalog, 3) == pytest.approx(5 / 10)
    assert catalog_coverage_at_k([], catalog, 3) == 0.0


def test_catalog_coverage_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="empty catalog"):
        catalog_coverage_at_k([[1]], [], 1)
    with pytest.raises(ValueError, match="outside the catalog"):
        catalog_coverage_at_k([[1, 99]], [1, 2], 2)
    with pytest.raises(ValueError, match="k must be at least 1"):
        catalog_coverage_at_k([[1]], [1], 0)


# --- Dataset ----------------------------------------------------------------------------


def test_the_dataset_is_consistent() -> None:
    DATASET.validate()

    assert len(DATASET.articles) == 50
    assert len(DATASET.users) == 5
    assert all(article.category_ids for article in DATASET.articles)
    for article in DATASET.articles:
        assert article.published_at is not None
        assert article.published_at.tzinfo is not None
        assert article.published_at < DATASET.now


def test_every_label_is_a_candidate_outside_the_users_history() -> None:
    for user in DATASET.users:
        candidates = {a.id for a in DATASET.candidate_articles(user)}
        assert user.relevant_article_ids <= candidates
        assert not candidates & user.history_article_ids
        assert len(candidates) == 50 - len(user.history_article_ids)


def test_the_dataset_has_an_article_without_a_description() -> None:
    assert any(article.description is None for article in DATASET.articles)


def small_dataset(**user_changes: object) -> EvaluationDataset:
    now = datetime(2026, 1, 31, tzinfo=UTC)
    articles = tuple(
        EvaluationArticle(
            id=number,
            title=title,
            description=None,
            category_ids=frozenset(categories),
            published_at=now - timedelta(days=number),
        )
        for number, title, categories in (
            (1, "Election results announced", {GENERAL_NEWS}),
            (2, "Football cup final tonight", {SPORTS}),
            (3, "Weather turns colder", {GENERAL_NEWS}),
            (4, "Football league table update", {SPORTS}),
            (5, "Football transfer news", {SPORTS}),
        )
    )
    user = EvaluationUser(
        name="reader",
        interests="football",
        preferred_category_ids=frozenset(),
        feedback={},
        opens=(),
        relevant_article_ids=frozenset({2, 4}),
    )
    return EvaluationDataset(
        now=now,
        categories={SPORTS: "Sports", GENERAL_NEWS: "General News"},
        articles=articles,
        users=(dataclasses.replace(user, **user_changes),),
    )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"relevant_article_ids": frozenset()}, "no relevant article"),
        ({"relevant_article_ids": frozenset({99})}, "unknown relevant article"),
        ({"feedback": {2: FeedbackType.LIKE}}, "relevant article in history"),
        ({"feedback": {99: FeedbackType.LIKE}}, "unknown article"),
        ({"preferred_category_ids": frozenset({99})}, "unknown category"),
    ],
)
def test_validation_rejects_inconsistent_users(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        small_dataset(**changes).validate()


def test_validation_rejects_duplicate_articles_and_users() -> None:
    dataset = small_dataset()
    duplicate_article = dataclasses.replace(
        dataset, articles=dataset.articles + dataset.articles[:1]
    )
    duplicate_user = dataclasses.replace(dataset, users=dataset.users * 2)

    with pytest.raises(ValueError, match="article ids must be unique"):
        duplicate_article.validate()
    with pytest.raises(ValueError, match="user names must be unique"):
        duplicate_user.validate()


# --- Approaches -------------------------------------------------------------------------


def only_context(dataset: EvaluationDataset) -> runner.Context:
    (context,) = runner.contexts(dataset)
    return context


def test_the_chronological_baseline_is_newest_first() -> None:
    assert runner.chronological(only_context(small_dataset())) == [1, 2, 3, 4, 5]


def test_the_category_baseline_puts_selected_categories_first() -> None:
    selected = small_dataset(preferred_category_ids=frozenset({SPORTS}))
    none = small_dataset()

    assert runner.category(only_context(selected)) == [2, 4, 5, 1, 3]
    assert runner.category(only_context(none)) == [1, 2, 3, 4, 5]


def test_content_filtering_ranks_by_similarity_to_the_history() -> None:
    liked = small_dataset(
        feedback={5: FeedbackType.LIKE}, relevant_article_ids=frozenset({2})
    )

    # Football articles first (2 newer than 4), then the rest newest first.
    assert runner.content(only_context(liked)) == [2, 4, 1, 3]


def test_content_filtering_without_history_is_chronological() -> None:
    assert runner.content(only_context(small_dataset())) == [1, 2, 3, 4, 5]


def test_the_hybrid_approach_is_the_production_ranking() -> None:
    for context in runner.contexts(DATASET):
        profile = build_profile(context.signals, context.index, context.now)
        expected = rank_candidates(
            profile, context.candidates, context.index, context.now
        )
        assert runner.hybrid(context) == [r.article_id for r in expected.articles]


def test_every_approach_ranks_exactly_the_users_candidates() -> None:
    for context in runner.contexts(DATASET):
        candidates = sorted(c.article_id for c in context.candidates)
        for _, approach in runner.APPROACHES.values():
            ranking = approach(context)
            assert sorted(ranking) == candidates


def test_the_signals_carry_the_users_history() -> None:
    context = only_context(
        small_dataset(
            opens=(
                ArticleOpen(article_id=4, opened_at=datetime(2026, 1, 30, tzinfo=UTC)),
            ),
            relevant_article_ids=frozenset({2}),
        )
    )

    assert [c.article_id for c in context.candidates] == [1, 2, 3, 5]
    assert context.signals.article_categories == {4: frozenset({SPORTS})}


# --- Evaluation and runner --------------------------------------------------------------


def test_evaluate_reports_every_approach_and_metric_in_range() -> None:
    report = runner.evaluate(5)

    assert report.k == 5
    assert [s.approach for s in report.summaries] == list(runner.APPROACHES)
    assert len(report.users) == len(runner.APPROACHES) * len(DATASET.users)
    for summary in report.summaries:
        for value in dataclasses.astuple(summary)[1:]:
            assert 0.0 <= value <= 1.0


def test_evaluate_is_deterministic() -> None:
    assert runner.evaluate(5) == runner.evaluate(5)


def test_the_chronological_baseline_shows_every_user_the_same_articles() -> None:
    report = runner.evaluate(5)

    tops = {r.ranking[:5] for r in report.users if r.approach == "chronological"}
    (chronological,) = (s for s in report.summaries if s.approach == "chronological")
    assert len(tops) == 1  # no history article is among the five newest
    assert chronological.coverage == pytest.approx(5 / 50)


def test_summary_metrics_are_the_mean_over_users() -> None:
    report = runner.evaluate(5)

    for summary in report.summaries:
        rows = [r for r in report.users if r.approach == summary.approach]
        assert summary.ndcg == pytest.approx(sum(r.ndcg for r in rows) / len(rows))
        assert summary.precision == pytest.approx(
            sum(r.precision for r in rows) / len(rows)
        )


def test_main_prints_one_table_per_k(capsys: pytest.CaptureFixture[str]) -> None:
    assert runner.main(["--k", "3", "--per-user"]) == 0

    output = capsys.readouterr().out
    assert "Illustrative dataset, not real user data" in output
    assert "K = 3" in output and "K = 10" not in output
    for label, _ in runner.APPROACHES.values():
        assert f"| {label} |" in output
    assert "| hybrid | climate_follower |" in output
    assert "Precision@3 | Recall@3 | NDCG@3 | Diversity@3 | Coverage@3" in output


def test_main_reports_k_5_and_10_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    runner.main([])

    output = capsys.readouterr().out
    assert "K = 5" in output and "K = 10" in output
    assert "| hybrid |" not in output  # per-user rows only on request


@pytest.mark.parametrize("value", ["0", "-1", "five"])
def test_main_rejects_an_invalid_k(value: str) -> None:
    with pytest.raises(SystemExit) as raised:
        runner.main(["--k", value])
    assert raised.value.code == 2


def test_the_evaluation_runs_as_a_module() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "app.recommendation.evaluation", "--k", "5"],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "TF-IDF + hybrid ranking" in result.stdout


def test_the_running_application_never_imports_the_evaluation() -> None:
    app_dir = BACKEND_DIR / "app"
    package = "app.recommendation.evaluation"
    importers = []
    for path in sorted(app_dir.rglob("*.py")):
        if app_dir / "recommendation" / "evaluation" in path.parents:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            else:
                continue
            if any(name == package or name.startswith(package + ".") for name in names):
                importers.append(f"{path.relative_to(app_dir)}:{node.lineno}")

    assert importers == []
