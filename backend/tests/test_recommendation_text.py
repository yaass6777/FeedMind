"""Unit tests for article text preprocessing (master spec 11.4; no I/O)."""

import unicodedata

import pytest

from app.recommendation.text import (
    MIN_TOKEN_LENGTH,
    STOP_WORDS,
    combine_article_text,
    normalize_text,
    preprocess_article,
    tokenize,
)

# --- combine_article_text -----------------------------------------------------------------


def test_title_and_description_are_joined_with_a_space() -> None:
    assert (
        combine_article_text("Rust release", "Compiler speedups")
        == "Rust release Compiler speedups"
    )


@pytest.mark.parametrize("description", [None, "", "   ", "\n\t "])
def test_missing_or_blank_description_leaves_the_title(description: str | None) -> None:
    assert combine_article_text("Rust release", description) == "Rust release"


def test_surrounding_whitespace_is_trimmed() -> None:
    assert combine_article_text("  Rust  ", "  compiler ") == "Rust compiler"


@pytest.mark.parametrize(
    ("title", "description"),
    [(None, None), ("", None), ("", ""), ("   ", "\n"), (None, "  ")],
)
def test_blank_title_and_description_give_empty_text(
    title: str | None, description: str | None
) -> None:
    assert combine_article_text(title, description) == ""


def test_description_alone_is_kept_when_title_is_blank() -> None:
    assert combine_article_text("  ", "Compiler speedups") == "Compiler speedups"


# --- preprocess_article -------------------------------------------------------------------


def test_normal_title_and_description() -> None:
    tokens = preprocess_article(
        "NASA launches new Moon rocket",
        "The Artemis rocket lifted off from Florida on Tuesday.",
    )

    assert tokens == [
        "nasa",
        "launches",
        "new",
        "moon",
        "rocket",
        "artemis",
        "rocket",
        "lifted",
        "florida",
        "tuesday",
    ]


@pytest.mark.parametrize("description", [None, "", "   "])
def test_title_is_processed_without_a_description(description: str | None) -> None:
    assert preprocess_article("Moon Rocket Launch", description) == [
        "moon",
        "rocket",
        "launch",
    ]


def test_title_and_description_words_do_not_run_together() -> None:
    assert preprocess_article("Moon", "Rocket") == ["moon", "rocket"]


def test_mixed_case_is_lowercased() -> None:
    assert preprocess_article("ROCKET Rocket rOcKeT", None) == ["rocket"] * 3


def test_repeated_words_are_kept_for_term_frequency() -> None:
    assert preprocess_article("rocket", "rocket rocket") == ["rocket"] * 3


@pytest.mark.parametrize(
    ("title", "description"),
    [(None, None), ("", ""), ("   ", "\t\n  "), ("", None)],
)
def test_empty_input_gives_no_tokens(
    title: str | None, description: str | None
) -> None:
    assert preprocess_article(title, description) == []


# --- tokenize: stop words, punctuation, whitespace ----------------------------------------


def test_stop_words_are_removed() -> None:
    assert tokenize("The rocket and the moon are in the sky") == [
        "rocket",
        "moon",
        "sky",
    ]


def test_text_of_only_stop_words_gives_no_tokens() -> None:
    assert tokenize("The and of to in IS Was") == []


def test_stop_words_are_matched_after_lowercasing() -> None:
    assert tokenize("THE Rocket") == ["rocket"]


def test_stop_word_list_is_english_and_lowercase() -> None:
    assert {"the", "and", "of", "is"} <= STOP_WORDS
    assert all(word == word.lower() for word in STOP_WORDS)


def test_punctuation_separates_and_is_removed() -> None:
    assert tokenize("Rocket!!! Launch... (Moon), mission: success?") == [
        "rocket",
        "launch",
        "moon",
        "mission",
        "success",
    ]


def test_hyphens_slashes_and_underscores_split_words() -> None:
    assert tokenize("covid-19 input/output snake_case") == [
        "covid",
        "19",
        "input",
        "output",
        "snake",
        "case",
    ]


def test_apostrophes_split_and_lone_letters_are_dropped() -> None:
    assert tokenize("Apple's rocket’s") == ["apple", "rocket"]


def test_all_whitespace_kinds_separate_tokens() -> None:
    assert tokenize("rocket\tmoon\nlaunch sky  \r\n mars") == [
        "rocket",
        "moon",
        "launch",
        "sky",
        "mars",
    ]


def test_punctuation_only_text_gives_no_tokens() -> None:
    assert tokenize("!!! ... --- ??? ()") == []


@pytest.mark.parametrize("text", [None, "", " ", "\n\t"])
def test_blank_text_gives_no_tokens(text: str | None) -> None:
    assert tokenize(text) == []


def test_tokens_shorter_than_the_minimum_are_dropped() -> None:
    assert MIN_TOKEN_LENGTH == 2
    assert tokenize("x rocket 5 ai") == ["rocket", "ai"]


def test_numbers_are_kept() -> None:
    assert tokenize("Top 10 rockets of 2026") == ["10", "rockets", "2026"]


# --- normalization ------------------------------------------------------------------------


def test_accents_are_removed() -> None:
    assert tokenize("Café Pokémon naïve") == ["cafe", "pokemon", "naive"]


def test_composed_and_decomposed_accents_match() -> None:
    assert tokenize("café") == tokenize("café") == ["cafe"]


def test_full_width_characters_and_ligatures_are_normalized() -> None:
    assert tokenize("ＲＯＣＫＥＴ ﬁnance") == ["rocket", "finance"]


def test_case_folding_handles_non_ascii_letters() -> None:
    assert tokenize("STRASSE straße") == ["strasse", "strasse"]


def test_non_latin_scripts_are_tokenized() -> None:
    assert tokenize("Москва 東京") == ["москва", "東京"]


def test_normalize_text_keeps_punctuation_and_spacing() -> None:
    assert normalize_text("Café, ROCKET!") == "cafe, rocket!"


# --- combining marks outside Latin script ---------------------------------------------------


def _marks(text: str) -> list[str]:
    return sorted(ch for ch in text if unicodedata.category(ch).startswith("M"))


def test_latin_accents_are_still_normalized() -> None:
    assert normalize_text("café") == "cafe"
    assert normalize_text("CAFÉ") == "cafe"


def test_stacked_latin_marks_are_all_removed() -> None:
    assert tokenize("Việt Nam") == ["viet", "nam"]


def test_devanagari_word_keeps_its_vowel_signs_and_virama() -> None:
    word = "हिन्दी"

    assert normalize_text(word) == word
    assert tokenize(word) == [word]
    assert tokenize(word) != ["नद"]


def test_devanagari_marks_do_not_split_words() -> None:
    assert tokenize("हिन्दी समाचार") == ["हिन्दी", "समाचार"]


def test_devanagari_nukta_is_kept() -> None:
    word = "क़ानून"

    (token,) = tokenize(word)

    assert token == unicodedata.normalize("NFC", word)
    assert "़" in token  # DEVANAGARI SIGN NUKTA


def test_arabic_vowel_marks_and_shadda_are_kept() -> None:
    word = "العَرَبِيَّة"

    (token,) = tokenize(word)

    assert token == unicodedata.normalize("NFC", word)
    assert _marks(token) == _marks(word)
    assert len(_marks(token)) == 5  # 3 fatha, kasra, shadda


def test_vocalized_and_plain_arabic_stay_distinct() -> None:
    """Optional Arabic marks are not folded (a documented limitation)."""
    assert tokenize("العَرَبِيَّة") != tokenize("العربية")


def test_cyrillic_short_i_keeps_its_breve() -> None:
    assert tokenize("Йод") == ["йод"]


def test_greek_accents_are_kept() -> None:
    assert tokenize("Αθήνα") == ["αθήνα"]


def test_latin_and_other_scripts_in_one_text() -> None:
    assert tokenize("Café हिन्दी naïve العَرَبِيَّة") == [
        "cafe",
        "हिन्दी",
        "naive",
        unicodedata.normalize("NFC", "العَرَبِيَّة"),
    ]


def test_mark_without_a_letter_before_it_is_dropped() -> None:
    assert tokenize("́ rocket ि") == ["rocket"]


def test_non_latin_tokenization_is_deterministic() -> None:
    text = "हिन्दी समाचार العَرَبِيَّة"

    assert len({tuple(tokenize(text)) for _ in range(5)}) == 1


# --- determinism ----------------------------------------------------------------------------


def test_preprocessing_is_deterministic() -> None:
    title, description = "NASA's Moon Rocket — Launch Day!", "Artemis lifts off."

    results = {tuple(preprocess_article(title, description)) for _ in range(5)}

    assert results == {("nasa", "moon", "rocket", "launch", "day", "artemis", "lifts")}
