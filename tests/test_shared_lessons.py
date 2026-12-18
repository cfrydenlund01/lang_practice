"""Historical prompt resolution, including language and subject ambiguity."""

import pytest

from lang_practice import language_registry
from lang_practice.lessons import review_lesson
from lang_practice.review_db import ReviewItem


@pytest.mark.parametrize("language", ["french", "italian"])
def test_every_historical_verb_subject_resolves_with_its_own_language(monkeypatch, language):
    # A historical row's language owns its pronunciation even if another
    # language is active. Several forms share endings, so test every subject.
    monkeypatch.setattr(language_registry, "_active_key", "italian" if language == "french" else "french")
    module = language_registry.get_module(language)
    for pattern in module.present_tense:
        for index, subjects in enumerate(pattern.pronouns):
            for subject in (subjects, *subjects.split("/")):
                answer = pattern.full_answer(index, subject)
                item = ReviewItem(1, "Conjugation", f"{subject.capitalize()} ______ ({pattern.infinitive})",
                                  answer, "wrong", 0, 1, language=language)
                lesson = review_lesson(item)
                assert lesson.title == f"Conjugation lesson: {pattern.infinitive}"
                assert pattern.english in lesson.content
                assert module.explain_conjugation(pattern) in lesson.content
                assert module.explain_pronunciation(answer) in lesson.content


@pytest.mark.parametrize("exercise,prompt,answer,target", [
    ("Conjugation", "Io ______ (retired_verb)", "io cantavo", "io cantavo"),
    ("Sentence Practice", "Il gatto dorme qui.", "The cat sleeps here.", "Il gatto dorme qui."),
    ("flashcard", "Translate to Italian: retired word", "parola", "parola"),
])
def test_removed_or_generated_content_still_gets_pronunciation(exercise, prompt, answer, target):
    item = ReviewItem(1, exercise, prompt, answer, "", 0, 1, language="italian")
    lesson = review_lesson(item)
    assert "PRONUNCIATION GUIDE" in lesson.content
    assert language_registry.get_module("italian").explain_pronunciation(target) in lesson.content
    assert "scheduling history" not in lesson.content
