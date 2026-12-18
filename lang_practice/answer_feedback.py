"""Pure answer diagnosis and comparison for learner feedback.

A wrong answer gets a short diagnosis that says *what kind* of mistake it is
(accents only, a letter off, word order, a form for another subject) without
disclosing the answer, so the learner can still retry from memory. Once an
item is finished, :func:`compare_answers` marks exactly which characters
differ between the learner's attempt and the answer.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Sequence
import unicodedata

from .exercises import answer_matches, normalize_answer


CORRECT = "correct"
OTHER_FORM = "other_form"
INFINITIVE = "infinitive"
ACCENTS = "accents"
WORD_ORDER = "word_order"
MISSING = "missing"
EXTRA = "extra"
CLOSE = "close"
WRONG = "wrong"

# Lower is more specific, and wins when several accepted answers apply.
_PRIORITY = {kind: rank for rank, kind in enumerate(
    (CORRECT, OTHER_FORM, INFINITIVE, ACCENTS, WORD_ORDER, MISSING, EXTRA, CLOSE, WRONG)
)}


@dataclass(frozen=True)
class AnswerDiagnosis:
    kind: str
    # Learner-facing; never contains the expected answer.
    message: str
    # The expected or accepted answer closest to the learner's, for comparison.
    closest: str

    @property
    def is_specific(self) -> bool:
        """True when the mistake was identified more precisely than "wrong"."""
        return self.kind not in (CORRECT, WRONG)


@dataclass(frozen=True)
class Segment:
    text: str
    # "same", "wrong" (only in the learner's answer), or "missing" (only in the answer).
    kind: str


def strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value)
    return unicodedata.normalize(
        "NFC", "".join(char for char in decomposed if unicodedata.category(char) != "Mn")
    )


def edit_distance(left: str, right: str) -> int:
    """Edit distance counting a swap of two neighbouring letters as one edit.

    Typing *prote* for *porte* is one slip, not two; plain Levenshtein
    distance would count it as two substitutions.
    """

    rows = [list(range(len(right) + 1))]
    for row, left_char in enumerate(left, start=1):
        current = [row]
        for column, right_char in enumerate(right, start=1):
            cost = min(
                rows[row - 1][column] + 1,
                current[column - 1] + 1,
                rows[row - 1][column - 1] + (left_char != right_char),
            )
            if (row > 1 and column > 1 and left_char == right[column - 2]
                    and left[row - 2] == right_char):
                cost = min(cost, rows[row - 2][column - 2] + 1)
            current.append(cost)
        rows.append(current)
    return rows[-1][-1]


def _close_threshold(expected: str) -> int:
    length = len(expected)
    return 1 if length <= 6 else 2 if length <= 14 else 3


def diagnose_answer(
    answer: str,
    expected: str,
    accepted: Sequence[str] = (),
    *,
    english: bool = True,
    other_forms: Sequence[tuple[str, Sequence[str]]] = (),
    infinitive: str | None = None,
) -> AnswerDiagnosis:
    """Classify an answer against every accepted option.

    ``other_forms`` lists ``(subject label, accepted answers)`` for the same
    verb's other subjects, so a conjugation answer that is a real form for the
    wrong subject can be named as such.
    """

    options = tuple(option for option in (expected, *accepted) if option)
    if answer_matches(answer, expected, accepted, english=english):
        return AnswerDiagnosis(CORRECT, "Correct.", _closest(answer, options, english))

    normalized = normalize_answer(answer, english=english)
    if not normalized:
        return AnswerDiagnosis(WRONG, "Type your answer first.", expected)
    closest = _closest(answer, options, english)

    for label, forms in other_forms:
        if any(normalized == normalize_answer(form, english=english) for form in forms):
            return AnswerDiagnosis(
                OTHER_FORM,
                f"That is a real form of this verb, but it goes with “{label}”. "
                "Which form matches this subject?",
                closest,
            )
    if infinitive and normalized == normalize_answer(infinitive, english=english):
        return AnswerDiagnosis(
            INFINITIVE, "That is the infinitive. Change it to match the subject.", closest
        )

    candidates = [_classify(normalized, option, english) for option in options]
    kind, _distance, option = min(candidates, key=lambda candidate: (_PRIORITY[candidate[0]], candidate[1]))
    return AnswerDiagnosis(kind, _MESSAGES[kind](_distance), option)


def _classify(normalized: str, option: str, english: bool) -> tuple[str, int, str]:
    target = normalize_answer(option, english=english)
    distance = edit_distance(normalized, target)
    if strip_accents(normalized) == strip_accents(target):
        return ACCENTS, distance, option
    answer_words, target_words = normalized.split(), target.split()
    if len(target_words) > 1 and Counter(answer_words) == Counter(target_words):
        return WORD_ORDER, distance, option
    if _is_sub_multiset(answer_words, target_words):
        return MISSING, distance, option
    if _is_sub_multiset(target_words, answer_words):
        return EXTRA, distance, option
    if edit_distance(strip_accents(normalized), strip_accents(target)) <= _close_threshold(target):
        return CLOSE, distance, option
    return WRONG, distance, option


def _is_sub_multiset(smaller: Sequence[str], larger: Sequence[str]) -> bool:
    return 0 < len(smaller) < len(larger) and not Counter(smaller) - Counter(larger)


_MESSAGES = {
    ACCENTS: lambda _d: "Almost: the letters are right, but an accent is missing or different.",
    WORD_ORDER: lambda _d: "You have the right words, but not in the right order.",
    MISSING: lambda _d: "Part of the answer is missing.",
    EXTRA: lambda _d: "Your answer has an extra word.",
    CLOSE: lambda distance: (
        "Very close: one letter is wrong, missing, or extra." if distance <= 1
        else "Close: a couple of letters are off."
    ),
    WRONG: lambda _d: "Not quite.",
}


def _closest(answer: str, options: Sequence[str], english: bool) -> str:
    normalized = normalize_answer(answer, english=english)
    return min(options, key=lambda option: edit_distance(normalized, normalize_answer(option, english=english)))


def compare_answers(yours: str, correct: str) -> tuple[tuple[Segment, ...], tuple[Segment, ...]]:
    """Mark the characters that differ, ignoring case but not accents.

    Returns the learner's answer split into "same"/"wrong" segments and the
    correct answer split into "same"/"missing" segments.
    """

    yours, correct = yours.strip(), correct.strip()
    matcher = SequenceMatcher(None, _fold_case(yours), _fold_case(correct), autojunk=False)
    left: list[Segment] = []
    right: list[Segment] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            _append(left, yours[i1:i2], "same")
            _append(right, correct[j1:j2], "same")
        else:
            _append(left, yours[i1:i2], "wrong")
            _append(right, correct[j1:j2], "missing")
    return tuple(left), tuple(right)


def _fold_case(value: str) -> str:
    # Per-character lowering keeps indices aligned with the original text.
    return "".join(char.lower() if len(char.lower()) == 1 else char for char in value)


def _append(segments: list[Segment], text: str, kind: str) -> None:
    if not text:
        return
    if segments and segments[-1].kind == kind:
        segments[-1] = Segment(segments[-1].text + text, kind)
    else:
        segments.append(Segment(text, kind))
