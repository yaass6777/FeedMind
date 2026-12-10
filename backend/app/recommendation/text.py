"""Article text preprocessing for content-based recommendation (master spec 11.4).

The input is the article's ``title + description``; no article body is ever used.
Titles and descriptions are already plain text (ingestion strips HTML with
``app.ingestion.normalize.clean_text``), so only word-level processing is left:

1. Combine: the title, then the description if there is one.
2. Normalize: Unicode NFKC (so full-width letters and ligatures become ordinary
   characters), case folding (a stronger, Unicode-aware lowercase), and removal
   of accents from Latin letters (``café`` becomes ``cafe``).
3. Tokenize: maximal runs of letters and digits, each with the combining marks
   that follow it. Punctuation, underscores and whitespace separate tokens, so
   ``covid-19`` gives ``covid`` and ``19``, and ``apple's`` gives ``apple`` (the
   lone ``s`` is dropped, see below).
4. Filter: tokens shorter than ``MIN_TOKEN_LENGTH`` and English stop words
   (scikit-learn's ``ENGLISH_STOP_WORDS``) are removed.

Combining marks (Unicode category M) are only removed after a Latin letter. In
other scripts they are part of the spelling: Devanagari vowel signs and the
virama, Arabic vowel marks and shadda, and the Cyrillic breve of ``й`` are all
kept, and they never split a word. A letter counts as Latin when its Unicode
name starts with ``LATIN`` (the standard library has no script property).

Limitations: accent folding is all-or-nothing for Latin letters, so it also
merges words that differ only by accent (Spanish ``año`` and ``ano``; stacked
Vietnamese marks are removed too). Other scripts get no folding of optional
marks, so vocalized and unvocalized Arabic spellings stay different tokens.
Zero-width joiners and non-joiners (used inside some Persian and Indic words)
separate tokens. Lengths are counted in code points, not visible characters.

Everything here is pure and deterministic: no I/O, no randomness, and the same
input always gives the same tokens in the same order. Missing, empty or
whitespace-only text gives an empty token list, never an exception.
"""

import unicodedata
from typing import Final

from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS

STOP_WORDS: Final[frozenset[str]] = frozenset(ENGLISH_STOP_WORDS)
MIN_TOKEN_LENGTH: Final = 2  # code points


def combine_article_text(title: str | None, description: str | None) -> str:
    """The text an article is represented by: ``title + description``.

    The parts are joined with a single space so the last word of the title and
    the first word of the description never run together. A missing (``None``),
    empty or whitespace-only part is left out, so an article without a
    description is represented by its title alone.
    """
    parts = (part.strip() for part in (title, description) if part is not None)
    return " ".join(part for part in parts if part)


def _is_mark(ch: str) -> bool:
    """True for combining marks (Unicode categories Mn, Mc and Me)."""
    return unicodedata.category(ch).startswith("M")


def _is_latin(ch: str) -> bool:
    return unicodedata.name(ch, "").startswith("LATIN ")


def _strip_latin_marks(text: str) -> str:
    """Drop combining marks that follow a Latin letter; keep every other mark.

    ``text`` must be decomposed (NFD), so accents are separate marks.
    """
    kept: list[str] = []
    base: str | None = None  # the last character that is not a mark
    for ch in text:
        if not _is_mark(ch):
            base = ch
        elif base is not None and _is_latin(base):
            continue
        kept.append(ch)
    return "".join(kept)


def normalize_text(text: str) -> str:
    """NFKC, case-folded text without accents on Latin letters (NFC result).

    Punctuation and spacing are left as they are; marks in other scripts are
    kept (see the module docstring).
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    decomposed = unicodedata.normalize("NFD", folded)
    return unicodedata.normalize("NFC", _strip_latin_marks(decomposed))


def _split_words(text: str) -> list[str]:
    """Runs of letters and digits, each with the combining marks that follow it.

    Every other character (punctuation, underscores, whitespace) separates
    words. A mark with no letter or digit before it is dropped.
    """
    words: list[str] = []
    current: list[str] = []
    for ch in text:
        if ch.isalnum() or (current and _is_mark(ch)):
            current.append(ch)
        elif current:
            words.append("".join(current))
            current = []
    if current:
        words.append("".join(current))
    return words


def tokenize(text: str | None) -> list[str]:
    """Normalized tokens of ``text`` without stop words or very short tokens.

    Token order follows the text and repeated words are kept, because term
    frequency matters to TF-IDF. ``None`` and blank text give ``[]``.
    """
    if not text:
        return []
    return [
        token
        for token in _split_words(normalize_text(text))
        if len(token) >= MIN_TOKEN_LENGTH and token not in STOP_WORDS
    ]


def preprocess_article(title: str | None, description: str | None) -> list[str]:
    """The tokens that represent one article (``title + description``)."""
    return tokenize(combine_article_text(title, description))
