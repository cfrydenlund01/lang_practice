import tkinter as tk
from tkinter import ttk

import pytest

from lang_practice.exercises import FlashcardExercise
from lang_practice.gui import (
    ConjugationTab, FlashcardTab, KeyboardNavigableTab, LangPracticeApp,
    PronunciationHelpPanel, ReviewTab, SentencePracticeTab,
)


@pytest.fixture(scope="module")
def tk_root():
    # Reuse the integration-test interpreter when the full suite runs. Tk on
    # Windows can intermittently fail to reread init.tcl for a second
    # interpreter even though each module passes alone.
    window = tk._default_root if tk._default_root is not None else tk.Tk()
    window.deiconify()
    window.update()
    try:
        yield window
    finally:
        if window.winfo_exists():
            window.destroy()


@pytest.fixture
def root(tk_root):
    yield tk_root
    for key in ("<Return>", "<KP_Enter>", "<FocusIn>"):
        tk_root.unbind_all(key)
    for child in list(tk_root.winfo_children()):
        child.destroy()


@pytest.mark.parametrize("tab_class", [FlashcardTab, ConjugationTab, SentencePracticeTab, ReviewTab])
@pytest.mark.parametrize("key", ["<Return>", "<KP_Enter>"])
def test_enter_checks_answer_even_when_next_has_focus(root, tab_class, key, monkeypatch):
    # Use each tab's shared keyboard behavior with real Tk event dispatch.
    tab = tab_class.__new__(tab_class)
    KeyboardNavigableTab.__init__(tab, root)
    tab.pack()
    invoked = []
    entry = ttk.Entry(tab)
    entry.pack()
    tab.check_button = ttk.Button(tab, text="Check", command=lambda: invoked.append("check"))
    tab.check_button.pack()
    next_button = ttk.Button(tab, text="Next", command=lambda: invoked.append("next"))
    next_button.pack()
    tab.register_action_buttons([tab.check_button, next_button])
    tab.set_default_button(next_button)
    root._active_tab = lambda: tab
    callbacks = {}
    bind_all = root.bind_all

    def capture_binding(sequence, callback, **kwargs):
        callbacks[sequence] = callback
        return bind_all(sequence, callback, **kwargs)

    monkeypatch.setattr(root, "bind_all", capture_binding)
    LangPracticeApp._install_keyboard_shortcuts(root)
    root.update()

    for widget in (entry, next_button):
        widget.focus_force()
        root.update()
        if key == "<Return>":
            widget.event_generate(key)
        else:
            # Windows normalizes synthetic keypad Enter differently. Exercise
            # the registered keypad handler directly with the same real focus.
            callbacks[key](None)
        root.update()
    assert invoked == ["check", "check"]

    tab.check_button.state(["disabled"])
    callbacks[key](None)
    root.update()
    assert invoked == ["check", "check"]


def test_production_hint_hides_answer_until_explicit_reveal(root):
    from lang_practice.models import VocabularyItem

    panel = PronunciationHelpPanel(root)
    tab = FlashcardTab(root, FlashcardExercise(), lambda resolution: None, panel)
    item = VocabularyItem("gatto", "cat", gender="masculine", language="italian", id="gatto")
    tab.exercise.current_item = item
    tab.direction_var.set("English → target")
    tab._display_item(item)
    assert tab.ipa_var.get() == tab.phonetic_var.get() == ""
    assert "gatto" not in panel.text.get("1.0", "end")

    tab._show_hint()
    help_text = panel.text.get("1.0", "end")
    assert "gatto" not in help_text
    assert "gatto" not in tab.feedback_var.get()
    assert "word length: 5" in help_text
    assert "masculine" in help_text
    assert tab._attempt_state.support_used == {"hint"}

    tab._reveal_answer()
    assert "gatto" in tab.feedback_var.get()
    assert "gatto" in panel.text.get("1.0", "end")
    assert tab.ipa_var.get()
