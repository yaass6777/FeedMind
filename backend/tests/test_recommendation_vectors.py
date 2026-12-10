"""Unit tests for TF-IDF article vectors and cosine similarity (spec 11.4, 11.5)."""

import pickle
from dataclasses import dataclass

import numpy as np
import pytest
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer

from app.models.article import Article
from app.recommendation.text import preprocess_article
from app.recommendation.vectors import (
    ArticleDocument,
    TfidfIndex,
    build_tfidf_index,
    cosine_score,
    cosine_similarities,
)

SPACE = ArticleDocument(10, "NASA rocket launch", "The rocket reached lunar orbit")
FOOTBALL = ArticleDocument(20, "Football final tonight", "Fans expect a close match")
MOON = ArticleDocument(30, "Moon rocket mission", None)
CORPUS = (SPACE, FOOTBALL, MOON)


def _row(*values: float) -> sparse.csr_matrix:
    return sparse.csr_matrix(np.array([values], dtype=np.float64))


# --- build_tfidf_index: vocabulary and vectors ----------------------------------------------


def test_articles_with_different_vocabulary_get_their_own_terms() -> None:
    index = build_tfidf_index(CORPUS)

    assert index.matrix.shape == (3, len(index.vocabulary))
    assert set(index.vocabulary) == set().union(
        *(preprocess_article(a.title, a.description) for a in CORPUS)
    )
    football_terms = {
        index.vocabulary[column] for column in index.vector(FOOTBALL.id).indices
    }
    assert football_terms == {
        "football",
        "final",
        "tonight",
        "fans",
        "expect",
        "close",
        "match",
    }


def test_vocabulary_is_in_column_order_and_sorted() -> None:
    index = build_tfidf_index(CORPUS)

    assert list(index.vocabulary) == sorted(index.vocabulary)
    assert index.vectorizer is not None
    assert index.vocabulary == tuple(index.vectorizer.get_feature_names_out())


def test_vectors_are_sparse_and_l2_normalized() -> None:
    index = build_tfidf_index(CORPUS)

    assert sparse.issparse(index.matrix)
    assert index.matrix.format == "csr"
    norms = np.sqrt(index.matrix.multiply(index.matrix).sum(axis=1)).A1
    np.testing.assert_allclose(norms, 1.0)
    assert index.matrix.nnz < index.matrix.shape[0] * index.matrix.shape[1]


def test_weights_are_positive_and_rarer_terms_weigh_more() -> None:
    index = build_tfidf_index(CORPUS)
    moon = index.vector(MOON.id).toarray()[0]
    column = {term: i for i, term in enumerate(index.vocabulary)}

    assert (index.matrix.data > 0).all()
    # Both appear once in MOON; "rocket" is also in SPACE, "mission" only here.
    assert moon[column["mission"]] > moon[column["rocket"]]


def test_title_only_article_is_vectorized() -> None:
    index = build_tfidf_index(CORPUS)

    assert index.vector(MOON.id).nnz == 3  # moon, rocket, mission


def test_accepts_orm_articles() -> None:
    articles = [
        Article(id=2, title="Rocket launch", description=None),
        Article(id=1, title="Football match", description="Cup final"),
    ]

    index = build_tfidf_index(articles)

    assert index.article_ids == (1, 2)
    assert index.vector(2).nnz == 2


def test_accepts_any_object_with_id_title_and_description() -> None:
    @dataclass
    class Row:
        id: int
        title: str
        description: str | None

    index = build_tfidf_index([Row(5, "Rocket launch", "Moon")])

    assert index.article_ids == (5,)


def test_accepts_a_one_shot_iterable() -> None:
    index = build_tfidf_index(article for article in CORPUS)

    assert index.article_ids == (10, 20, 30)


# --- article id <-> vector mapping ------------------------------------------------------------


def test_rows_are_ordered_by_article_id() -> None:
    index = build_tfidf_index([MOON, SPACE, FOOTBALL])

    assert index.article_ids == (10, 20, 30)
    assert [index.row_of(i) for i in (10, 20, 30)] == [0, 1, 2]


def test_each_vector_belongs_to_its_article() -> None:
    index = build_tfidf_index(CORPUS)

    for article in CORPUS:
        terms = {index.vocabulary[c] for c in index.vector(article.id).indices}
        assert terms == set(preprocess_article(article.title, article.description))


def test_input_order_does_not_change_any_article_vector() -> None:
    forward = build_tfidf_index(CORPUS)
    backward = build_tfidf_index(reversed(CORPUS))

    assert forward.article_ids == backward.article_ids
    assert forward.vocabulary == backward.vocabulary
    for article in CORPUS:
        assert (forward.vector(article.id) != backward.vector(article.id)).nnz == 0


def test_vector_is_one_row_of_the_matrix() -> None:
    index = build_tfidf_index(CORPUS)

    vector = index.vector(FOOTBALL.id)

    assert vector.shape == (1, len(index.vocabulary))
    assert (vector != index.matrix[1]).nnz == 0


def test_vectors_follow_the_requested_id_order() -> None:
    index = build_tfidf_index(CORPUS)

    rows = index.vectors([30, 10])

    assert rows.shape == (2, len(index.vocabulary))
    assert (rows[0] != index.vector(30)).nnz == 0
    assert (rows[1] != index.vector(10)).nnz == 0


def test_vectors_of_no_ids_is_an_empty_matrix() -> None:
    index = build_tfidf_index(CORPUS)

    assert index.vectors([]).shape == (0, len(index.vocabulary))


def test_membership_and_length() -> None:
    index = build_tfidf_index(CORPUS)

    assert len(index) == 3
    assert 20 in index
    assert 99 not in index
    assert not index.is_empty


def test_unknown_article_id_raises_key_error() -> None:
    index = build_tfidf_index(CORPUS)

    with pytest.raises(KeyError, match="article 99 is not in the index"):
        index.vector(99)
    with pytest.raises(KeyError):
        index.vectors([10, 99])


def test_duplicate_article_ids_are_rejected() -> None:
    duplicate = ArticleDocument(SPACE.id, "Another title", None)

    with pytest.raises(ValueError, match="duplicate article id 10"):
        build_tfidf_index([SPACE, FOOTBALL, duplicate])


def test_index_rejects_inconsistent_construction() -> None:
    with pytest.raises(ValueError, match="unique"):
        TfidfIndex(
            article_ids=(1, 1),
            matrix=sparse.csr_matrix((2, 0)),
            vocabulary=(),
            vectorizer=None,
        )
    with pytest.raises(ValueError, match="shape"):
        TfidfIndex(
            article_ids=(1, 2),
            matrix=sparse.csr_matrix((3, 1)),
            vocabulary=("rocket",),
            vectorizer=None,
        )


# --- read-only guarantee --------------------------------------------------------------------


def _snapshot(index: TfidfIndex) -> tuple[object, ...]:
    """Everything a caller can observe about an index, as plain values."""
    return (
        index.article_ids,
        index.vocabulary,
        [index.row_of(i) for i in index.article_ids],
        index.matrix.toarray().tolist(),
        [index.vector(i).toarray().tolist() for i in index.article_ids],
        [
            [index.similarity(a, b) for b in index.article_ids]
            for a in index.article_ids
        ],
    )


def test_changing_the_returned_matrix_does_not_affect_the_index() -> None:
    index = build_tfidf_index(CORPUS)
    before = _snapshot(index)

    leaked = index.matrix
    leaked.data[:] = 0.0
    leaked.indices[:] = 0
    leaked.indptr[:] = 0

    assert _snapshot(index) == before


def test_each_matrix_access_returns_a_new_matrix() -> None:
    index = build_tfidf_index(CORPUS)

    first, second = index.matrix, index.matrix

    assert first is not second
    assert not np.shares_memory(first.data, second.data)


def test_changing_a_returned_vector_does_not_affect_the_index() -> None:
    index = build_tfidf_index(CORPUS)
    before = _snapshot(index)

    vector = index.vector(SPACE.id)
    vector.data *= 0.0
    vector.indices[:] = 0
    rows = index.vectors([MOON.id, FOOTBALL.id])
    rows.data[:] = 7.0

    assert _snapshot(index) == before


def test_returned_vectors_share_no_storage() -> None:
    index = build_tfidf_index(CORPUS)

    first, second = index.vector(SPACE.id), index.vector(SPACE.id)

    assert not np.shares_memory(first.data, second.data)
    assert not np.shares_memory(first.indices, second.indices)


def test_article_id_mapping_cannot_be_changed_from_outside() -> None:
    index = build_tfidf_index(CORPUS)
    before = _snapshot(index)

    with pytest.raises(TypeError):
        index.article_ids[0] = 99  # type: ignore[index]
    with pytest.raises(TypeError):
        index.vocabulary[0] = "changed"  # type: ignore[index]
    with pytest.raises(AttributeError):
        index.article_ids = (30, 20, 10)  # type: ignore[misc]
    with pytest.raises(AttributeError):
        index.vocabulary = ()  # type: ignore[misc]
    with pytest.raises(AttributeError):
        index.matrix = sparse.csr_matrix((3, 0))  # type: ignore[misc]
    with pytest.raises(AttributeError):
        index.rows = {}  # type: ignore[attr-defined]

    assert _snapshot(index) == before


def test_changing_the_returned_vectorizer_does_not_affect_the_index() -> None:
    index = build_tfidf_index(CORPUS)
    before = _snapshot(index)
    tokens = preprocess_article(MOON.title, MOON.description)
    original = index.vectorizer
    assert original is not None
    expected = original.transform([tokens]).toarray()

    leaked = index.vectorizer
    assert leaked is not None
    leaked.idf_[:] = 0.0
    leaked.vocabulary_.clear()
    leaked.set_params(lowercase=True, norm=None)

    fresh = index.vectorizer
    assert fresh is not None
    assert fresh is not leaked
    assert fresh.get_params()["lowercase"] is False
    assert fresh.get_params()["norm"] == "l2"
    assert len(fresh.vocabulary_) == len(index.vocabulary)
    np.testing.assert_array_equal(fresh.transform([tokens]).toarray(), expected)
    assert _snapshot(index) == before


def test_index_keeps_its_own_copy_of_constructor_inputs() -> None:
    ids = [1, 2]
    terms = ["moon", "rocket"]
    matrix = sparse.csr_matrix(np.array([[1.0, 0.0], [0.0, 2.0]]))
    vectorizer = TfidfVectorizer(lowercase=False)
    index = TfidfIndex(
        article_ids=ids, matrix=matrix, vocabulary=terms, vectorizer=vectorizer
    )

    ids.reverse()
    terms.clear()
    matrix.data[:] = 9.0
    vectorizer.set_params(lowercase=True)

    assert index.article_ids == (1, 2)
    assert index.vocabulary == ("moon", "rocket")
    assert index.row_of(1) == 0
    assert index.vector(1).toarray().tolist() == [[1.0, 0.0]]
    assert index.vector(2).toarray().tolist() == [[0.0, 2.0]]
    assert index.vectorizer is not None
    assert index.vectorizer.get_params()["lowercase"] is False


def test_repr_summarizes_the_index() -> None:
    assert repr(build_tfidf_index([MOON])) == "TfidfIndex(articles=1, terms=3)"


# --- non-Latin text ----------------------------------------------------------------------------


def test_devanagari_articles_are_indexed_by_whole_words() -> None:
    index = build_tfidf_index(
        [
            ArticleDocument(1, "हिन्दी समाचार", None),
            ArticleDocument(2, "हिन्दी फ़िल्म", None),
            ArticleDocument(3, "क्रिकेट मैच", None),
        ]
    )

    assert "हिन्दी" in index.vocabulary
    assert "नद" not in index.vocabulary
    assert index.similarity(1, 2) > 0.0
    assert index.similarity(1, 3) == 0.0


# --- empty and degenerate corpora --------------------------------------------------------------


def test_empty_corpus_gives_an_empty_index() -> None:
    index = build_tfidf_index([])

    assert index.is_empty
    assert len(index) == 0
    assert index.article_ids == ()
    assert index.vocabulary == ()
    assert index.vectorizer is None
    assert index.matrix.shape == (0, 0)
    assert sparse.issparse(index.matrix)


def test_corpus_of_only_stop_words_has_no_vocabulary() -> None:
    articles = [
        ArticleDocument(1, "The and of", "it is what it is"),
        ArticleDocument(2, "!!! ...", None),
        ArticleDocument(3, "   ", "   "),
    ]

    index = build_tfidf_index(articles)

    assert index.article_ids == (1, 2, 3)
    assert index.vocabulary == ()
    assert index.vectorizer is None
    assert index.matrix.shape == (3, 0)
    assert index.vector(1).shape == (1, 0)
    assert index.similarity(1, 2) == 0.0
    assert index.similarity(1, 1) == 0.0


def test_article_without_usable_tokens_gets_a_zero_vector() -> None:
    index = build_tfidf_index([SPACE, ArticleDocument(40, "The and of", None)])

    assert index.vector(40).nnz == 0
    assert index.vector(40).shape == (1, len(index.vocabulary))
    assert index.similarity(40, SPACE.id) == 0.0


def test_single_article_corpus() -> None:
    index = build_tfidf_index([MOON])

    assert index.matrix.shape == (1, 3)
    assert index.similarity(MOON.id, MOON.id) == pytest.approx(1.0)


# --- determinism ------------------------------------------------------------------------------


def test_building_twice_gives_identical_indexes() -> None:
    first = build_tfidf_index(CORPUS)
    second = build_tfidf_index(CORPUS)

    assert first.article_ids == second.article_ids
    assert first.vocabulary == second.vocabulary
    np.testing.assert_array_equal(first.matrix.toarray(), second.matrix.toarray())


def test_fitted_vectorizer_transforms_like_the_index() -> None:
    index = build_tfidf_index(CORPUS)
    assert index.vectorizer is not None

    tokens = preprocess_article(SPACE.title, SPACE.description)
    again = index.vectorizer.transform([tokens])

    np.testing.assert_allclose(again.toarray(), index.vector(SPACE.id).toarray())


def test_index_survives_pickling() -> None:
    index = build_tfidf_index(CORPUS)

    restored = pickle.loads(pickle.dumps(index))

    assert restored.article_ids == index.article_ids
    assert restored.row_of(30) == 2
    np.testing.assert_array_equal(restored.matrix.toarray(), index.matrix.toarray())


# --- cosine similarity -------------------------------------------------------------------------


def test_identical_vectors_score_one() -> None:
    assert cosine_score(_row(1, 2, 0, 3), _row(1, 2, 0, 3)) == pytest.approx(1.0)


def test_parallel_vectors_of_different_length_score_one() -> None:
    assert cosine_score(_row(1, 2, 0), _row(2, 4, 0)) == pytest.approx(1.0)


def test_orthogonal_vectors_score_zero() -> None:
    assert cosine_score(_row(1, 0, 0), _row(0, 3, 4)) == 0.0


def test_different_vectors_score_between_zero_and_one() -> None:
    score = cosine_score(_row(1, 1, 0), _row(1, 0, 0))

    assert score == pytest.approx(1 / np.sqrt(2))


@pytest.mark.parametrize(
    ("first", "second"),
    [((0, 0, 0), (1, 2, 3)), ((1, 2, 3), (0, 0, 0)), ((0, 0, 0), (0, 0, 0))],
)
def test_zero_vectors_score_zero(
    first: tuple[float, ...], second: tuple[float, ...]
) -> None:
    assert cosine_score(_row(*first), _row(*second)) == 0.0


def test_similarity_is_symmetric() -> None:
    index = build_tfidf_index(CORPUS)
    scores = cosine_similarities(index.matrix, index.matrix)

    np.testing.assert_allclose(scores, scores.T)
    assert index.similarity(10, 30) == pytest.approx(index.similarity(30, 10))


def test_scores_stay_within_zero_and_one() -> None:
    index = build_tfidf_index(
        [*CORPUS, ArticleDocument(40, "Rocket rocket rocket", "launch moon")]
    )

    scores = cosine_similarities(index.matrix, index.matrix)

    assert scores.min() >= 0.0
    assert scores.max() <= 1.0
    np.testing.assert_allclose(np.diag(scores), 1.0)


def test_rounding_above_one_is_clipped() -> None:
    vector = _row(0.1, 0.2, 0.3, 0.7, 0.11, 0.13)

    assert cosine_score(vector, vector) <= 1.0


def test_related_articles_score_higher_than_unrelated() -> None:
    index = build_tfidf_index(CORPUS)

    assert index.similarity(SPACE.id, MOON.id) > 0.0
    assert index.similarity(SPACE.id, FOOTBALL.id) == 0.0
    assert index.similarity(SPACE.id, SPACE.id) == pytest.approx(1.0)


def test_pairwise_scores_have_one_row_per_first_vector() -> None:
    index = build_tfidf_index(CORPUS)

    scores = cosine_similarities(index.vectors([10]), index.matrix)

    assert scores.shape == (1, 3)
    assert scores[0, index.row_of(10)] == pytest.approx(1.0)
    assert scores[0, index.row_of(20)] == 0.0


@pytest.mark.parametrize(
    ("first", "second", "shape"),
    [
        (sparse.csr_matrix((0, 4)), _row(1, 0, 0, 0), (0, 1)),
        (_row(1, 0, 0, 0), sparse.csr_matrix((0, 4)), (1, 0)),
        (sparse.csr_matrix((0, 0)), sparse.csr_matrix((0, 0)), (0, 0)),
        (sparse.csr_matrix((2, 0)), sparse.csr_matrix((3, 0)), (2, 3)),
    ],
)
def test_empty_representations_give_zero_scores(
    first: sparse.csr_matrix, second: sparse.csr_matrix, shape: tuple[int, int]
) -> None:
    scores = cosine_similarities(first, second)

    assert scores.shape == shape
    assert not scores.any()


def test_vectors_from_different_vocabularies_are_rejected() -> None:
    with pytest.raises(ValueError, match="same TF-IDF index"):
        cosine_similarities(_row(1, 0), _row(1, 0, 0))


def test_negative_values_are_rejected() -> None:
    with pytest.raises(ValueError, match="negative"):
        cosine_similarities(_row(1, -1), _row(1, 1))


def test_dense_and_one_dimensional_inputs_are_accepted() -> None:
    assert cosine_score(np.array([1.0, 0.0]), np.array([1.0, 0.0])) == pytest.approx(
        1.0
    )


def test_cosine_score_requires_single_vectors() -> None:
    with pytest.raises(ValueError, match="exactly one vector"):
        cosine_score(sparse.csr_matrix(np.eye(2)), _row(1, 0))


def test_huge_sparse_vectors_are_compared_without_densifying() -> None:
    """A dense copy of these vectors would need about 16 GB; sparse needs bytes."""
    columns = 2_000_000_000
    first = sparse.csr_matrix(([1.0, 2.0], ([0, 0], [5, columns - 1])), (1, columns))
    second = sparse.csr_matrix(([4.0], ([0], [columns - 1])), (1, columns))

    assert cosine_score(first, second) == pytest.approx(2 / np.sqrt(5))
