"""Offline recommendation evaluation (master spec 11.11). Not part of the API.

Nothing in the running application imports this package: it is run by hand,
from ``backend/``::

    python -m app.recommendation.evaluation [--k 5 10] [--per-user]

Methodology:

- Dataset (:mod:`.dataset`): a small, manually labelled, illustrative dataset
  written for this evaluation. It is not real user data, so its results show
  how the approaches behave on these cases; they do not measure real-world
  quality. Labels are binary and lie outside each user's own history; likes and
  dislikes are inputs, never ground truth.
- Approaches (:mod:`.runner`): the chronological baseline, the explicit
  category baseline, TF-IDF content-based filtering and the TF-IDF hybrid
  ranking, all reusing ``app.recommendation`` (index, profile and ranking) and
  ranking the same candidates at the same fixed moment.
- Metrics (:mod:`.metrics`): Precision@K, Recall@K, NDCG@K (binary relevance),
  intra-list diversity (mean pairwise Jaccard distance of category sets) and
  catalog coverage, with their standard definitions.
- K: 5 by default, the cut-off of interest, because each user has 4 to 7
  relevant articles, so a perfect top 5 is possible for every user and both
  precision and recall stay informative; 10 is also reported, by default.
- Aggregation: per-user metrics are averaged over users; catalog coverage is
  the share of the catalog appearing in at least one user's top K.
"""
