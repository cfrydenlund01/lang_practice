"""Shared lessons for focused, guided, and historical review practice."""

from __future__ import annotations

from dataclasses import dataclass
import re

from .exercises import Card, answer_matches, normalize_answer
from .language_registry import get_module
from .models import ConjugationPattern, Sentence, VocabularyItem
from .review_db import ReviewItem


@dataclass(frozen=True)
class Lesson:
    title: str
    content: str


def vocabulary_hint(word: VocabularyItem) -> str:
    """Give a production clue without disclosing the translation."""
    lengths = " + ".join(str(len(part)) for part in word.french.split())
    clue = f"Hint: {word.part_of_speech}; word length: {lengths}."
    if word.gender:
        clue += f" Gender: {word.gender}."
    return clue


def vocabulary_lesson(word: VocabularyItem) -> Lesson:
    details = f"{word.french} — {word.english}\nPart of speech: {word.part_of_speech}."
    if word.gender:
        details += f" Gender: {word.gender}."
    module = get_module(word.language)
    return Lesson(f"Vocabulary lesson: {word.french}",
                  f"{details}\n\nPRONUNCIATION GUIDE\n{module.explain_pronunciation(word.french)}")


def conjugation_lesson(pattern: ConjugationPattern, full_answer: str | None) -> Lesson:
    module = get_module(pattern.language)
    rows = "\n".join(
        pattern.full_answer(index, subject)
        for index, subject in enumerate(pattern.pronouns)
    )
    pronunciation = module.explain_pronunciation(pattern.infinitive)
    if full_answer:
        pronunciation += f"\n\n{module.explain_pronunciation(full_answer)}"
    return Lesson(
        f"Conjugation lesson: {pattern.infinitive}",
        f"{pattern.infinitive} — {pattern.english}\n\n"
        f"PRONUNCIATION GUIDE\n{pronunciation}\n\n"
        f"{module.explain_conjugation(pattern)}\n\nPRESENT FORMS\n{rows}",
    )


def sentence_lesson(sentence: Sentence) -> Lesson:
    module = get_module(sentence.language)
    content = (f"{sentence.french}\nMeaning: {sentence.english}\n\n"
               f"PRONUNCIATION GUIDE\n{module.explain_pronunciation(sentence.french)}")
    if sentence.target_notes:
        content += "\n\nSENTENCE HELP\n" + "\n\n".join(note.lesson for note in sentence.target_notes)
    return Lesson("Sentence lesson", content)


def card_lesson(card: Card, language: str | None = None) -> Lesson:
    """Look up the source entry; flip cards contain only presentation fields."""
    module = get_module(language)
    catalog = module.vocabulary if "vocabulary" in card.tags else module.sentences
    source = next((entry for entry in catalog if entry.id == card.id), None)
    if isinstance(source, VocabularyItem):
        return vocabulary_lesson(source)
    if isinstance(source, Sentence):
        return sentence_lesson(source)
    return Lesson("Card lesson", f"{card.french} — {card.english}\n\nPRONUNCIATION GUIDE\n"
                  f"{module.explain_pronunciation(card.french)}")


def review_lesson(item: ReviewItem) -> Lesson:
    """Resolve old presentation-only rows without changing their study evidence.

    Old queues store e.g. ``Io ______ (capire)`` rather than a form ID. Match
    the subject and infinitive to the current catalog; never infer a form from
    its ending alone, since several subjects can share an answer.
    """
    module = get_module(item.language or None)
    prompt = item.prompt.removeprefix("Translate: ").strip()
    if item.exercise.casefold() == "conjugation":
        match = re.fullmatch(r"(?:Complete:\s*)?(.+?)\s+_+\s*\(([^)]+)\)", prompt, re.IGNORECASE)
        if match:
            subject, infinitive = (part.strip().casefold() for part in match.groups())
            for pattern in module.present_tense:
                if pattern.infinitive.casefold() != infinitive:
                    continue
                for index, subjects in enumerate(pattern.pronouns):
                    if subject == subjects or subject in subjects.split("/"):
                        return conjugation_lesson(pattern, pattern.full_answer(index, subject))
        # A removed verb can still have a useful pronunciation lesson.
        return Lesson("Conjugation pronunciation lesson",
                      f"Answer: {item.correct_answer}\n\nPRONUNCIATION GUIDE\n"
                      f"{module.explain_pronunciation(item.correct_answer)}")

    production_prefix = f"Translate to {module.label}: "
    production_prompt = prompt.removeprefix(production_prefix)
    sentence_match = next((sentence for sentence in module.sentences
                           if normalize_answer(prompt, english=False) == normalize_answer(sentence.french, english=False)
                           and answer_matches(item.correct_answer, sentence.english, sentence.accepted_answers)), None)
    if sentence_match and "sentence" in item.exercise.casefold():
        return sentence_lesson(sentence_match)
    for word in module.vocabulary:
        recognition = (normalize_answer(prompt, english=False) == normalize_answer(word.french, english=False)
                       and answer_matches(item.correct_answer, word.english, word.accepted_answers))
        production = (normalize_answer(production_prompt) == normalize_answer(word.english)
                      and normalize_answer(item.correct_answer, english=False)
                      == normalize_answer(word.french, english=False))
        if recognition or production:
            return vocabulary_lesson(word)
    if sentence_match:
        return sentence_lesson(sentence_match)

    # Generated or retired content has no catalog entry. Its stored target text
    # still supports the same pronunciation engine as current words/sentences.
    target = item.correct_answer if prompt.startswith(production_prefix) else prompt
    return Lesson("Review lesson", f"{item.prompt}\nAnswer: {item.correct_answer}\n\n"
                  f"PRONUNCIATION GUIDE\n{module.explain_pronunciation(target)}")
