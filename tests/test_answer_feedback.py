"""Answer diagnosis names the kind of mistake without giving the answer away."""

from __future__ import annotations

import pytest

from lang_practice.answer_feedback import (
    Segment, compare_answers, diagnose_answer, edit_distance, strip_accents,
)
from lang_practice.data import present_tense_patterns
from lang_practice.gui import other_conjugation_forms


@pytest.mark.parametrize(
    ("answer", "expected", "english", "kind"),
    [
        ("porte", "porte", False, "correct"),
        ("ete", "été", False, "accents"),
        ("fenetre", "fenêtre", False, "accents"),
        ("prote", "porte", False, "close"),        # neighbouring letters swapped
        ("chein", "chien", False, "close"),
        ("mason", "maison", False, "close"),
        ("green apple", "apple green", True, "word_order"),
        ("le chat", "le chat noir", False, "missing"),
        ("le grand chat", "le chat", False, "extra"),
        ("chien", "chat", False, "wrong"),
    ],
)
def test_diagnosis_kinds(answer, expected, english, kind):
    diagnosis = diagnose_answer(answer, expected, english=english)
    assert diagnosis.kind == kind


@pytest.mark.parametrize(("answer", "expected"), [
    ("ete", "été"), ("prote", "porte"), ("green apple", "apple green"),
    ("le chat", "le chat noir"), ("chien", "chat"),
])
def test_a_wrong_answer_message_never_contains_the_answer(answer, expected):
    diagnosis = diagnose_answer(answer, expected, english=False)
    assert diagnosis.kind != "correct"
    assert expected not in diagnosis.message


def test_conjugation_names_the_subject_a_real_form_belongs_to():
    avoir = next(p for p in present_tense_patterns("french") if p.infinitive == "avoir")
    third = 2
    forms = other_conjugation_forms(avoir, third)
    accepted = avoir.accepted_form_answers(third, "il")

    for answer in ("avons", "nous avons"):
        diagnosis = diagnose_answer(answer, accepted[0], accepted[1:], english=False,
                                    other_forms=forms, infinitive="avoir")
        assert diagnosis.kind == "other_form"
        assert "“nous”" in diagnosis.message
        assert "avons" not in diagnosis.message

    infinitive = diagnose_answer("avoir", accepted[0], accepted[1:], english=False,
                                 other_forms=forms, infinitive="avoir")
    assert infinitive.kind == "infinitive"
    # The asked-for form is correct even though it is in the other-forms data.
    assert diagnose_answer("a", accepted[0], accepted[1:], english=False,
                           other_forms=forms).kind == "correct"


def test_a_form_shared_by_two_subjects_is_correct_for_either():
    parler = next(p for p in present_tense_patterns("french") if p.answers[0] == p.answers[2])
    accepted = parler.accepted_form_answers(2, "il")
    assert diagnose_answer(parler.answers[0], accepted[0], accepted[1:], english=False,
                           other_forms=other_conjugation_forms(parler, 2)).kind == "correct"


def test_closest_accepted_answer_is_used_for_comparison():
    diagnosis = diagnose_answer("avon", "nous avons", ("avons",), english=False)
    assert diagnosis.kind == "close"
    assert diagnosis.closest == "avons"


def test_empty_answer_is_not_correct():
    assert diagnose_answer("  ", "a", english=False).kind == "wrong"


def test_compare_marks_wrong_and_missing_characters_ignoring_case_not_accents():
    mine, answer = compare_answers("Ete", "été")
    assert mine == (Segment("E", "wrong"), Segment("t", "same"), Segment("e", "wrong"))
    assert answer == (Segment("é", "missing"), Segment("t", "same"), Segment("é", "missing"))

    mine, answer = compare_answers("le chat est maison", "Le chat est dans la maison")
    assert all(segment.kind == "same" for segment in mine)
    assert Segment("dans la ", "missing") in answer


def test_edit_distance_and_accent_stripping():
    assert edit_distance("prote", "porte") == 1
    assert edit_distance("kitten", "sitting") == 3
    assert edit_distance("", "abc") == 3
    assert strip_accents("fenêtre à côté") == "fenetre a cote"
