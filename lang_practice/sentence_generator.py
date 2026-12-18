"""Delegate sentence generation to the active language module."""

from __future__ import annotations

from dataclasses import dataclass
from random import choice
from typing import AbstractSet, Sequence

from .language_registry import get_module
from .models import ConjugationComplement, ConjugationPattern, Sentence


@dataclass(frozen=True)
class ConjugationSentence:
    prompt: str
    answer: str
    english: str
    complement: ConjugationComplement


_ENGLISH_THIRD_PERSON = {
    "can": "can",
    "do": "does",
    "finish": "finishes",
    "go": "goes",
    "have": "has",
    "must": "must",
    "study": "studies",
}


def _english_present(verb: str, index: int) -> str:
    if verb == "be":
        return ("am", "are", "is", "are", "are", "are")[index]
    if index == 2:
        return _ENGLISH_THIRD_PERSON.get(verb, f"{verb}s")
    return verb


def generate_sentence(category: str | None = None, language: str | None = None) -> Sentence:
    module = get_module(language)
    return module.generate_sentence(category)


def conjugation_complements(
    pattern: ConjugationPattern, practiced_ids: AbstractSet[str],
) -> list[ConjugationComplement]:
    """Find sentence endings using only practiced vocabulary for this verb."""
    module = get_module(pattern.language)
    words = [word for word in module.vocabulary if word.id in practiced_ids]
    return module.conjugation_complements(pattern.id, words)


def generate_conjugation_sentence(
    pattern: ConjugationPattern,
    index: int,
    pronoun: str,
    complements: Sequence[ConjugationComplement],
    *,
    previous: ConjugationSentence | None = None,
) -> ConjugationSentence:
    options = [item for item in complements if previous is None or item != previous.complement]
    complement = choice(options or complements)
    subject_verb = pattern.full_answer(index, pronoun).capitalize()
    subject = subject_verb.removesuffix(pattern.answers[index])
    third_person = "She" if pronoun in {"elle", "lei"} else "He"
    english_subject = ("I", "You", third_person, "We", "You", "They")[index]
    english_verb = _english_present(complement.english_verb, index)
    return ConjugationSentence(
        prompt=f"{subject}______ {complement.target}.",
        answer=f"{subject_verb} {complement.target}.",
        english=f"{english_subject} {english_verb} {complement.english_ending}.",
        complement=complement,
    )
