"""TF-IDF article vectors and cosine similarity (master spec 11.4 and 11.5).

``build_tfidf_index`` turns a corpus of articles into a ``TfidfIndex``: one sparse
TF-IDF row per article, fitted with scikit-learn's ``TfidfVectorizer`` on the
tokens from ``app.recommendation.text.preprocess_article``. The index owns the
mapping from article id to row, so a vector is always looked up by article id
and never by position.

TF-IDF weights depend on the whole corpus (the IDF of every term changes when
articles are added), so an index is a read-only snapshot of one corpus. Build
it once and reuse it rather than on every feed request (spec 11.4; the API
keeps it in ``app.recommendation.index_cache``); comparing vectors only makes
sense within one index, because each index has its own vocabulary (columns).

Everything stays sparse: vectors are SciPy CSR matrices and similarities are
computed with sparse products. Only the (small) score matrix is dense.
"""

import copy
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

import numpy as np
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from app.recommendation.text import preprocess_article

# Rounding can push the cosine of two non-negative vectors a hair outside 0..1.
SIMILARITY_MIN: Final = 0.0
SIMILARITY_MAX: Final = 1.0

# Vectors accepted by the similarity functions: one row per vector (a 1-D array
# is one vector). Index vectors are CSR matrices.
type Vectors = sparse.spmatrix | sparse.sparray | np.ndarray


class ArticleText(Protocol):
    """What the index needs from an article (``app.models.Article`` fits)."""

    @property
    def id(self) -> int: ...

    @property
    def title(self) -> str: ...

    @property
    def description(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ArticleDocument:
    """An article's id and text, detached from any database session."""

    id: int
    title: str
    description: str | None = None


def _pre_tokenized(tokens: list[str]) -> list[str]:
    """Analyzer for documents that are already token lists (module level so a
    fitted vectorizer stays picklable)."""
    return tokens


class TfidfIndex:
    """TF-IDF vectors of one corpus, addressed by article id.

    - ``article_ids[i]`` is the article whose vector is row ``i`` of ``matrix``.
      Ids are unique. (``build_tfidf_index`` orders them ascending.)
    - ``matrix`` has shape ``(len(article_ids), len(vocabulary))``. Rows built by
      ``build_tfidf_index`` are L2-normalized, and an article with no usable
      tokens has an all-zero row.
    - ``vocabulary`` lists the terms in column order.
    - ``vectorizer`` is the fitted ``TfidfVectorizer``, or ``None`` when the
      corpus is empty or has no usable tokens at all (then ``vocabulary`` is
      empty and ``matrix`` has no columns).

    Read-only guarantee: nothing reached through the public interface can change
    the index. The constructor copies the matrix and the vectorizer it is given,
    so the caller's objects stay independent of it. ``article_ids`` and
    ``vocabulary`` are tuples, and the attributes cannot be reassigned. Every
    matrix that is returned (``matrix``, ``vector``, ``vectors``) is a new CSR
    matrix with its own arrays, and ``vectorizer`` returns a deep copy, so
    changing a returned object never affects later results. ``matrix`` and
    ``vectorizer`` copy on every access; use ``vector``/``vectors`` for a few
    rows. The internal objects themselves are ordinary mutable Python, NumPy and
    scikit-learn objects: Python cannot hide them, so code that reaches into the
    underscore-prefixed attributes is outside this guarantee.
    """

    __slots__ = ("_article_ids", "_matrix", "_rows", "_vectorizer", "_vocabulary")

    def __init__(
        self,
        *,
        article_ids: Iterable[int],
        matrix: sparse.spmatrix | sparse.sparray,
        vocabulary: Iterable[str],
        vectorizer: TfidfVectorizer | None,
    ) -> None:
        ids = tuple(article_ids)
        terms = tuple(vocabulary)
        rows = {article_id: row for row, article_id in enumerate(ids)}
        if len(rows) != len(ids):
            raise ValueError("article ids must be unique")
        if matrix.shape != (len(ids), len(terms)):
            raise ValueError("matrix shape does not match the ids and vocabulary")
        self._article_ids = ids
        self._vocabulary = terms
        self._rows = rows
        self._matrix = sparse.csr_matrix(matrix, dtype=np.float64, copy=True)
        self._vectorizer = copy.deepcopy(vectorizer)

    def __repr__(self) -> str:
        return f"TfidfIndex(articles={len(self)}, terms={len(self._vocabulary)})"

    def __len__(self) -> int:
        return len(self._article_ids)

    def __contains__(self, article_id: object) -> bool:
        return article_id in self._rows

    @property
    def article_ids(self) -> tuple[int, ...]:
        """The indexed article ids, in row order."""
        return self._article_ids

    @property
    def vocabulary(self) -> tuple[str, ...]:
        """The terms, in column order."""
        return self._vocabulary

    @property
    def matrix(self) -> sparse.csr_matrix:
        """A copy of all vectors, one row per article (copies on every access)."""
        return self._matrix.copy()

    @property
    def vectorizer(self) -> TfidfVectorizer | None:
        """A deep copy of the fitted vectorizer (``None`` without a vocabulary).

        It was fitted on token lists, so ``transform`` expects the output of
        ``preprocess_article``, not raw text.
        """
        return copy.deepcopy(self._vectorizer)

    @property
    def is_empty(self) -> bool:
        """True if the index holds no articles."""
        return not self._article_ids

    def row_of(self, article_id: int) -> int:
        """The matrix row of ``article_id``; ``KeyError`` if it is not indexed."""
        try:
            return self._rows[article_id]
        except KeyError:
            raise KeyError(f"article {article_id} is not in the index") from None

    def vector(self, article_id: int) -> sparse.csr_matrix:
        """The article's TF-IDF vector: a new ``1 x len(vocabulary)`` CSR matrix."""
        return self.vectors([article_id])

    def vectors(self, article_ids: Sequence[int]) -> sparse.csr_matrix:
        """The articles' vectors, one row each, in the order the ids are given.

        Selecting rows builds a new CSR matrix with its own arrays.
        """
        rows = [self.row_of(article_id) for article_id in article_ids]
        return self._matrix[rows]

    def similarity(self, first_id: int, second_id: int) -> float:
        """Cosine similarity of two indexed articles, in 0..1."""
        return cosine_score(self.vector(first_id), self.vector(second_id))


def build_tfidf_index(articles: Iterable[ArticleText]) -> TfidfIndex:
    """Fit TF-IDF on the articles' ``title + description`` and index the vectors.

    Rows are ordered by article id, so the result does not depend on the order
    the articles arrive in. Raises ``ValueError`` if an article id appears more
    than once (two rows for one id would make the mapping ambiguous).

    Edge cases never raise: an empty corpus gives an empty index, and a corpus
    whose text is all stop words, punctuation or blanks gives an index with no
    vocabulary in which every article has a zero vector.

    ``TfidfVectorizer`` runs with its defaults (raw term counts, smoothed IDF,
    L2-normalized rows); the tokens come from ``preprocess_article``, so
    lower-casing, tokenization and stop-word removal happen exactly once, there.
    """
    by_id: dict[int, list[str]] = {}
    for article in articles:
        if article.id in by_id:
            raise ValueError(f"duplicate article id {article.id}")
        by_id[article.id] = preprocess_article(article.title, article.description)

    article_ids = tuple(sorted(by_id))
    documents = [by_id[article_id] for article_id in article_ids]

    if not any(documents):  # empty corpus, or no usable token in any article
        return TfidfIndex(
            article_ids=article_ids,
            matrix=sparse.csr_matrix((len(article_ids), 0), dtype=np.float64),
            vocabulary=(),
            vectorizer=None,
        )

    vectorizer = TfidfVectorizer(analyzer=_pre_tokenized, lowercase=False)
    matrix = sparse.csr_matrix(vectorizer.fit_transform(documents), dtype=np.float64)
    return TfidfIndex(
        article_ids=article_ids,
        matrix=matrix,
        vocabulary=tuple(vectorizer.get_feature_names_out()),
        vectorizer=vectorizer,
    )


# --- Cosine similarity -----------------------------------------------------------------------


def _as_csr(vectors: Vectors) -> sparse.csr_matrix:
    matrix = sparse.csr_matrix(vectors, dtype=np.float64)
    if matrix.nnz and matrix.data.min() < 0:
        raise ValueError("TF-IDF vectors cannot have negative values")
    return matrix


def cosine_similarities(
    first: Vectors,
    second: Vectors,
) -> np.ndarray:
    """Cosine similarity of every row of ``first`` with every row of ``second``.

    ``similarity(A, B) = A · B / (‖A‖ ‖B‖)``, computed on sparse rows. Returns a
    dense ``(rows of first, rows of second)`` array of scores in 0..1.

    - A zero vector has no direction: its similarity to anything is 0.
    - No rows on either side gives an empty result; vectors without columns
      (an index with no vocabulary) give all zeros.
    - Both sides must have the same number of columns, i.e. come from the same
      index. Negative values are rejected (TF-IDF weights are never negative),
      so clipping to 0..1 only removes floating-point rounding.
    """
    a, b = _as_csr(first), _as_csr(second)
    if a.shape[1] != b.shape[1]:
        raise ValueError(
            f"vectors have {a.shape[1]} and {b.shape[1]} columns; "
            "compare only vectors from the same TF-IDF index"
        )
    if a.shape[0] == 0 or b.shape[0] == 0 or a.shape[1] == 0:
        return np.zeros((a.shape[0], b.shape[0]), dtype=np.float64)
    scores = cosine_similarity(a, b, dense_output=True)
    return np.clip(scores, SIMILARITY_MIN, SIMILARITY_MAX)


def cosine_score(
    first: Vectors,
    second: Vectors,
) -> float:
    """Cosine similarity of two single vectors (each one row, or 1-D), in 0..1."""
    scores = cosine_similarities(first, second)
    if scores.shape != (1, 1):
        raise ValueError("cosine_score compares exactly one vector with one vector")
    return float(scores[0, 0])
