"""Answer grading must not accept incomplete target-language answers."""

from __future__ import annotations

from lang_practice.data import present_tense_patterns
from lang_practice.exercises import ConjugationExercise, answer_matches, normalize_answer


def test_english_answers_still_tolerate_articles_contractions_and_punctuation() -> None:
    assert answer_matches("the apple", "apple")
    assert answer_matches("An apple.", "apple")
    assert answer_matches("I'm here", "I am here")
    assert answer_matches("it’s good", "it is good")


def test_english_article_alone_is_not_a_correct_answer() -> None:
    assert not answer_matches("the", "a")
    assert not answer_matches("", "a")


def test_target_language_keeps_words_that_look_like_english_articles() -> None:
    # French "a" (avoir) and Italian "a" (preposition) are real words.
    assert normalize_answer("il a", english=False) == "il a"
    assert not answer_matches("il", "il a", ("a",), english=False)
    assert answer_matches("a", "il a", ("a",), english=False)
    assert answer_matches("Il  a!", "il a", english=False)
    assert answer_matches("j’ai", "j'ai", english=False)
    assert not answer_matches("ete", "été", english=False)


def test_avoir_drill_rejects_the_bare_pronoun() -> None:
    avoir = next(p for p in present_tense_patterns("french") if p.infinitive == "avoir")
    exercise = ConjugationExercise(current_pattern=avoir, current_index=2)
    pronoun = exercise.current_pronoun
    assert not exercise.check_answer(pronoun)
    assert exercise.check_answer("a")
    assert exercise.check_answer(f"{pronoun} a")
