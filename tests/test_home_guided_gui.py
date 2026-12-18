from __future__ import annotations

import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

import lang_practice.gui as gui_module
import lang_practice.language_registry as language_registry
from lang_practice.gui import GuidedPracticeTab, HomeTab, LangPracticeApp
from lang_practice.review_db import ReviewDB, ReviewItem
from lang_practice.settings import AppSettings, load_settings
from lang_practice.sentence_readiness import SessionTargetEvidence, sentence_target_keys
from lang_practice.data import guided_sentences


@pytest.fixture(scope="module")
def app_factory():
    original_language = language_registry.active_language_key()
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        temp_path = Path(directory)
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(language_registry, "STATE_PATH", temp_path / "settings.json")
        real_db = ReviewDB
        database_number = 0
        monkeypatch.setattr(gui_module, "ReviewDB", lambda _path: real_db(temp_path / "review-0.sqlite3"))
        monkeypatch.setattr(gui_module, "tts_available", lambda: False)
        app: LangPracticeApp | None = None

        def make(language: str) -> LangPracticeApp:
            nonlocal app, database_number
            language_registry.set_active_module(language)
            if app is None:
                app = LangPracticeApp()
                app.withdraw()
            else:
                app.review_db.end_session(app.session_id)
                app.review_db.close()
                database_number += 1
                app.review_db = real_db(temp_path / f"review-{database_number}.sqlite3")
                app.session_id = app.review_db.start_session()
                app.session_metrics = gui_module.SessionMetrics()
                app._guided_states = {}
                app.registry = gui_module.build_exercise_registry()
                app._apply_window_title()
                app._build_tabs()
                app.notebook.select(app._tab_hosts["Home"])
            app.update()
            return app

        yield make

        if app is not None:
            # Keep this interpreter available to the keyboard module. Creating
            # a second Windows Tk interpreter in the same pytest process can
            # intermittently fail while rereading init.tcl.
            if app._session_timer_job:
                app.after_cancel(app._session_timer_job)
                app._session_timer_job = None
            app._flush_unfinished_attempts()
            app.review_db.end_session(app.session_id)
            app.review_db.close()
            app.withdraw()
        language_registry.set_active_module(original_language)
        monkeypatch.undo()


@pytest.mark.parametrize("language", ["french", "italian"])
def test_home_is_first_and_guided_session_completes_with_real_tk(app_factory, language):
    app = app_factory(language)
    assert [app.notebook.tab(tab_id, "text") for tab_id in app.notebook.tabs()] == [
        "Home", "Guided Practice", "Flashcards", "Flip Cards",
        "Sentence Practice", "Conjugation", "Review",
    ]
    home = app._tab_widgets["Home"]
    assert isinstance(home, HomeTab)
    assert home.due_var.get() == "0 due items"
    assert "Recommended next:" in home.recommendation_var.get()
    assert [button.cget("text") for button in home.focus_buttons] == [
        "Vocabulary", "Conjugation", "Sentences", "Review"
    ]

    home.continue_button.invoke()
    app.update()
    guided = app._tab_widgets["Guided Practice"]
    assert isinstance(guided, GuidedPracticeTab)
    assert guided.current_item is not None
    assert guided.listen_button.instate(["disabled"])

    for _ in range(8):
        if guided.current_item is None:
            break
        guided.answer_var.set(guided.current_item.correct_answer)
        guided.check_button.invoke()
        app.update()
        assert guided._attempt_state.resolved
        guided.next_button.invoke()
        app.update()

    assert guided.current_item is None
    state = app._guided_state()
    # A scaffolded sentence counts as helped, so it returns once unscaffolded
    # before the session ends; correct unaided answers do not return.
    returns = sum(state.relearn_returns.values())
    assert returns == 1
    assert state.completed == state.new_item_limit + returns
    assert state.pending_relearn == ()
    assert len(state.events) == state.completed
    assert f"Completed {state.completed}." in guided.prompt_var.get()
    assert "Recalled on a retry:" in guided.prompt_var.get()
    assert len(app.review_db.attempts(language=language)) == state.completed


@pytest.mark.parametrize("language", ["french", "italian"])
def test_guided_recap_and_support_text_fit_when_resizing(app_factory, monkeypatch, language):
    app = app_factory(language)
    app.deiconify()
    guided = app._tab_widgets["Guided Practice"]
    recap = "Completed 12. First-try: 0/0. Helped: 9. Skipped: 0. Targets to revisit: none."
    monkeypatch.setattr(guided, "_item_provider", lambda: None)
    monkeypatch.setattr(guided, "_recap_provider", lambda: recap)
    app._select_tab("Guided Practice")
    guided.load_next()
    guided.reason_var.set("This item was selected to revisit a target from your previous session. " * 3)
    guided.feedback_var.set("Try again using the sentence support and the pronunciation guide. " * 3)
    labels = (guided.kind_label, guided.reason_label, guided.prompt_label,
              guided.scaffold_label, guided.feedback_label)
    original_geometry = app.geometry()
    try:
        heights = []
        for width in (1208, 1080, 760, 1208):
            app.geometry(f"{width}x720")
            app.update()
            assert guided.prompt_var.get() == recap
            for label in labels:
                # The requested size reflects the space Tk needs to paint ALL
                # lines, so a smaller allocated width would clip the wording.
                assert label.winfo_reqwidth() <= label.winfo_width()
                assert label.winfo_reqheight() <= label.winfo_height()
                assert label.winfo_x() + label.winfo_width() <= guided.winfo_width()
            assert guided.prompt_label.winfo_x() + guided.prompt_label.winfo_width() <= guided.listen_button.winfo_x()
            assert app.help_panel.winfo_x() + app.help_panel.winfo_width() <= app.container.winfo_width()
            heights.append(guided.prompt_label.winfo_height())
        assert heights[2] > heights[0]
        assert heights[3] == heights[0]
        app._toggle_help_panel()
        app.update()
        assert guided.prompt_label.winfo_reqwidth() <= guided.prompt_label.winfo_width()
        assert guided.prompt_label.winfo_height() <= heights[0]
        app._toggle_help_panel()
        app.update()
        assert guided.prompt_label.winfo_height() == heights[0]
    finally:
        if not app.help_panel.winfo_manager():
            app._toggle_help_panel()
        app.geometry(original_geometry)


def test_guided_targeted_sentence_repair_keeps_support_and_focus(app_factory):
    app = app_factory("italian")
    sentence = guided_sentences("italian")[0]
    trouble = sentence_target_keys(sentence)[0]
    state = app._guided_state()
    state.completed = 1
    state.last_key = trouble
    state.presented.add(trouble)
    state.recent_trouble[trouble] = SessionTargetEvidence(misses=1)
    state.trouble_seen[trouble] = None

    app._select_tab("Guided Practice", start_guided=True)
    app.update()
    guided = app._tab_widgets["Guided Practice"]
    item = guided.current_item
    assert item is not None
    assert item.recommendation.source == "repair"
    assert item.sentence is not None
    assert item.recommendation.support_level == "Supported"
    assert guided.scaffold_var.get()
    assert guided._attempt_state.support_used == {"hint"}

    guided.answer_var.set("wrong")
    guided.check_button.invoke()
    assert not guided._attempt_state.resolved
    assert guided._trouble_target is not None
    assert "other sentence elements" in guided.feedback_var.get()
    assert app.help_panel.title_var.get() == "Targeted sentence lesson"

    before = guided._attempt_state
    guided.support_var.set("Independent")
    guided._change_support("Independent")
    assert guided._attempt_state is before
    assert guided._attempt_state.first_try_correct is False
    assert "No scaffold shown" in guided.scaffold_var.get()

    app.deiconify()
    app.focus_force()
    app.update()
    guided.answer_var.set(item.correct_answer)
    guided.check_button.invoke()
    app.update()
    assert state.events[-1].first_try_correct is False
    assert state.events[-1].support_used == frozenset({"hint"})
    assert guided.next_button.focus_get() == guided.next_button


def test_home_focused_links_keep_direct_tabs_available(app_factory):
    app = app_factory("french")
    home = app._tab_widgets["Home"]
    for button, expected in zip(
        home.focus_buttons,
        ("Flashcards", "Conjugation", "Sentence Practice", "Review"),
    ):
        app._select_tab("Home")
        button.invoke()
        app.update()
        assert app._active_exercise_name() == expected
        assert app._active_tab() is app._tab_widgets[expected]


@pytest.mark.parametrize("language", ["french", "italian"])
def test_guided_help_buttons_update_and_restore_the_guide(app_factory, language):
    app = app_factory(language)
    app._select_tab("Guided Practice", start_guided=True)
    app.update()
    guided = app._tab_widgets["Guided Practice"]
    item = guided.current_item
    assert item is not None
    initial = app.help_panel.text.get("1.0", "end-1c")

    app.help_panel.grid_remove()
    guided.hint_button.invoke()
    app.update()
    hint = app.help_panel.text.get("1.0", "end-1c")
    assert hint != initial
    assert "word length" in hint
    assert app.help_panel.grid_info()
    assert "hint" in guided._attempt_state.support_used

    app._select_tab("Home")
    app.update()
    app._select_tab("Guided Practice")
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == hint

    app.help_panel.grid_remove()
    guided.lesson_button.invoke()
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == item.lesson
    assert app.help_panel.title_var.get() == item.lesson_title
    assert app.help_panel.grid_info()

    # A conjugation lesson must stay hidden until the learner requests it,
    # including after leaving and returning to guided practice.
    pattern = gui_module.present_tense_patterns(language)[0]
    rec = replace(item.recommendation, destination_exercise_id="conjugation",
                  skill="verb_form", direction="target_form",
                  item_id=pattern.form_id("first_singular"))
    conjugation = app._guided_item_for(rec, [])
    guided._item_provider = lambda: conjugation
    guided.current_item = None
    guided.load_next()
    app.update()
    pronunciation = app.help_panel.text.get("1.0", "end-1c")
    assert pronunciation != conjugation.lesson
    app._select_tab("Home")
    app.update()
    app._select_tab("Guided Practice")
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == pronunciation
    guided.lesson_button.invoke()
    assert app.help_panel.text.get("1.0", "end-1c") == conjugation.lesson


def test_guided_progress_survives_close_and_reopen(app_factory):
    app = app_factory("french")
    app._select_tab("Guided Practice", start_guided=True)
    app.update()
    guided = app._tab_widgets["Guided Practice"]
    guided.answer_var.set(guided.current_item.correct_answer)
    guided.check_button.invoke()
    app.update()
    assert len(app.review_db.attempts(language="french")) == 1
    path = app.review_db.path
    app.review_db.end_session(app.session_id)
    app.review_db.close()
    app.review_db = ReviewDB(path)
    app.session_id = app.review_db.start_session()
    app._guided_states = {}
    app._build_tabs()
    app.notebook.select(app._tab_hosts["Home"])
    app.update()
    assert len(app.review_db.attempts(language="french")) == 1
    assert app._active_exercise_name() == "Home"


def test_progress_settings_and_doctor_menu_states_are_useful(app_factory):
    app = app_factory("french")
    top_menu = app.nametowidget(app.cget("menu"))
    labels = [top_menu.entrycget(index, "label") for index in range(top_menu.index("end") + 1)
              if top_menu.type(index) != "tearoff"]
    assert labels == ["Language", "View", "Settings", "Tools", "Help"]

    before = app.review_db.attempts(language="french")
    progress = app._show_progress()
    app.update()
    progress_text = next(widget for widget in progress.winfo_children()[0].winfo_children()
                         if isinstance(widget, tk.Text))
    assert "Due now:" in progress_text.get("1.0", "end")
    progress.destroy()

    doctor = app._show_doctor()
    app.update()
    doctor_text = next(widget for widget in doctor.winfo_children()[0].winfo_children()
                       if isinstance(widget, tk.Text))
    assert "Study database:" in doctor_text.get("1.0", "end")
    assert "Database health: OK" in doctor_text.get("1.0", "end")
    doctor.destroy()
    assert app.review_db.attempts(language="french") == before


def test_settings_apply_without_discarding_an_unresolved_attempt(app_factory):
    app = app_factory("french")
    app._select_tab("Guided Practice", start_guided=True)
    app.update()
    guided = app._tab_widgets["Guided Practice"]
    guided.answer_var.set("wrong")
    guided.check_button.invoke()
    assert guided._attempt_state.first_try_correct is False
    original_override = app._guided_state().support_override

    updated = AppSettings(20, 3, False, "Independent")
    app._apply_settings(updated, "french")
    assert app._tab_widgets["Guided Practice"] is guided
    assert guided._attempt_state.first_try_correct is False
    assert app._guided_state().goal == 20
    assert app._guided_state().new_item_limit == 3
    assert app._guided_state().support_override == original_override
    assert guided.listen_button.instate(["disabled"])
    assert load_settings() == updated


def test_language_switch_persists_an_attempted_unresolved_prompt(app_factory):
    app = app_factory("french")
    app._select_tab("Guided Practice", start_guided=True)
    app.update()
    guided = app._tab_widgets["Guided Practice"]
    guided.answer_var.set("wrong")
    guided.check_button.invoke()
    assert guided._attempt_state.first_try_correct is False
    assert app.review_db.attempts(language="french") == []

    app._switch_language("italian")
    events = app.review_db.attempts(language="french")
    assert len(events) == 1
    assert events[0].outcome == "incorrect"
    assert events[0].first_try_correct is False



@pytest.mark.parametrize("language,index,subject", [
    ("french", 2, "il"), ("french", 2, "elle"),
    ("french", 5, "ils"), ("french", 5, "elles"),
    ("italian", 2, "lui"), ("italian", 2, "lei"),
])
def test_conjugation_subject_answers_guide_and_audio(app_factory, monkeypatch, language, index, subject):
    from lang_practice.models import ConjugationPattern
    from lang_practice.exercises import answer_matches

    app = app_factory(language)
    monkeypatch.setattr("lang_practice.models.choice", lambda choices: subject if subject in choices else choices[0])
    pattern = gui_module.present_tense_patterns(language)[0]
    exercise = gui_module.ConjugationExercise(current_pattern=pattern, current_index=index)
    assert exercise.current_pronoun == subject
    full = pattern.full_answer(index, subject)
    assert exercise.check_answer(pattern.answers[index])
    assert exercise.check_answer(full)
    assert not exercise.check_answer("wrong " + pattern.answers[index])
    assert exercise.current_pronoun == subject

    focused = app._tab_widgets["Conjugation"]
    focused.exercise = exercise
    focused._update_prompt(pattern.infinitive, exercise.current_pronoun)
    assert focused._current_full_answer() == full
    assert focused.pronoun_ipa_var.get() == gui_module.to_ipa(subject)
    assert focused.pronoun_phonetic_var.get() == gui_module.to_phonetic(subject)
    requests = []
    monkeypatch.setattr(gui_module, "_queue_tts_request", lambda widget, indicator, text: requests.append(text))
    focused._tts_enabled = True
    focused._answer_audio_ready = True
    focused._listen_answer()
    assert requests == [full]

    rec, _, _ = app._planner_recommendation()
    person = "third_singular" if index == 2 else "third_plural"
    rec = replace(rec, destination_exercise_id="conjugation", skill="verb_form",
                  direction="target_form", item_id=pattern.form_id(person))
    item = app._guided_item_for(rec, [])
    assert item.prompt.startswith(f"Complete: {subject} ")
    assert item.correct_answer == full
    assert answer_matches(pattern.answers[index], item.correct_answer, item.accepted_answers)
    assert answer_matches(full, item.correct_answer, item.accepted_answers)
    guided = app._tab_widgets["Guided Practice"]
    guided._item_provider = lambda: item
    guided.load_next()
    assert not guided._attempt_state.support_used
    guided._lesson()
    assert "PRONUNCIATION GUIDE" in app.help_panel.text.get("1.0", "end-1c")
    assert gui_module.explain_pronunciation(full) in item.lesson
    guided._listen()
    assert requests[-1] == full
    guided.answer_var.set(pattern.answers[index])
    guided._check()
    assert guided._attempt_state.resolved


def test_conjugation_sentence_toggle_uses_recorded_flashcard_words(app_factory, monkeypatch):
    app = app_factory("italian")
    pattern = next(pattern for pattern in gui_module.present_tense_patterns() if pattern.id == "mangiare")
    monkeypatch.setattr("lang_practice.exercises.random_conjugation_pattern", lambda: pattern)
    tab = app._tab_widgets["Conjugation"]
    assert tab.sentence_button.instate(["disabled"])
    tab.next_button.invoke()
    assert tab.phrase_var.get() == "Io ______ (mangiare)"
    assert tab.translation_label.winfo_manager() == ""

    tab.answer_var.set("draft")
    tab.sentence_button.invoke()
    assert tab.answer_var.get() == "draft"
    assert "flashcard history" in tab.feedback_var.get()

    flashcards = app._tab_widgets["Flashcards"]
    words = {word.id: word for word in gui_module.vocabulary_items()}
    for word_id in ("pane", "mela"):
        flashcards.exercise.current_item = words[word_id]
        flashcards._display_item(words[word_id])
        flashcards._reveal_answer()

    tab.sentence_button.invoke()
    assert tab.sentence_button.cget("text") == "Return to verb practice"
    translations = {
        "Io ______ il pane.": "I eat the bread.",
        "Io ______ la mela.": "I eat the apple.",
    }
    first_prompt = tab.phrase_var.get()
    assert tab.translation_label.winfo_manager() == "grid"
    assert tab.translation_label.cget("text") == translations[first_prompt]
    tab.next_button.invoke()
    second_prompt = tab.phrase_var.get()
    assert {first_prompt, second_prompt} == translations.keys()
    assert tab.translation_label.cget("text") == translations[second_prompt]
    assert tab.exercise.current_pattern is pattern

    tab.answer_var.set("mangio")
    tab.check_button.invoke()
    assert tab.feedback_var.get() == f"Correct: {second_prompt.replace('______', 'mangio')}"
    attempts = app.review_db.attempts(language="italian", skill="verb_form")
    assert [(event.item_id, event.outcome) for event in attempts] == [
        (pattern.form_id("first_singular"), "correct")
    ]

    tab.next_pronoun_button.invoke()
    assert tab.phrase_var.get().startswith("Tu ______ ")
    assert tab.translation_label.cget("text").startswith("You eat ")
    tab.show_answer_button.invoke()
    assert tab.feedback_var.get().startswith("Answer: Tu mangi ")
    tab.sentence_button.invoke()
    assert tab.phrase_var.get() == "Tu ______ (mangiare)"
    assert tab.translation_label.winfo_manager() == ""
    assert tab.next_button.cget("text") == "New verb"
    assert tab.exercise.current_pattern is pattern


def test_screenshot_legacy_capire_opens_the_focused_lesson_and_keeps_history(app_factory):
    app = app_factory("italian")
    # Reproduce the actual stored row in the user's PNG, through Home's planner.
    app.review_db.record_attempt(language="italian", exercise="Conjugation",
                                 prompt="Io ______ (capire)", correct_answer="io capisco",
                                 user_answer="wrong", correct=False)
    due = app.review_db.due_items(language="italian")
    assert len(due) == 1
    app._select_tab("Home")
    app._tab_widgets["Home"].continue_button.invoke()
    app.update()
    guided = app._tab_widgets["Guided Practice"]
    assert guided.current_item.review_item == due[0]
    assert guided.current_item.recommendation.key is None
    assert guided.prompt_var.get() == "Io ______ (capire)"
    assert "capisco" not in app.help_panel.text.get("1.0", "end-1c")
    app.help_panel.grid_remove()
    guided.lesson_button.invoke()
    app.update()
    lesson = app.help_panel.text.get("1.0", "end-1c")
    title = app.help_panel.title_var.get()
    assert title == "Conjugation lesson: capire"
    assert gui_module.explain_pronunciation("capire", "italian") in lesson
    assert gui_module.explain_pronunciation("io capisco", "italian") in lesson
    assert "BUILD THE FORM" in lesson
    assert "PRESENT FORMS" in lesson
    assert "scheduling history" not in lesson
    assert app.help_panel.grid_info()
    assert guided._attempt_state.support_used == {"hint"}

    focused = app._tab_widgets["Conjugation"]
    pattern = next(p for p in gui_module.present_tense_patterns("italian") if p.infinitive == "capire")
    focused.exercise = gui_module.ConjugationExercise(current_pattern=pattern, current_index=0)
    focused._update_prompt("capire", "io")
    app._select_tab("Conjugation")
    focused._show_lesson(True)
    app.update()
    assert app.help_panel.title_var.get() == title
    assert app.help_panel.text.get("1.0", "end-1c") == lesson
    app._select_tab("Home")
    app._select_tab("Guided Practice")
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == lesson

    guided.answer_var.set("io capisco")
    guided.check_button.invoke()
    app.update()
    assert app.review_db.attempts(language="italian") == []
    assert app._guided_state().completed == 1
    assert app._guided_state().events[-1].support_used == frozenset({"hint"})
    assert due[0].id not in {item.id for item in app.review_db.due_items(language="italian")}


@pytest.mark.parametrize("language,part_of_speech", [
    (language, part_of_speech)
    for language in ("french", "italian")
    for part_of_speech in sorted({word.part_of_speech for word in gui_module.vocabulary_items(language=language)})
])
@pytest.mark.parametrize("direction", ["target_to_english", "english_to_target"])
def test_vocabulary_lessons_match_across_focused_guided_and_legacy_tabs(
    app_factory, monkeypatch, language, part_of_speech, direction
):
    app = app_factory(language)
    word = next(w for w in gui_module.vocabulary_items(language=language) if w.part_of_speech == part_of_speech)
    focused = app._tab_widgets["Flashcards"]
    focused.exercise.current_item = word
    focused.direction_var.set("English → target" if direction == "english_to_target" else "Target → English")
    focused._display_item(word)
    app._select_tab("Flashcards")
    focused.lesson_button.invoke()
    app.update()
    expected = app.help_panel.text.get("1.0", "end-1c")
    title = app.help_panel.title_var.get()
    assert f"{word.french} — {word.english}" in expected
    assert f"Part of speech: {part_of_speech}." in expected
    assert gui_module.explain_pronunciation(word.french, language) in expected
    assert focused._attempt_state.support_used == {"hint"}

    flip = app._tab_widgets["Flip Cards"]
    card = next(card for card in flip.exercise.deck if card.id == word.id and "vocabulary" in card.tags)
    flip.exercise.current_card = card
    flip._update_view(card)
    app._select_tab("Flip Cards")
    app.update()
    flip.lesson_button.invoke()
    assert app.help_panel.text.get("1.0", "end-1c") == expected

    rec, _, _ = app._planner_recommendation()
    rec = replace(rec, destination_exercise_id="flashcard", skill="vocabulary",
                  direction=direction, item_id=word.id)
    item = app._guided_item_for(rec, [])
    guided = app._tab_widgets["Guided Practice"]
    guided._item_provider = lambda: item
    guided.load_next()
    app._select_tab("Guided Practice")
    if direction == "english_to_target":
        guided.hint_button.invoke()
        hint = app.help_panel.text.get("1.0", "end-1c")
        assert word.french not in hint
        assert "word length" in hint
        assert "PRONUNCIATION GUIDE" not in hint
    guided.lesson_button.invoke()
    app.update()
    assert (app.help_panel.title_var.get(), app.help_panel.text.get("1.0", "end-1c")) == (title, expected)

    prompt, answer = (word.english, word.french) if direction == "english_to_target" else (word.french, word.english)
    old = ReviewItem(100, "Flashcards", prompt, answer, "", 0, 1, language=language)
    legacy_rec = replace(rec, destination_exercise_id="review", skill=None, direction=None,
                         item_id=None, source="due", queue_id=old.id)
    legacy = app._guided_item_for(legacy_rec, [old])
    guided._item_provider = lambda: legacy
    guided.current_item = None
    guided.load_next()
    guided.lesson_button.invoke()
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == expected

    monkeypatch.setattr(app, "_load_review_items", lambda: [old])
    app._select_tab("Review")
    app.update()
    app._tab_widgets["Review"].lesson_button.invoke()
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == expected
    app._select_tab("Flashcards")
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == expected


@pytest.mark.parametrize("language", ["french", "italian"])
def test_sentence_lessons_match_across_focused_guided_and_legacy(app_factory, language):
    app = app_factory(language)
    sentence = guided_sentences(language)[0]
    focused = app._tab_widgets["Sentence Practice"]
    focused.exercise.current_sentence = sentence
    focused._load_sentence(sentence)
    app._select_tab("Sentence Practice")
    focused.lesson_button.invoke()
    app.update()
    expected = app.help_panel.text.get("1.0", "end-1c")
    assert gui_module.explain_pronunciation(sentence.french, language) in expected
    assert sentence.english in expected
    assert sentence.target_notes[0].lesson in expected
    flip = app._tab_widgets["Flip Cards"]
    card = next(card for card in flip.exercise.deck if card.id == sentence.id)
    flip.exercise.current_card = card
    flip._update_view(card)
    app._select_tab("Flip Cards")
    app.update()
    flip.lesson_button.invoke()
    assert app.help_panel.text.get("1.0", "end-1c") == expected
    rec, _, _ = app._planner_recommendation()
    rec = replace(rec, destination_exercise_id="sentence", skill="sentence_translation",
                  direction="target_to_english", item_id=sentence.id, support_level="Independent")
    item = app._guided_item_for(rec, [])
    guided = app._tab_widgets["Guided Practice"]
    guided._item_provider = lambda: item
    guided.load_next()
    app._select_tab("Guided Practice")
    guided.lesson_button.invoke()
    app.update()
    assert app.help_panel.text.get("1.0", "end-1c") == expected
    old = ReviewItem(100, "Sentence Practice", sentence.french, sentence.english, "", 0, 1, language=language)
    rec = replace(rec, destination_exercise_id="review", skill=None, direction=None,
                  item_id=None, source="due", queue_id=old.id)
    assert app._guided_item_for(rec, [old]).lesson == expected


def _record_speech(monkeypatch) -> list[str]:
    """Capture spoken answers without network audio; auto-play is on."""
    spoken: list[str] = []
    monkeypatch.setattr(gui_module, "auto_play_enabled", lambda: True)
    monkeypatch.setattr(gui_module, "_queue_tts_request",
                        lambda _widget, _indicator, text, **_kw: spoken.append(text))
    return spoken


def test_guided_feedback_names_the_mistake_then_shows_and_speaks_the_answer(app_factory, monkeypatch):
    from lang_practice.data import present_tense_patterns
    from lang_practice.planner import PlannerRecommendation

    app = app_factory("french")
    spoken = _record_speech(monkeypatch)
    avoir = next(p for p in present_tense_patterns("french") if p.infinitive == "avoir")
    recommendation = PlannerRecommendation(
        "conjugation", "verb_form", "target_form", avoir.form_id("third_singular"),
        None, "test", "new", "french",
    )
    item = app._guided_item_for(recommendation, [])
    guided = app._tab_widgets["Guided Practice"]
    queue = iter([item, None])
    guided._item_provider = lambda: next(queue)
    guided.load_next()
    app.update()

    guided.answer_var.set("avons")
    guided.check_button.invoke()
    assert "“nous”" in guided.feedback_var.get()
    assert item.correct_answer not in guided.feedback_var.get()
    assert not guided._attempt_state.resolved
    assert spoken == []
    assert not guided.comparison.winfo_manager()

    guided.answer_var.set("a")
    guided.check_button.invoke()
    app.update()
    assert guided._attempt_state.resolved
    assert guided.feedback_var.get().startswith(f"Correct: {item.correct_answer} — avoir, ")
    assert spoken == [item.correct_answer]
    assert guided.comparison.winfo_manager() == "grid"
    assert guided.comparison.plain_text == "You wrote:\tavons\nAnswer:\ta"

    # Replaying the finished answer is not help, and Enter now moves on.
    guided.listen_button.configure(state=tk.NORMAL)
    guided._listen()
    assert spoken == [item.correct_answer, item.correct_answer]
    event = app.review_db.attempts(language="french", skill="verb_form")[-1]
    assert event.support_used == frozenset()
    assert guided.invoke_check_button()
    app.update()
    assert guided.current_item is None
    assert guided.kind_var.get() == "Session recap"
    assert not guided.comparison.winfo_manager()


def test_flashcards_pause_on_the_result_and_name_an_accent_slip(app_factory, monkeypatch):
    from lang_practice.answer_feedback import strip_accents

    app = app_factory("french")
    spoken = _record_speech(monkeypatch)
    tab = app._tab_widgets["Flashcards"]
    word = next(w for w in gui_module.vocabulary_items() if w.french == "fenêtre")
    tab.direction_var.set("English → target")
    tab.exercise.current_item = word
    tab._display_item(word)
    prompt = tab.prompt_var.get()

    tab.answer_var.set(strip_accents(word.french))
    tab.check_button.invoke()
    assert "accent" in tab.feedback_var.get()
    assert word.french not in tab.feedback_var.get()

    tab.answer_var.set(word.french)
    tab.check_button.invoke()
    app.update()
    assert tab.prompt_var.get() == prompt  # no jump past the result
    assert tab.feedback_var.get().startswith(f"Correct: {word.french} — {word.english}")
    assert tab.check_button.instate(["disabled"])
    assert tab.comparison.plain_text == f"You wrote:\tfenetre\nAnswer:\t{word.french}"
    assert tab.ipa_var.get()
    assert spoken == [word.french]

    assert tab.invoke_check_button()  # Enter → Next
    app.update()
    assert not tab.check_button.instate(["disabled"])
    assert tab.feedback_var.get() == ""
    assert not tab.comparison.winfo_manager()


def test_listening_to_the_answer_before_answering_counts_as_help(app_factory, monkeypatch):
    app = app_factory("french")
    spoken = _record_speech(monkeypatch)
    tab = app._tab_widgets["Flashcards"]
    word = gui_module.vocabulary_items()[0]
    tab.direction_var.set("English → target")
    tab.exercise.current_item = word
    tab._display_item(word)
    tab._play_audio()
    assert spoken == [word.french]
    assert tab._attempt_state.support_used == {"hint"}


def test_answer_audio_follows_its_setting(app_factory, monkeypatch):
    app_factory("french")
    monkeypatch.setattr(gui_module, "tts_available", lambda: True)
    gui_module.save_settings(replace(load_settings(), auto_play_answers=False))
    try:
        assert load_settings().auto_play_answers is False
        assert gui_module.auto_play_enabled() is False
        gui_module.save_settings(replace(load_settings(), auto_play_answers=True))
        assert gui_module.auto_play_enabled() is True
    finally:
        gui_module.save_settings(replace(load_settings(), auto_play_answers=True))
