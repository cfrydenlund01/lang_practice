"""Tkinter based GUI for modular language practice activities."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox, ttk
from dataclasses import dataclass, field
from random import sample
from typing import Callable
from uuid import uuid4

from .audio import play_audio
from .doctor import database_recovery_message, diagnose
from .data import (
    accented_characters,
    categories,
    guided_sentences,
    present_tense_patterns,
    sentences,
    vocabulary_items,
)
from .exercises import (
    ConjugationExercise,
    ExerciseRegistry,
    FlashcardExercise,
    FlipCardExercise,
    SentencePracticeExercise,
    PromptAttemptState,
    answer_matches,
    build_exercise_registry,
)
from . import language_registry
from .language_registry import active_language_key, available_modules, get_active_module, set_active_module
from .lessons import card_lesson, conjugation_lesson, review_lesson, sentence_lesson, vocabulary_hint, vocabulary_lesson
from .models import AttemptEvent, AttemptResolution, ConjugationComplement, ConjugationPattern, ReadinessSnapshot, Sentence, VocabularyItem
from .planner import (
    PlannerRecommendation,
    SessionState,
    load_planner_inputs,
    recommend_next,
)
from .progress import progress_summary
from .pronunciation import explain_pronunciation, to_ipa, to_phonetic
from .review_db import ReviewDB, ReviewItem
from .sentence_generator import ConjugationSentence, conjugation_complements, generate_conjugation_sentence
from .sentence_readiness import (
    SUPPORT_LEVELS,
    SessionTargetEvidence,
    TargetKey,
    recommend_sentence_support,
    sentence_target_keys,
    support_scaffold,
    targeted_sentence_feedback,
)
from .tts_client import available as tts_client_available, synthesize_to_file
from .answer_feedback import compare_answers, diagnose_answer
from .settings import AppSettings, load_settings, save_settings

_tts_flag = os.getenv("LANG_PRACTICE_TTS_ENABLED", os.getenv("FRENCH_TTS_ENABLED", "1"))
ENABLE_TTS = (_tts_flag or "1").lower() not in {"0", "false", "off"}


def category_values() -> list[str]:
    return ["all", *categories(vocabulary_items())]


def language_label() -> str:
    return get_active_module().label


def tts_available() -> bool:
    return ENABLE_TTS and load_settings().audio_enabled and tts_client_available()


def play_tts_async(
    text: str,
    *,
    lang: str | None = None,
    on_start: Callable[[], None] | None = None,
    on_complete: Callable[[bool], None] | None = None,
) -> None:
    if not text or not tts_available():
        if on_complete:
            on_complete(False)
        return

    def _worker() -> None:
        success = False
        if on_start:
            on_start()
        try:
            language_code = lang or get_active_module().tts_lang
            path = synthesize_to_file(text, lang=language_code)
            if path:
                success = play_audio(path)
        finally:
            if on_complete:
                on_complete(success)

    threading.Thread(target=_worker, daemon=True).start()


@dataclass
class SessionMetrics:
    started_monotonic: float = field(default_factory=time.monotonic)
    total_attempts: int = 0
    correct_attempts: int = 0

    def register_attempt(self, correct: bool) -> None:
        self.total_attempts += 1
        if correct:
            self.correct_attempts += 1

    @property
    def duration_seconds(self) -> int:
        return max(0, int(time.monotonic() - self.started_monotonic))

    def format_duration(self) -> str:
        seconds = self.duration_seconds
        minutes, sec = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours:d}:{minutes:02d}:{sec:02d}"
        return f"{minutes:d}:{sec:02d}"

    def format_accuracy(self) -> str:
        if self.total_attempts == 0:
            return "0/0 (0%)"
        pct = int(round((self.correct_attempts / self.total_attempts) * 100))
        return f"{self.correct_attempts}/{self.total_attempts} ({pct}%)"


class SessionFooter(ttk.Frame):
    def __init__(self, master: tk.Misc, metrics: SessionMetrics) -> None:
        super().__init__(master, padding=(10, 6))
        self.metrics = metrics
        self.time_var = tk.StringVar(value="0:00")
        self.accuracy_var = tk.StringVar(value="0%")

        base_font = tkfont.nametofont("TkDefaultFont")
        display_font = base_font.copy()
        display_font.configure(size=14)

        ttk.Separator(self, orient="horizontal").pack(fill=tk.X, pady=(0, 6))
        content = ttk.Frame(self)
        content.pack(fill=tk.X)
        ttk.Label(content, textvariable=self.time_var, font=display_font).grid(row=0, column=0, sticky="w")
        ttk.Label(content, textvariable=self.accuracy_var, font=display_font).grid(row=0, column=1, sticky="e")
        content.columnconfigure(0, weight=1)
        content.columnconfigure(1, weight=1)

    def refresh(self) -> None:
        self.time_var.set(self.metrics.format_duration())
        total = self.metrics.total_attempts
        if total == 0:
            pct = 0
        else:
            pct = int(round((self.metrics.correct_attempts / total) * 100))
        self.accuracy_var.set(f"{pct}%")


class AccentToolbar(ttk.Frame):
    """Toolbar that inserts accented characters into a linked entry widget."""

    def __init__(self, master: tk.Misc, target: tk.Entry, *, characters: tuple[str, ...] | None = None) -> None:
        super().__init__(master, padding=(4, 2))
        self.target = target
        self.characters = characters or tuple(accented_characters())
        self._build_buttons()

    def _build_buttons(self) -> None:
        for char in self.characters:
            button = ttk.Button(self, text=char, width=3)
            button.configure(command=lambda value=char: self._insert(value))
            button.pack(side=tk.LEFT, padx=1)

    def _insert(self, value: str) -> None:
        self.target.insert(tk.INSERT, value)
        self.target.focus_set()


class StatsBar(ttk.Frame):
    """Simple bar displaying exercise statistics."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, padding=(4, 2))
        self.accuracy_var = tk.StringVar(value="Accuracy: 0%")
        self.streak_var = tk.StringVar(value="Streak: 0")
        ttk.Label(self, textvariable=self.accuracy_var).pack(side=tk.LEFT, padx=4)
        ttk.Label(self, textvariable=self.streak_var).pack(side=tk.LEFT, padx=4)

    def update_state(self, accuracy: float, streak: int) -> None:
        self.accuracy_var.set(f"Accuracy: {accuracy:.0%}")
        self.streak_var.set(f"Streak: {streak}")


class TTSStatusIndicator(ttk.Frame):
    """Compact status indicator that shows TTS download progress."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, padding=(0, 0))
        self.message_var = tk.StringVar(value="")
        self._hide_job: str | None = None
        self._running = False

        ttk.Label(self, textvariable=self.message_var, font=("Helvetica", 9), foreground="gray40").grid(
            row=0, column=0, sticky="w"
        )
        self.progress = ttk.Progressbar(self, mode="indeterminate", length=110)
        self.progress.grid(row=1, column=0, sticky="ew")
        self.columnconfigure(0, weight=1)

    def start(self) -> None:
        self._set_message("Requesting audio…")
        if not self._running:
            self.progress.start(12)
            self._running = True

    def finish(self, success: bool) -> None:
        if self._running:
            self.progress.stop()
            self._running = False
        self._set_message("Audio ready" if success else "Audio unavailable")
        self._hide_job = self.after(1500, self._clear_message)

    def _clear_message(self) -> None:
        self._hide_job = None
        self.message_var.set("")

    def _set_message(self, message: str) -> None:
        if self._hide_job:
            self.after_cancel(self._hide_job)
            self._hide_job = None
        self.message_var.set(message)


class PronunciationHelpPanel(ttk.Frame):
    """Side panel showing the lesson or guide for the active exercise."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, padding=(8, 8))
        self.title_var = tk.StringVar(value="Pronunciation guide")
        ttk.Label(self, textvariable=self.title_var, font=("Helvetica", 11, "bold")).grid(
            row=0, column=0, sticky="w"
        )

        self.text = tk.Text(
            self,
            width=40,
            wrap=tk.WORD,
            font=("Helvetica", 10),
        )
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set, state="disabled")
        self.text.grid(row=1, column=0, sticky="nsew")
        scrollbar.grid(row=1, column=1, sticky="ns")

        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        self.set_text("Select a word or sentence to see pronunciation tips based on the guide.")

    def set_text(self, content: str) -> None:
        self.title_var.set("Pronunciation guide")
        self.text.configure(state="normal")
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", content)
        self.text.configure(state="disabled")

    def set_content(self, title: str, content: str) -> None:
        self.set_text(content)
        self.title_var.set(title)


def _queue_tts_request(widget: tk.Misc, indicator: TTSStatusIndicator, text: str, *, lang: str | None = None) -> None:
    """Trigger a TTS request while updating an indicator from the Tk thread."""

    if not text:
        return

    def _start() -> None:
        widget.after(0, indicator.start)

    def _finish(success: bool) -> None:
        widget.after(0, indicator.finish, success)

    play_tts_async(text, lang=lang, on_start=_start, on_complete=_finish)


def auto_play_enabled() -> bool:
    return tts_available() and load_settings().auto_play_answers


def _speak_answer(widget: tk.Misc, indicator: TTSStatusIndicator, text: str) -> None:
    """Speak a finished item's target-language answer, if the learner wants it.

    This runs only after the attempt is resolved, so it never counts as help.
    """

    if text and auto_play_enabled():
        _queue_tts_request(widget, indicator, text)


class AnswerComparison(tk.Text):
    """Two read-only lines: the learner's attempt over the answer, differences marked.

    Wrong characters in the attempt are struck through; characters the answer
    has that the attempt lacked are underlined. Color reinforces but never
    carries the meaning alone.
    """

    def __init__(self, master: tk.Misc) -> None:
        background = ttk.Style(master).lookup("TFrame", "background") or "SystemButtonFace"
        super().__init__(
            # width=1: request no width of its own; the grid cell sets it, so a
            # long answer can never widen the practice layout.
            master, height=2, width=1, wrap="word", borderwidth=0, highlightthickness=0,
            background=background, font=("Helvetica", 12), takefocus=False,
        )
        # A tab stop past the longer label keeps both answers aligned in a
        # proportional font; wrapped lines indent to the same stop.
        indent = tkfont.Font(master, font=("Helvetica", 12)).measure("You wrote:") + 12
        self.configure(tabs=(indent,))
        self.tag_configure("line", lmargin2=indent)
        self.tag_configure("label", foreground="gray35")
        self.tag_configure("wrong", foreground="firebrick", overstrike=True)
        self.tag_configure("missing", foreground="darkgreen", underline=True,
                           font=("Helvetica", 12, "bold"))
        self.configure(state="disabled")

    def show(self, yours: str, correct: str) -> None:
        mine, theirs = compare_answers(yours, correct)
        self.configure(state="normal")
        self.delete("1.0", tk.END)
        self.insert(tk.END, "You wrote:\t", ("line", "label"))
        for segment in mine:
            self.insert(tk.END, segment.text, ("line", "wrong") if segment.kind == "wrong" else "line")
        self.insert(tk.END, "\nAnswer:\t", ("line", "label"))
        for segment in theirs:
            self.insert(tk.END, segment.text, ("line", "missing") if segment.kind == "missing" else "line")
        self.configure(state="disabled")
        self.grid()
        # Grow to fit a long sentence that wraps rather than cutting it off.
        self.update_idletasks()
        lines = self.count("1.0", "end", "displaylines")
        lines = lines[0] if isinstance(lines, tuple) else lines
        self.configure(height=max(2, int(lines or 2)))

    def clear(self) -> None:
        self.configure(state="normal")
        self.delete("1.0", tk.END)
        self.configure(state="disabled")
        self.grid_remove()

    @property
    def plain_text(self) -> str:
        return self.get("1.0", "end-1c")


def _install_arrow_key_focus_traversal(widgets: list[tk.Widget]) -> None:
    if not widgets:
        return

    def _is_focusable(widget: tk.Widget) -> bool:
        if not widget.winfo_viewable():
            return False
        if hasattr(widget, "instate"):
            try:
                return not widget.instate(["disabled"])
            except tk.TclError:
                return True
        try:
            return str(widget.cget("state")) not in {"disabled", "0"}
        except tk.TclError:
            return True

    def _next(current: tk.Widget, delta: int) -> None:
        if not widgets:
            return
        try:
            index = widgets.index(current)
        except ValueError:
            index = 0
        size = len(widgets)
        for offset in range(1, size + 1):
            candidate = widgets[(index + delta * offset) % size]
            if _is_focusable(candidate):
                candidate.focus_set()
                break

    for widget in widgets:
        widget.bind("<Left>", lambda event, w=widget: (_next(w, -1), "break")[1])
        widget.bind("<Up>", lambda event, w=widget: (_next(w, -1), "break")[1])
        widget.bind("<Right>", lambda event, w=widget: (_next(w, 1), "break")[1])
        widget.bind("<Down>", lambda event, w=widget: (_next(w, 1), "break")[1])


class KeyboardNavigableTab(ttk.Frame):
    def __init__(self, master: tk.Misc, *args, **kwargs) -> None:
        super().__init__(master, *args, **kwargs)
        self._default_button: ttk.Button | None = None
        self._action_buttons: list[ttk.Button] = []
        self._enter_target_button: ttk.Button | None = None
        self._base_styles: dict[str, str] = {}
        self._guide_content = ("Pronunciation guide", "Select a word or sentence to see pronunciation tips based on the guide.")

    def _set_guide(self, title: str, content: str, *, show: bool = False) -> None:
        self._guide_content = (title, content)
        self.show_help()
        panel = getattr(self, "_help_panel", None)
        if show and panel:
            panel.grid()
            toggle = getattr(self.winfo_toplevel(), "guide_toggle_button", None)
            if toggle and toggle.winfo_exists():
                toggle.configure(text="Hide guide")

    def _open_guide(self, title: str, content: str) -> None:
        self._set_guide(title, content, show=True)

    def show_help(self) -> None:
        panel = getattr(self, "_help_panel", None)
        if panel:
            panel.set_content(*self._guide_content)

    def set_default_button(self, button: ttk.Button) -> None:
        self._default_button = button
        button.configure(takefocus=True)

    def register_action_buttons(self, buttons: list[ttk.Button]) -> None:
        self._action_buttons = [*buttons]
        for button in self._action_buttons:
            self._base_styles.setdefault(str(button), str(button.cget("style") or ""))
            button.configure(takefocus=True)
        _install_arrow_key_focus_traversal([*buttons])

    def focus_default_button(self) -> None:
        if self._default_button and not self._default_button.instate(["disabled"]):
            self._default_button.focus_set()

    def invoke_default_button(self) -> bool:
        if not self._default_button or self._default_button.instate(["disabled"]):
            return False
        self._default_button.invoke()
        return True

    def _enter_button(self) -> ttk.Button | None:
        """Check while an answer is open; Next once the item is finished.

        Tabs opt in to advancing with ``_enter_advances`` so Enter-Enter
        moves through items without reaching for the mouse.
        """

        target = getattr(self, "check_button", None)
        if target is not None and not target.instate(["disabled"]):
            return target
        next_button = getattr(self, "next_button", None)
        if (getattr(self, "_enter_advances", False) and next_button is not None
                and not next_button.instate(["disabled"])):
            return next_button
        return None

    def update_enter_target(self, focus_widget: tk.Misc | None) -> None:
        self._set_enter_target_button(self._enter_button())

    def _set_enter_target_button(self, button: ttk.Button | None) -> None:
        if button is self._enter_target_button:
            return
        if self._enter_target_button and self._enter_target_button.winfo_exists():
            base_style = self._base_styles.get(str(self._enter_target_button), "")
            self._enter_target_button.configure(style=base_style)
        self._enter_target_button = button
        if self._enter_target_button and self._enter_target_button.winfo_exists():
            self._enter_target_button.configure(style="EnterTarget.TButton")

    def invoke_check_button(self) -> bool:
        button = self._enter_button()
        if button is None:
            return False
        button.invoke()
        return True

    def resolve_unfinished_attempt(self) -> None:
        """Persist an answered prompt before its language/session disappears."""


class ScrollableTabHost(ttk.Frame):
    """Give each exercise a vertical scrollbar when its controls exceed the window."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.content: KeyboardNavigableTab | None = None
        self._window_id: int | None = None
        self.canvas.bind("<Configure>", self._fit_content_width)

    def set_content(self, content: KeyboardNavigableTab) -> None:
        self.content = content
        self._window_id = self.canvas.create_window((0, 0), anchor="nw", window=content)
        content.bind("<Configure>", self._refresh_scroll_region, add="+")
        self._refresh_scroll_region()

    def _refresh_scroll_region(self, event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _fit_content_width(self, event) -> None:
        if self._window_id is not None:
            self.canvas.itemconfigure(self._window_id, width=event.width)
        self._refresh_scroll_region()


class FlashcardTab(KeyboardNavigableTab):
    """Tab widget that wires the flashcard exercise into the UI."""

    def __init__(
        self,
        master: tk.Misc,
        exercise: FlashcardExercise,
        on_resolution: Callable[[AttemptResolution], None],
        help_panel: PronunciationHelpPanel | None = None,
    ) -> None:
        super().__init__(master, padding=12)
        self.exercise = exercise
        self._on_resolution = on_resolution
        self._help_panel = help_panel
        self.prompt_var = tk.StringVar(value="Press Next to start")
        self.ipa_var = tk.StringVar()
        self.phonetic_var = tk.StringVar()
        self.feedback_var = tk.StringVar()
        self.answer_var = tk.StringVar()
        self.category_var = tk.StringVar(value="all")
        self.direction_var = tk.StringVar(value="Target → English")

        # Pause on each finished card so its answer can be seen and heard;
        # Enter then moves on.
        self._enter_advances = True
        self._last_wrong: str | None = None
        self._build()
        self._attempt_state = PromptAttemptState()
        self._prompt_direction = self._direction()

    def _build(self) -> None:
        ttk.Label(self, text="Category:").grid(row=0, column=0, sticky="w")
        cat_values = category_values()
        ttk.OptionMenu(self, self.category_var, self.category_var.get(), *cat_values, command=self._change_category).grid(
            row=0, column=1, sticky="w"
        )
        ttk.Label(self, text="Practice:").grid(row=0, column=2, sticky="e")
        ttk.OptionMenu(
            self,
            self.direction_var,
            self.direction_var.get(),
            "Target → English",
            "English → target",
            command=lambda _value: self._refresh_direction(),
        ).grid(row=0, column=3, sticky="w")

        ttk.Label(self, textvariable=self.prompt_var, font=("Helvetica", 16, "bold")).grid(
            row=1, column=0, columnspan=3, pady=(12, 4), sticky="w"
        )
        listen_state = tk.NORMAL if tts_available() else tk.DISABLED
        listen_frame = ttk.Frame(self)
        listen_frame.grid(row=1, column=3, sticky="ne")
        self.listen_button = ttk.Button(listen_frame, text="Listen", command=self._play_audio, state=listen_state)
        self.listen_button.grid(
            row=0, column=0, sticky="ew"
        )
        listen_frame.columnconfigure(0, weight=1)
        self.listen_indicator = TTSStatusIndicator(listen_frame)
        self.listen_indicator.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        ttk.Label(self, textvariable=self.ipa_var, font=("Helvetica", 12, "italic"), foreground="gray25").grid(
            row=2, column=0, columnspan=4, sticky="w"
        )
        ttk.Label(self, textvariable=self.phonetic_var, font=("Helvetica", 12), foreground="gray35").grid(
            row=3, column=0, columnspan=4, sticky="w"
        )

        answer_entry = ttk.Entry(self, textvariable=self.answer_var, width=30)
        answer_entry.grid(row=4, column=0, columnspan=3, pady=4, sticky="we")
        AccentToolbar(self, answer_entry).grid(row=5, column=0, columnspan=3, sticky="w")

        button_frame = ttk.Frame(self)
        button_frame.grid(row=4, column=3, rowspan=2, padx=(8, 0), sticky="ns")
        self.check_button = ttk.Button(button_frame, text="Check", command=self._check_answer)
        self.check_button.pack(fill=tk.X, pady=2)
        self.reveal_button = ttk.Button(button_frame, text="Reveal", command=self._reveal_answer)
        self.reveal_button.pack(fill=tk.X, pady=2)
        self.hint_button = ttk.Button(button_frame, text="Hint", command=self._show_hint)
        self.hint_button.pack(fill=tk.X, pady=2)
        self.lesson_button = ttk.Button(button_frame, text="Open lesson", command=self._open_lesson)
        self.lesson_button.pack(fill=tk.X, pady=2)
        self.skip_button = ttk.Button(button_frame, text="Skip", command=self._skip)
        self.skip_button.pack(fill=tk.X, pady=2)
        self.prev_button = ttk.Button(button_frame, text="Previous", command=self._previous, state=tk.DISABLED)
        self.prev_button.pack(fill=tk.X, pady=2)
        self.next_button = ttk.Button(button_frame, text="Next", command=self._next)
        self.next_button.pack(fill=tk.X, pady=2)

        self.set_default_button(self.check_button)
        self.register_action_buttons(
            [self.listen_button, self.check_button, self.reveal_button, self.hint_button, self.lesson_button, self.skip_button, self.prev_button, self.next_button]
        )
        self.update_enter_target(None)

        ttk.Label(self, textvariable=self.feedback_var, foreground="steelblue", justify=tk.LEFT).grid(
            row=6, column=0, columnspan=4, pady=(8, 0), sticky="w"
        )
        self.comparison = AnswerComparison(self)
        self.comparison.grid(row=7, column=0, columnspan=4, sticky="we", pady=(6, 0))
        self.comparison.clear()

        self.stats = StatsBar(self)
        self.stats.grid(row=8, column=0, columnspan=4, sticky="we", pady=(12, 0))

        for i in range(4):
            self.columnconfigure(i, weight=1)

    def _change_category(self, category: str) -> None:
        self._resolve_unfinished_miss()
        self.exercise.set_category(category)
        self._next()

    def _refresh_direction(self) -> None:
        self._resolve_unfinished_miss()
        if self.exercise.current_item:
            self._display_item(self.exercise.current_item)

    def _direction(self) -> str:
        return "english_to_target" if self.direction_var.get() == "English → target" else "target_to_english"

    def _next(self) -> None:
        self._resolve_unfinished_miss()
        item = self.exercise.next_prompt()
        self._display_item(item)

    def _previous(self) -> None:
        self._resolve_unfinished_miss()
        item = self.exercise.previous_prompt()
        if item is None:
            self.feedback_var.set("No previous card available.")
            self._update_previous_state()
            return
        self._display_item(item)

    def _display_item(self, item: VocabularyItem) -> None:
        self._prompt_direction = self._direction()
        if self._prompt_direction == "english_to_target":
            self.prompt_var.set(f"Translate to {language_label()}: {item.english}")
        else:
            self.prompt_var.set(f"Translate: {item.french}")
        self._update_pronunciation(None if self._prompt_direction == "english_to_target" else item)
        self.answer_var.set("")
        self.feedback_var.set("")
        self.comparison.clear()
        self._last_wrong = None
        self.check_button.configure(state=tk.NORMAL)
        self._attempt_state = PromptAttemptState()
        self._update_previous_state()
        if self._prompt_direction == "english_to_target":
            self._set_guide("Vocabulary help", "Recall the translation, or use Hint for a clue.")
        else:
            self._update_help(item.french)

    def _update_previous_state(self) -> None:
        state = tk.NORMAL if self.exercise.has_previous() else tk.DISABLED
        self.prev_button.configure(state=state)

    def _check_answer(self) -> None:
        if not self.answer_var.get():
            self.feedback_var.set("Type your answer first.")
            return
        answer = self.answer_var.get()
        if self._direction() == "english_to_target":
            current = self.exercise.current_item
            correct = bool(current and answer_matches(answer, current.french, english=False))
            self.exercise.state.register_attempt(correct)
        else:
            correct = self.exercise.check_answer(answer)
        current = self.exercise.current_item
        if current:
            self._attempt_state.note_answer(answer, correct)
            if correct:
                self._emit_resolution(current, "correct", answer)
        if correct:
            self._show_result("Correct:")
        else:
            assert self.exercise.current_item is not None
            self._last_wrong = answer
            diagnosis = self._diagnose(answer)
            self.feedback_var.set(f"{diagnosis.message} Try again, reveal the answer, or use Hint for a clue.")
        self._refresh_stats()

    def _expected(self, item: VocabularyItem) -> tuple[str, tuple[str, ...], bool]:
        if self._prompt_direction == "english_to_target":
            return item.french, (), False
        return item.english, tuple(item.accepted_answers), True

    def _diagnose(self, answer: str):
        item = self.exercise.current_item
        assert item is not None
        expected, accepted, english = self._expected(item)
        return diagnose_answer(answer, expected, accepted, english=english)

    def _show_result(self, heading: str) -> None:
        """Hold the finished card: answer, what differed, pronunciation, audio."""

        item = self.exercise.current_item
        if item is None:
            return
        self.feedback_var.set(f"{heading} {item.french} — {item.english}\nPress Enter or choose Next to continue.")
        attempt = self._last_wrong
        typed = self.answer_var.get().strip()
        if typed and self._diagnose(typed).kind != "correct":
            attempt = typed
        if attempt:
            self.comparison.show(attempt, self._diagnose(attempt).closest)
        else:
            self.comparison.clear()
        self._update_pronunciation(item)
        self._update_help(item.french)
        self.check_button.configure(state=tk.DISABLED)
        self.update_enter_target(self.focus_get())
        _speak_answer(self, self.listen_indicator, item.french)

    def _reveal_answer(self) -> None:
        if self.exercise.current_item:
            item = self.exercise.current_item
            self._attempt_state.mark_support("reveal")
            self._emit_resolution(item, "skipped", self.answer_var.get())
            self._show_result("Answer:")

    def _show_hint(self) -> None:
        item = self.exercise.current_item
        if not item:
            return
        self._attempt_state.mark_support("hint")
        if self._prompt_direction == "english_to_target":
            clue = vocabulary_hint(item)
            self._set_guide("Vocabulary hint", clue, show=True)
            self.feedback_var.set(f"{clue} Your next answer will be recorded as helped.")
            return
        self._update_help(item.french)
        self.feedback_var.set("Hint shown in the pronunciation guide. Your next answer will be recorded as helped.")

    def _open_lesson(self) -> None:
        item = self.exercise.current_item
        if item:
            self._attempt_state.mark_support("hint")
            lesson = vocabulary_lesson(item)
            self._open_guide(lesson.title, lesson.content)
            self.feedback_var.set("Lesson opened. Your answer will be recorded as helped.")

    def _skip(self) -> None:
        item = self.exercise.current_item
        if item:
            self._emit_resolution(item, "skipped", self.answer_var.get())
            self.feedback_var.set("Skipped. The target remains available for review.")
            self._next()

    def _resolve_unfinished_miss(self) -> None:
        item = self.exercise.current_item
        if item and self._attempt_state.answer_count:
            self._emit_resolution(item, "incorrect", self._attempt_state.last_answer)

    def resolve_unfinished_attempt(self) -> None:
        self._resolve_unfinished_miss()

    def _emit_resolution(self, item: VocabularyItem, outcome: str, answer: str | None) -> None:
        evidence = self._attempt_state.resolve(outcome, answer)
        if evidence is None:
            return
        first_try, support_used, first_try_correct, final_answer = evidence
        direction = self._prompt_direction
        prompt = item.english if direction == "english_to_target" else item.french
        correct_answer = item.french if direction == "english_to_target" else item.english
        self._on_resolution(AttemptResolution(
            language=item.language or active_language_key(), exercise_id="flashcard",
            skill="vocabulary", direction=direction, item_id=item.id, outcome=outcome,
            first_try=first_try, support_used=support_used, answer=final_answer,
            first_try_correct=first_try_correct, prompt=prompt, correct_answer=correct_answer,
        ))

    def _refresh_stats(self) -> None:
        state = self.exercise.state
        self.stats.update_state(state.accuracy, state.current_streak)

    def _update_pronunciation(self, item: VocabularyItem | None) -> None:
        if item is None:
            self.ipa_var.set("")
            self.phonetic_var.set("")
            return
        self.ipa_var.set(item.ipa)
        self.phonetic_var.set(item.phonetic)

    def _play_audio(self) -> None:
        if self.exercise.current_item:
            # In English → target mode the audio is the answer itself.
            if self._prompt_direction == "english_to_target":
                self._attempt_state.mark_support("hint")
            _queue_tts_request(self, self.listen_indicator, self.exercise.current_item.french)

    def _update_help(self, text: str | None) -> None:
        if self._help_panel is None or not text:
            return
        explanation = explain_pronunciation(text)
        self._set_guide("Pronunciation guide", explanation)



class ConjugationTab(KeyboardNavigableTab):
    """Tab widget that provides verb conjugation practice."""

    def __init__(
        self,
        master: tk.Misc,
        exercise: ConjugationExercise,
        on_resolution: Callable[[AttemptResolution], None],
        help_panel: PronunciationHelpPanel | None = None,
        *,
        practiced_vocabulary: Callable[[str], set[str]] | None = None,
    ) -> None:
        super().__init__(master, padding=12)
        self.exercise = exercise
        self._on_resolution = on_resolution
        self._help_panel = help_panel
        self._tts_enabled = tts_available()
        self._answer_audio_ready = False
        self._started = False
        self._lesson_visible = False
        self._practiced_vocabulary = practiced_vocabulary
        self._sentence_complements: list[ConjugationComplement] = []
        self._sentence: ConjugationSentence | None = None
        self.title_var = tk.StringVar(value=f"{language_label()} present-tense conjugation")
        self.instructions_var = tk.StringVar(
            value="Start practice to choose a verb. You can open the lesson table at any time."
        )
        self.phrase_var = tk.StringVar(value="")
        self.verb_var = tk.StringVar(value="")
        self.verb_ipa_var = tk.StringVar(value="")
        self.verb_phonetic_var = tk.StringVar(value="")
        self.pronoun_var = tk.StringVar(value="")
        self.pronoun_ipa_var = tk.StringVar(value="")
        self.pronoun_phonetic_var = tk.StringVar(value="")
        self.feedback_var = tk.StringVar(value="")
        self.answer_var = tk.StringVar(value="")
        self._last_wrong: str | None = None
        self._build()
        self._attempt_state = PromptAttemptState()

    def _build(self) -> None:
        ttk.Label(self, textvariable=self.title_var, font=("Helvetica", 18, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w"
        )
        self.instructions_label = ttk.Label(
            self,
            textvariable=self.instructions_var,
            font=("Helvetica", 11),
            foreground="gray40",
            wraplength=480,
            justify=tk.LEFT,
        )
        self.instructions_label.grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 12))

        ttk.Label(self, text="Subject (pronoun):", font=("Helvetica", 12, "bold")).grid(
            row=2, column=0, sticky="w", pady=(0, 2)
        )
        pron_frame = ttk.Frame(self)
        pron_frame.grid(row=2, column=1, columnspan=2, sticky="we")
        ttk.Label(pron_frame, textvariable=self.pronoun_var, font=("Helvetica", 12)).grid(row=0, column=0, sticky="w")
        ttk.Label(
            pron_frame,
            textvariable=self.pronoun_ipa_var,
            font=("Helvetica", 11, "italic"),
            foreground="gray35",
        ).grid(row=0, column=1, sticky="w", padx=(12, 0))
        ttk.Label(
            pron_frame,
            textvariable=self.pronoun_phonetic_var,
            font=("Helvetica", 11),
            foreground="gray45",
        ).grid(row=0, column=2, sticky="w", padx=(12, 0))

        ttk.Label(self, text="Verb (infinitive):", font=("Helvetica", 12, "bold")).grid(row=3, column=0, sticky="w")
        verb_frame = ttk.Frame(self)
        verb_frame.grid(row=3, column=1, columnspan=2, sticky="we")
        ttk.Label(verb_frame, textvariable=self.verb_var, font=("Helvetica", 12)).grid(row=0, column=0, sticky="w")
        ttk.Label(
            verb_frame,
            textvariable=self.verb_ipa_var,
            font=("Helvetica", 11, "italic"),
            foreground="gray35",
        ).grid(row=0, column=1, sticky="w", padx=(12, 0))
        ttk.Label(
            verb_frame,
            textvariable=self.verb_phonetic_var,
            font=("Helvetica", 11),
            foreground="gray45",
        ).grid(row=0, column=2, sticky="w", padx=(12, 0))

        prompt_frame = ttk.Frame(self)
        prompt_frame.grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 6))
        self.phrase_label = ttk.Label(
            prompt_frame, textvariable=self.phrase_var, font=("Helvetica", 16, "bold"), justify=tk.LEFT,
        )
        self.phrase_label.grid(row=0, column=0, sticky="w")
        self.translation_label = ttk.Label(
            prompt_frame, font=("Helvetica", 12), foreground="gray35", justify=tk.LEFT,
        )
        self.translation_label.grid(row=1, column=0, sticky="w", pady=(3, 0))
        self.translation_label.grid_remove()

        audio_frame = ttk.Frame(self)
        audio_frame.grid(row=5, column=0, columnspan=3, sticky="w")
        self.listen_infinitive_button = ttk.Button(
            audio_frame, text="Listen infinitive", command=self._listen_infinitive, state=tk.DISABLED
        )
        self.listen_infinitive_button.grid(row=0, column=0, padx=(0, 8))
        self.listen_answer_button = ttk.Button(
            audio_frame, text="Listen answer", command=self._listen_answer, state=tk.DISABLED
        )
        self.listen_answer_button.grid(row=0, column=1)
        self.listen_indicator = TTSStatusIndicator(audio_frame)
        self.listen_indicator.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        format_frame = ttk.Frame(self)
        format_frame.grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.lesson_button = ttk.Button(format_frame, text="Show lesson", command=self._toggle_lesson, state=tk.DISABLED)
        self.lesson_button.grid(row=0, column=0)
        self.sentence_button = ttk.Button(
            format_frame, text="Practice in sentences", command=self._toggle_sentence_mode, state=tk.DISABLED,
        )
        self.sentence_button.grid(row=0, column=1, padx=(8, 0))
        self.lesson_frame = ttk.LabelFrame(self, text="Learn this verb", padding=(8, 6))
        self.lesson_frame.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self.lesson_table = ttk.Treeview(self.lesson_frame, columns=("pronoun", "form"), show="headings", height=6)
        self.lesson_table.heading("pronoun", text="Subject")
        self.lesson_table.heading("form", text="Present form")
        self.lesson_table.column("pronoun", width=150, stretch=True)
        self.lesson_table.column("form", width=180, stretch=True)
        self.lesson_table.grid(row=0, column=0, sticky="ew")
        self.lesson_frame.columnconfigure(0, weight=1)
        self.lesson_frame.grid_remove()

        ttk.Label(self, text="Your answer (verb only):", font=("Helvetica", 12, "bold")).grid(
            row=8, column=0, sticky="w", pady=(10, 0)
        )
        answer_entry = ttk.Entry(self, textvariable=self.answer_var, width=24)
        answer_entry.grid(row=8, column=1, columnspan=2, sticky="we", pady=(10, 0))
        AccentToolbar(self, answer_entry).grid(row=9, column=0, columnspan=3, sticky="w")

        button_frame = ttk.Frame(self)
        button_frame.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(12, 0))
        self.check_button = ttk.Button(button_frame, text="Check", command=self._check, state=tk.DISABLED)
        self.check_button.pack(side=tk.LEFT, padx=(0, 6))
        self.show_answer_button = ttk.Button(button_frame, text="Reveal", command=self._show_answer, state=tk.DISABLED)
        self.show_answer_button.pack(side=tk.LEFT, padx=(0, 6))
        self.skip_button = ttk.Button(button_frame, text="Skip", command=self._skip, state=tk.DISABLED)
        self.skip_button.pack(side=tk.LEFT, padx=(0, 6))
        self.previous_pronoun_button = ttk.Button(button_frame, text="Previous pronoun", command=self._previous_pronoun, state=tk.DISABLED)
        self.previous_pronoun_button.pack(side=tk.LEFT, padx=(0, 6))
        self.next_pronoun_button = ttk.Button(button_frame, text="Next pronoun", command=self._cycle_pronoun, state=tk.DISABLED)
        self.next_pronoun_button.pack(side=tk.LEFT, padx=(0, 6))
        self.next_button = ttk.Button(button_frame, text="Start practice", command=self._start_practice)
        self.next_button.pack(side=tk.LEFT)

        self.set_default_button(self.check_button)
        self.register_action_buttons(
            [
                self.listen_infinitive_button,
                self.listen_answer_button,
                self.lesson_button,
                self.sentence_button,
                self.check_button,
                self.show_answer_button,
                self.skip_button,
                self.previous_pronoun_button,
                self.next_pronoun_button,
                self.next_button,
            ]
        )
        self.update_enter_target(None)

        self.feedback_label = ttk.Label(self, textvariable=self.feedback_var, foreground="seagreen", justify=tk.LEFT)
        self.feedback_label.grid(row=11, column=0, columnspan=3, sticky="w", pady=(12, 0))
        self.comparison = AnswerComparison(self)
        self.comparison.grid(row=12, column=0, columnspan=3, sticky="we", pady=(6, 0))
        self.comparison.clear()

        self.stats = StatsBar(self)
        self.stats.grid(row=13, column=0, columnspan=3, sticky="we", pady=(12, 0))

        self.columnconfigure(1, weight=1)
        self.columnconfigure(2, weight=1)
        self.bind("<Configure>", self._resize_wrapped_content, add="+")
        self._refresh_audio_states()

    def _start_practice(self) -> None:
        self._started = True
        self.next_button.configure(text="New verb")
        for button in (
            self.check_button,
            self.show_answer_button,
            self.skip_button,
            self.previous_pronoun_button,
            self.next_pronoun_button,
            self.lesson_button,
            self.sentence_button,
        ):
            button.state(["!disabled"])
        self._next()

    def _toggle_sentence_mode(self) -> None:
        pattern = self.exercise.current_pattern
        if pattern is None:
            return
        entering = not self._sentence_complements
        complements = []
        if entering:
            language = pattern.language or active_language_key()
            practiced_ids = self._practiced_vocabulary(language) if self._practiced_vocabulary else set()
            complements = conjugation_complements(pattern, practiced_ids)
            if not complements:
                self.feedback_var.set(
                    f"No sentences for {pattern.infinitive} match your flashcard history yet. "
                    "Try more words in Flashcards, then return here."
                )
                return

        self._resolve_unfinished_miss()
        self._sentence_complements = complements
        self.sentence_button.configure(text="Return to verb practice" if entering else "Practice in sentences")
        self.next_button.configure(
            text="Next sentence" if entering else "New verb",
            command=self._next_sentence if entering else self._start_practice,
            state=tk.DISABLED if entering and len(complements) == 1 else tk.NORMAL,
        )
        self._update_prompt(pattern.infinitive, self.exercise.current_pronoun)

    def _next_sentence(self) -> None:
        self._resolve_unfinished_miss()
        pattern = self.exercise.current_pattern
        if pattern:
            self._update_prompt(pattern.infinitive, self.exercise.current_pronoun)

    def _next(self) -> None:
        self._resolve_unfinished_miss()
        verb, pronoun = self.exercise.next_prompt()
        self._update_prompt(verb, pronoun)

    def _cycle_pronoun(self) -> None:
        self._resolve_unfinished_miss()
        verb, pronoun = self.exercise.cycle_prompt()
        self._update_prompt(verb, pronoun)

    def _update_prompt(self, verb: str, pronoun: str) -> None:
        pattern = self.exercise.current_pattern
        english_hint = ""
        if verb:
            if pattern and getattr(pattern, "english", ""):
                english_hint = f"{verb} - {pattern.english}"
            else:
                english_hint = verb
        self.verb_var.set(english_hint)

        pronoun_hints = self._pronoun_hints()
        key = pronoun.lower() if pronoun else ""
        meaning = pronoun_hints.get(key, pronoun_hints.get(pronoun, ""))
        if pronoun and meaning:
            self.pronoun_var.set(f"{pronoun} ({meaning})")
        else:
            self.pronoun_var.set(pronoun)

        if pattern and self._sentence_complements:
            self._sentence = generate_conjugation_sentence(
                pattern, self.exercise.current_index, pronoun, self._sentence_complements, previous=self._sentence,
            )
        else:
            self._sentence = None

        if self._sentence:
            phrase = self._sentence.prompt
        elif pronoun and verb:
            phrase = f"{pronoun.capitalize()} ______ ({verb})"
        elif pronoun:
            phrase = f"{pronoun.capitalize()} ______"
        else:
            phrase = ""
        self.phrase_var.set(phrase)
        if self._sentence:
            self.translation_label.configure(text=self._sentence.english)
            self.translation_label.grid()
        else:
            self.translation_label.grid_remove()

        self._update_pronunciations(verb, pronoun)
        self._populate_lesson()
        self.answer_var.set("")
        self.feedback_var.set("")
        self.comparison.clear()
        self._last_wrong = None
        self._answer_audio_ready = False
        self._attempt_state = PromptAttemptState()
        self._refresh_audio_states()

    def _pronoun_hints(self) -> dict[str, str]:
        by_language = {
            "french": {
                "je": "I",
                "tu": "you (singular)",
                "il/elle": "he/she",
                "il": "he",
                "elle": "she",
                "nous": "we",
                "vous": "you (plural/formal)",
                "ils/elles": "they",
                "ils": "they (masculine/mixed)",
                "elles": "they (feminine)",
            },
            "italian": {
                "io": "I",
                "tu": "you (singular)",
                "lui/lei": "he/she",
                "lui": "he",
                "lei": "she",
                "noi": "we",
                "voi": "you (plural/formal)",
                "loro": "they",
            },
        }
        return by_language.get(active_language_key(), {})

    def _populate_lesson(self) -> None:
        for item in self.lesson_table.get_children():
            self.lesson_table.delete(item)
        pattern = self.exercise.current_pattern
        if not pattern:
            return
        for pronoun, form in zip(pattern.pronouns, pattern.answers):
            self.lesson_table.insert("", tk.END, values=(pronoun, form))
        if self._help_panel and self._lesson_visible:
            lesson = conjugation_lesson(pattern, self._current_full_answer())
            self._help_panel.set_content(lesson.title, lesson.content)

    def show_help(self) -> None:
        """Show this tab's lesson in the shared right-hand panel."""

        if not self._help_panel:
            return
        pattern = self.exercise.current_pattern
        if self._lesson_visible and pattern:
            lesson = conjugation_lesson(pattern, self._current_full_answer())
            self._help_panel.set_content(lesson.title, lesson.content)
            return
        self._show_hidden_lesson_state()

    def _toggle_lesson(self) -> None:
        if self.exercise.current_pattern:
            self._attempt_state.mark_support("hint")
        self._show_lesson(not self._lesson_visible)

    def _show_lesson(self, visible: bool) -> None:
        self._lesson_visible = visible
        if visible:
            self.lesson_frame.grid()
            self.lesson_button.configure(text="Hide lesson")
            pattern = self.exercise.current_pattern
            if self._help_panel and pattern:
                lesson = conjugation_lesson(pattern, self._current_full_answer())
                self._open_guide(lesson.title, lesson.content)
        else:
            self.lesson_frame.grid_remove()
            self.lesson_button.configure(text="Show lesson")
            self._show_hidden_lesson_state()

    def _resize_wrapped_content(self, event=None) -> None:
        width = max(320, self.winfo_width() - 40)
        self.instructions_label.configure(wraplength=width)
        self.phrase_label.configure(wraplength=width)
        self.translation_label.configure(wraplength=width)
        self.feedback_label.configure(wraplength=width)

    def _previous_pronoun(self) -> None:
        self._resolve_unfinished_miss()
        verb, pronoun = self.exercise.previous_prompt()
        self._update_prompt(verb, pronoun)

    def _check(self) -> None:
        if not self.answer_var.get().strip():
            self.feedback_var.set("Enter a conjugation first.")
            return
        answer = self.answer_var.get()
        newly_resolved = not self._attempt_state.resolved
        correct = self.exercise.check_answer(answer)
        full_answer = self._displayed_answer()
        if full_answer:
            self._attempt_state.note_answer(answer, correct)
            if correct:
                self._emit_resolution("correct", answer)
        if correct:
            message = f"Correct: {full_answer}" if full_answer else "Correct!"
            if newly_resolved:
                self._show_comparison()
                _speak_answer(self, self.listen_indicator, full_answer or "")
        else:
            self._last_wrong = answer
            diagnosis = self._diagnose(answer)
            pattern = self.exercise.current_pattern
            message = (
                f"{diagnosis.message} Try again, show the answer, or open the lesson for {pattern.infinitive}."
                if full_answer and pattern else f"{diagnosis.message} Try again."
            )
        self.feedback_var.set(message)
        self._answer_audio_ready = True
        self._refresh_audio_states()
        self._refresh_stats()

    def _diagnose(self, answer: str):
        """Diagnose against the verb form, including forms for other subjects."""

        pattern = self.exercise.current_pattern
        assert pattern is not None
        index = self.exercise.current_index
        accepted = pattern.accepted_form_answers(index, self.exercise.current_pronoun)
        return diagnose_answer(
            answer, accepted[0], accepted[1:], english=False,
            other_forms=other_conjugation_forms(pattern, index), infinitive=pattern.infinitive,
        )

    def _show_comparison(self) -> None:
        attempt = self._last_wrong
        typed = self.answer_var.get().strip()
        if typed and self._diagnose(typed).kind != "correct":
            attempt = typed
        if attempt and self.exercise.current_pattern is not None:
            self.comparison.show(attempt, self._diagnose(attempt).closest)
        else:
            self.comparison.clear()

    def _current_full_answer(self) -> str | None:
        pattern = self.exercise.current_pattern
        if pattern is None:
            return None
        index = self.exercise.current_index
        if index < 0 or index >= len(pattern.pronouns) or index >= len(pattern.answers):
            return None
        pronoun = self.exercise.current_pronoun
        answer = pattern.answers[index]
        if not pronoun or not answer:
            return None
        return pattern.full_answer(index, pronoun)

    def _displayed_answer(self) -> str | None:
        return self._sentence.answer if self._sentence else self._current_full_answer()

    def _show_answer(self) -> None:
        if self.exercise.current_pattern is None:
            self.feedback_var.set("Click 'Start practice' to get a question first.")
            return
        full_answer = self._displayed_answer()
        if full_answer:
            self.feedback_var.set(f"Answer: {full_answer}")
            newly_resolved = not self._attempt_state.resolved
            self._attempt_state.mark_support("reveal")
            self._emit_resolution("skipped", self.answer_var.get())
            if newly_resolved:
                self._show_comparison()
                _speak_answer(self, self.listen_indicator, full_answer)
        else:
            self.feedback_var.set("Answer unavailable.")
        self._answer_audio_ready = True
        self._refresh_audio_states()

    def _skip(self) -> None:
        if self.exercise.current_pattern is None:
            return
        self._emit_resolution("skipped", self.answer_var.get())
        self.feedback_var.set("Skipped. This verb form remains available for review.")
        self._cycle_pronoun()

    def _resolve_unfinished_miss(self) -> None:
        if self.exercise.current_pattern and self._attempt_state.answer_count:
            self._emit_resolution("incorrect", self._attempt_state.last_answer)

    def resolve_unfinished_attempt(self) -> None:
        self._resolve_unfinished_miss()

    def _emit_resolution(self, outcome: str, answer: str | None) -> None:
        pattern = self.exercise.current_pattern
        full_answer = self._current_full_answer()
        if pattern is None or full_answer is None:
            return
        evidence = self._attempt_state.resolve(outcome, answer)
        if evidence is None:
            return
        person = (
            "first_singular", "second_singular", "third_singular",
            "first_plural", "second_plural", "third_plural",
        )[self.exercise.current_index]
        first_try, support_used, first_try_correct, final_answer = evidence
        prompt = self.phrase_var.get().strip() or pattern.infinitive
        if self._sentence:
            prompt = f"{prompt} ({pattern.infinitive})"
        self._on_resolution(AttemptResolution(
            language=pattern.language or active_language_key(), exercise_id="conjugation",
            skill="verb_form", direction="target_form", item_id=pattern.form_id(person),
            outcome=outcome, first_try=first_try, support_used=support_used,
            answer=final_answer, first_try_correct=first_try_correct,
            prompt=prompt,
            correct_answer=full_answer,
        ))

    def _refresh_stats(self) -> None:
        state = self.exercise.state
        self.stats.update_state(state.accuracy, state.current_streak)

    def _update_pronunciations(self, verb: str, pronoun: str) -> None:
        if verb:
            self.verb_ipa_var.set(to_ipa(verb))
            self.verb_phonetic_var.set(to_phonetic(verb))
        else:
            self.verb_ipa_var.set("")
            self.verb_phonetic_var.set("")

        if pronoun:
            base_pronoun = pronoun.strip()
        else:
            base_pronoun = ""

        if base_pronoun:
            self.pronoun_ipa_var.set(to_ipa(base_pronoun))
            self.pronoun_phonetic_var.set(to_phonetic(base_pronoun))
        else:
            self.pronoun_ipa_var.set("")
            self.pronoun_phonetic_var.set("")

        if not self._lesson_visible:
            self._show_hidden_lesson_state()

    def _show_hidden_lesson_state(self) -> None:
        """Keep the conjugation panel empty of lesson content until requested."""

        if not self._help_panel:
            return
        self._help_panel.set_content(
            "Conjugation lesson",
            "Lesson hidden. Select Show lesson when you want conjugation instructions.",
        )


    def _refresh_audio_states(self) -> None:
        verb_available = self._started and bool(self.exercise.current_pattern and self.exercise.current_pattern.infinitive)
        if not self._tts_enabled:
            self.listen_infinitive_button.state(["disabled"])
            self.listen_answer_button.state(["disabled"])
            return
        if verb_available:
            self.listen_infinitive_button.state(["!disabled"])
        else:
            self.listen_infinitive_button.state(["disabled"])
        if verb_available and self._answer_audio_ready:
            self.listen_answer_button.state(["!disabled"])
        else:
            self.listen_answer_button.state(["disabled"])

    def _listen_infinitive(self) -> None:
        if not self._tts_enabled:
            return
        pattern = self.exercise.current_pattern
        if not pattern:
            return
        _queue_tts_request(self, self.listen_indicator, pattern.infinitive)

    def _listen_answer(self) -> None:
        if not self._tts_enabled or not self._answer_audio_ready:
            return
        answer = self._displayed_answer()
        if not answer:
            return
        # Hearing the answer before the item is finished is help; afterwards
        # (resolved), mark_support is a no-op.
        self._attempt_state.mark_support("hint")
        _queue_tts_request(self, self.listen_indicator, answer)


class SentencePracticeTab(KeyboardNavigableTab):
    """Tab displaying sentences along with IPA and learner-friendly phonetics."""

    def __init__(
        self,
        master: tk.Misc,
        exercise: SentencePracticeExercise,
        on_resolution: Callable[[AttemptResolution], None],
        help_panel: PronunciationHelpPanel | None = None,
        readiness_provider: Callable[[Sentence], dict[TargetKey, ReadinessSnapshot]] | None = None,
        default_support: str = "Recommended",
    ) -> None:
        super().__init__(master, padding=12)
        self.exercise = exercise
        self._on_resolution = on_resolution
        self._help_panel = help_panel
        self._readiness_provider = readiness_provider
        self.category_var = tk.StringVar(value="all")
        self.use_generator_var = tk.BooleanVar(value=self.exercise.use_generator)
        self.sentence_var = tk.StringVar(value="Click New Sentence to begin")
        self.ipa_var = tk.StringVar()
        self.phonetic_var = tk.StringVar()
        self.translation_var = tk.StringVar(value="Translation hidden")
        self.feedback_var = tk.StringVar(value="")
        self.support_choice_var = tk.StringVar(value=default_support)
        self.readiness_var = tk.StringVar(value="")
        self.scaffold_var = tk.StringVar(value="")
        self.answer_var = tk.StringVar(value="")
        self._current_translation = ""
        self._current_prompt = ""
        self._attempt_state = PromptAttemptState()
        self._session_target_evidence: dict[TargetKey, SessionTargetEvidence] = {}
        self._current_snapshots: dict[TargetKey, ReadinessSnapshot] = {}
        self._history = []
        self._history_index = -1
        self._last_wrong: str | None = None
        # Pause on each finished sentence; Enter then moves on.
        self._enter_advances = True

        self._build()

    def _build(self) -> None:
        cat_values = category_values()
        ttk.Label(self, text="Category:").grid(row=0, column=0, sticky="w")
        ttk.OptionMenu(
            self, self.category_var, self.category_var.get(), *cat_values, command=self._change_category
        ).grid(row=0, column=1, sticky="w")

        ttk.Checkbutton(
            self,
            text="Use sentence generator",
            variable=self.use_generator_var,
            command=self._toggle_generator,
        ).grid(row=0, column=2, sticky="w", padx=(12, 0))

        ttk.Label(self, textvariable=self.sentence_var, font=("Helvetica", 18, "bold")).grid(
            row=1, column=0, columnspan=2, pady=(16, 4), sticky="w"
        )
        listen_state = tk.NORMAL if tts_available() else tk.DISABLED
        listen_frame = ttk.Frame(self)
        listen_frame.grid(row=1, column=2, sticky="ne")
        self.listen_button = ttk.Button(listen_frame, text="Listen", command=self._listen_sentence, state=listen_state)
        self.listen_button.grid(row=0, column=0, sticky="ew")
        listen_frame.columnconfigure(0, weight=1)
        self.listen_indicator = TTSStatusIndicator(listen_frame)
        self.listen_indicator.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        ttk.Label(self, textvariable=self.ipa_var, font=("Helvetica", 12, "italic"), foreground="gray25").grid(
            row=2, column=0, columnspan=3, sticky="w"
        )
        ttk.Label(self, textvariable=self.phonetic_var, font=("Helvetica", 12), foreground="gray35").grid(
            row=3, column=0, columnspan=3, sticky="w"
        )

        answer_entry = ttk.Entry(self, textvariable=self.answer_var, width=34)
        answer_entry.grid(row=4, column=0, columnspan=2, pady=(10, 0), sticky="we")

        button_frame = ttk.Frame(self)
        button_frame.grid(row=4, column=2, rowspan=2, padx=(8, 0), pady=(10, 0), sticky="ns")
        self.check_button = ttk.Button(button_frame, text="Check", command=self._check_answer, state=tk.DISABLED)
        self.check_button.pack(fill=tk.X, pady=2)
        self.reveal_button = ttk.Button(
            button_frame, text="Reveal", command=self._reveal_translation, state=tk.DISABLED
        )
        self.reveal_button.pack(fill=tk.X, pady=2)
        self.hint_button = ttk.Button(button_frame, text="Hint", command=self._show_hint, state=tk.DISABLED)
        self.hint_button.pack(fill=tk.X, pady=2)
        self.lesson_button = ttk.Button(button_frame, text="Open lesson", command=self._open_lesson, state=tk.DISABLED)
        self.lesson_button.pack(fill=tk.X, pady=2)
        self.skip_button = ttk.Button(button_frame, text="Skip", command=self._skip, state=tk.DISABLED)
        self.skip_button.pack(fill=tk.X, pady=2)
        self.prev_button = ttk.Button(button_frame, text="Previous", command=self._previous_sentence, state=tk.DISABLED)
        self.prev_button.pack(fill=tk.X, pady=2)
        self.next_button = ttk.Button(button_frame, text="New Sentence", command=self._next_sentence)
        self.next_button.pack(fill=tk.X, pady=2)

        ttk.Label(self, textvariable=self.translation_var, font=("Helvetica", 12), foreground="slategray").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )
        ttk.Label(self, textvariable=self.feedback_var, foreground="steelblue", justify=tk.LEFT).grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(8, 0)
        )
        self.comparison = AnswerComparison(self)
        self.comparison.grid(row=7, column=0, columnspan=3, sticky="we", pady=(6, 0))
        self.comparison.clear()

        support_frame = ttk.Frame(self)
        support_frame.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Label(support_frame, text="Sentence support:").pack(side=tk.LEFT)
        ttk.OptionMenu(
            support_frame,
            self.support_choice_var,
            self.support_choice_var.get(),
            "Recommended",
            *SUPPORT_LEVELS,
            command=self._change_support_level,
        ).pack(side=tk.LEFT, padx=(6, 12))
        ttk.Label(support_frame, textvariable=self.readiness_var, foreground="slateblue").pack(side=tk.LEFT)
        ttk.Label(self, textvariable=self.scaffold_var, wraplength=720, justify=tk.LEFT).grid(
            row=9, column=0, columnspan=3, sticky="w", pady=(4, 0)
        )

        self.set_default_button(self.check_button)
        self.register_action_buttons(
            [self.listen_button, self.check_button, self.reveal_button, self.hint_button, self.lesson_button, self.skip_button, self.prev_button, self.next_button]
        )
        self.update_enter_target(None)

        for i in range(3):
            self.columnconfigure(i, weight=1)

    def _change_category(self, category: str) -> None:
        self._resolve_unfinished_miss()
        self.exercise.set_category(category)
        self._reset_history()
        self._next_sentence()

    def _toggle_generator(self) -> None:
        self.exercise.use_generator = self.use_generator_var.get()

    def _next_sentence(self) -> None:
        self._resolve_unfinished_miss()
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            sentence = self._history[self._history_index]
        else:
            sentence = self.exercise.next_sentence()
            self._history.append(sentence)
            self._history_index = len(self._history) - 1
        self._load_sentence(sentence)

    def _previous_sentence(self) -> None:
        self._resolve_unfinished_miss()
        if self._history_index <= 0:
            return
        self._history_index -= 1
        sentence = self._history[self._history_index]
        self._load_sentence(sentence)

    def _load_sentence(self, sentence) -> None:
        self.exercise.current_sentence = sentence
        self._current_prompt = sentence.french
        self.sentence_var.set(sentence.french)
        self.ipa_var.set(sentence.ipa)
        self.phonetic_var.set(sentence.phonetic)
        self._current_translation = sentence.english
        self.translation_var.set("Translation hidden")
        self.feedback_var.set("")
        self.answer_var.set("")
        self.comparison.clear()
        self._last_wrong = None
        self._attempt_state = PromptAttemptState()
        self._refresh_readiness(sentence)
        self.check_button.state(["!disabled"])
        self.reveal_button.state(["!disabled"])
        self.hint_button.state(["!disabled"])
        self.lesson_button.state(["!disabled"])
        self.skip_button.state(["!disabled"])
        if self._history_index > 0:
            self.prev_button.state(["!disabled"])
        else:
            self.prev_button.state(["disabled"])
        self.update_enter_target(self.focus_get())
        if self._help_panel:
            explanation = explain_pronunciation(sentence.french)
            self._set_guide("Pronunciation guide", explanation)

    def _change_support_level(self, _selection: str) -> None:
        sentence = self.exercise.current_sentence
        if sentence:
            self._refresh_readiness(sentence)

    def _refresh_readiness(self, sentence: Sentence) -> None:
        if not sentence.guided_ready:
            self._current_snapshots = {}
            self.readiness_var.set("Direct browsing: generated or untagged sentence")
            self.scaffold_var.set("Guided readiness is available only for validated, authored sentences.")
            return
        snapshots = self._readiness_provider(sentence) if self._readiness_provider else {}
        self._current_snapshots = snapshots
        selected = self.support_choice_var.get()
        readiness = recommend_sentence_support(
            sentence,
            snapshots,
            self._session_target_evidence,
            None if selected == "Recommended" else selected,
        )
        self.readiness_var.set(
            f"Recommended: {readiness.recommended_level} · Showing: {readiness.presentation_level}"
        )
        self.scaffold_var.set(support_scaffold(sentence, readiness.presentation_level))
        # A visible scaffold is real help, even when it was recommended rather
        # than explicitly requested. Preserve that distinction in the eventual
        # sentence event instead of counting a scaffolded answer as unaided.
        if readiness.presentation_level != "Independent":
            self._attempt_state.mark_support("hint")

    def _reset_history(self) -> None:
        self._history = []
        self._history_index = -1
        self._current_translation = ""
        self._current_prompt = ""
        self.translation_var.set("Translation hidden")
        self.feedback_var.set("")
        self.answer_var.set("")
        self.check_button.state(["disabled"])
        self.reveal_button.state(["disabled"])
        self.hint_button.state(["disabled"])
        self.skip_button.state(["disabled"])
        self.prev_button.state(["disabled"])
        self.update_enter_target(self.focus_get())

    def _reveal_translation(self) -> None:
        if self._current_translation:
            self.translation_var.set(f"Translation: {self._current_translation}")
            self._attempt_state.mark_support("reveal")
            self._emit_resolution("skipped", self.answer_var.get())
            self._show_result("Translation revealed.")

    def _check_answer(self) -> None:
        if not self._current_translation or not self._current_prompt:
            self.feedback_var.set("Click New Sentence to begin.")
            return
        answer = self.answer_var.get()
        if not answer.strip():
            self.feedback_var.set("Type your answer first.")
            return
        sentence = self.exercise.current_sentence
        diagnosis = self._diagnose(answer)
        correct = diagnosis.kind == "correct"
        self._attempt_state.note_answer(answer, correct)
        if correct:
            self._emit_resolution("correct", answer)
            self.translation_var.set(f"Translation: {self._current_translation}")
            self._show_result("Correct.")
            return
        self._last_wrong = answer
        # Typos, accents, and word order are named as such; only a real miss
        # points at (and records) one of the sentence's core targets.
        if sentence and sentence.guided_ready and diagnosis.kind in ("wrong", "missing"):
            feedback = targeted_sentence_feedback(sentence, answer, self._current_snapshots)
            self.feedback_var.set(feedback.message)
            self._record_session_target(feedback.target_key, missed=True)
            if self._help_panel and feedback.lesson:
                self._set_guide("Targeted sentence lesson", feedback.lesson)
            self._refresh_readiness(sentence)
        else:
            self.feedback_var.set(f"{diagnosis.message} Try again, reveal it, or use Hint for the pronunciation guide.")

    def _diagnose(self, answer: str):
        sentence = self.exercise.current_sentence
        accepted = tuple(sentence.accepted_answers) if sentence else ()
        return diagnose_answer(answer, self._current_translation, accepted)

    def _show_result(self, heading: str) -> None:
        """Hold the finished sentence: what differed, then hear it again."""

        self.feedback_var.set(f"{heading} Press Enter or choose New Sentence to continue.")
        attempt = self._last_wrong
        typed = self.answer_var.get().strip()
        if typed and self._diagnose(typed).kind != "correct":
            attempt = typed
        if attempt:
            self.comparison.show(attempt, self._diagnose(attempt).closest)
        else:
            self.comparison.clear()
        self.check_button.state(["disabled"])
        self.update_enter_target(self.focus_get())
        _speak_answer(self, self.listen_indicator, self._current_prompt)

    def _show_hint(self) -> None:
        sentence = self.exercise.current_sentence
        if not sentence:
            return
        self._attempt_state.mark_support("hint")
        if sentence.guided_ready:
            feedback = targeted_sentence_feedback(sentence, self.answer_var.get(), self._current_snapshots)
            self._record_session_target(feedback.target_key, helped=True)
            if self._help_panel:
                self._set_guide("Targeted sentence lesson", feedback.lesson, show=True)
            self.feedback_var.set(
                f"Hint: {feedback.message} Your next answer will be recorded as helped."
            )
            self._refresh_readiness(sentence)
        else:
            if self._help_panel:
                self._set_guide("Pronunciation guide", explain_pronunciation(sentence.french), show=True)
            self.feedback_var.set("Hint shown in the pronunciation guide. Your next answer will be recorded as helped.")

    def _open_lesson(self) -> None:
        sentence = self.exercise.current_sentence
        if sentence:
            self._attempt_state.mark_support("hint")
            lesson = sentence_lesson(sentence)
            self._open_guide(lesson.title, lesson.content)
            self.feedback_var.set("Lesson opened. Your answer will be recorded as helped.")

    def _record_session_target(
        self, target_key: TargetKey | None, *, missed: bool = False, helped: bool = False
    ) -> None:
        if target_key is None:
            return
        current = self._session_target_evidence.get(target_key, SessionTargetEvidence())
        self._session_target_evidence[target_key] = SessionTargetEvidence(
            misses=current.misses + int(missed),
            help_uses=current.help_uses + int(helped),
        )

    def _skip(self) -> None:
        if not self.exercise.current_sentence:
            return
        self._emit_resolution("skipped", self.answer_var.get())
        self.feedback_var.set("Skipped. This sentence remains available for review.")
        self._next_sentence()

    def _resolve_unfinished_miss(self) -> None:
        if self.exercise.current_sentence and self._attempt_state.answer_count:
            self._emit_resolution("incorrect", self._attempt_state.last_answer)

    def resolve_unfinished_attempt(self) -> None:
        self._resolve_unfinished_miss()

    def _emit_resolution(self, outcome: str, answer: str | None) -> None:
        sentence = self.exercise.current_sentence
        if sentence is None:
            return
        evidence = self._attempt_state.resolve(outcome, answer)
        if evidence is None:
            return
        first_try, support_used, first_try_correct, final_answer = evidence
        self._on_resolution(AttemptResolution(
            language=sentence.language or active_language_key(), exercise_id="sentence",
            skill="sentence_translation", direction="target_to_english", item_id=sentence.id,
            outcome=outcome, first_try=first_try, support_used=support_used,
            answer=final_answer, first_try_correct=first_try_correct,
            prompt=sentence.french, correct_answer=sentence.english,
        ))

    def _listen_sentence(self) -> None:
        text = self.sentence_var.get()
        if text:
            _queue_tts_request(self, self.listen_indicator, text)


class FlipCardTab(KeyboardNavigableTab):
    """Flip-card memorization tab that toggles between front/back text."""

    def __init__(
        self,
        master: tk.Misc,
        exercise: FlipCardExercise,
        on_resolution: Callable[[AttemptResolution], None],
        help_panel: PronunciationHelpPanel | None = None,
    ) -> None:
        super().__init__(master, padding=12)
        self.exercise = exercise
        self._on_resolution = on_resolution
        self._help_panel = help_panel
        self.category_var = tk.StringVar(value="all")
        self.language_label = language_label()
        self.side_var = tk.StringVar(value=f"Front ({self.language_label})")
        self.card_var = tk.StringVar(value="Press Next to start")
        self.translation_var = tk.StringVar()
        self.ipa_var = tk.StringVar()
        self.phonetic_var = tk.StringVar()
        self._attempt_state = PromptAttemptState()

        self._build()

    def _build(self) -> None:
        cat_values = category_values()
        ttk.Label(self, text="Category:").grid(row=0, column=0, sticky="w")
        ttk.OptionMenu(
            self, self.category_var, self.category_var.get(), *cat_values, command=self._change_category
        ).grid(row=0, column=1, sticky="w")
        ttk.Button(self, text="Shuffle Deck", command=self._refresh).grid(row=0, column=2, sticky="e")

        ttk.Label(self, textvariable=self.side_var, font=("Helvetica", 12, "italic"), foreground="gray25").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(8, 0)
        )
        ttk.Label(self, textvariable=self.card_var, font=("Helvetica", 20, "bold")).grid(
            row=2, column=0, columnspan=2, sticky="we", pady=(8, 4)
        )
        listen_state = tk.NORMAL if tts_available() else tk.DISABLED
        listen_frame = ttk.Frame(self)
        listen_frame.grid(row=2, column=2, sticky="ne")
        self.listen_button = ttk.Button(listen_frame, text="Listen", command=self._listen_card, state=listen_state)
        self.listen_button.grid(row=0, column=0, sticky="ew")
        listen_frame.columnconfigure(0, weight=1)
        self.listen_indicator = TTSStatusIndicator(listen_frame)
        self.listen_indicator.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        ttk.Label(self, textvariable=self.translation_var, font=("Helvetica", 12), foreground="slategray").grid(
            row=3, column=0, columnspan=3, sticky="w"
        )
        ttk.Label(self, textvariable=self.ipa_var, font=("Helvetica", 12, "italic"), foreground="gray25").grid(
            row=4, column=0, columnspan=3, sticky="w"
        )
        ttk.Label(self, textvariable=self.phonetic_var, font=("Helvetica", 12), foreground="gray35").grid(
            row=5, column=0, columnspan=3, sticky="w"
        )

        button_frame = ttk.Frame(self)
        button_frame.grid(row=6, column=0, columnspan=3, pady=(12, 0))
        self.flip_button = ttk.Button(button_frame, text="Flip", command=self._flip)
        self.flip_button.pack(side=tk.LEFT, padx=2)
        self.lesson_button = ttk.Button(button_frame, text="Open lesson", command=self._open_lesson)
        self.lesson_button.pack(side=tk.LEFT, padx=2)
        self.knew_button = ttk.Button(button_frame, text="I knew this", command=lambda: self._mark_result(True))
        self.knew_button.pack(side=tk.LEFT, padx=2)
        self.didnt_know_button = ttk.Button(button_frame, text="Didn't know", command=lambda: self._mark_result(False))
        self.didnt_know_button.pack(side=tk.LEFT, padx=2)
        self.next_button = ttk.Button(button_frame, text="Next", command=self._next_card)
        self.next_button.pack(side=tk.LEFT, padx=2)

        self.set_default_button(self.next_button)
        self.register_action_buttons(
            [
                self.listen_button,
                self.flip_button,
                self.lesson_button,
                self.knew_button,
                self.didnt_know_button,
                self.next_button,
            ]
        )
        self.update_enter_target(None)

        self.stats = StatsBar(self)
        self.stats.grid(row=7, column=0, columnspan=3, sticky="we", pady=(12, 0))

        for i in range(3):
            self.columnconfigure(i, weight=1)

    def _change_category(self, category: str) -> None:
        self.exercise.set_category(category)
        self._next_card()

    def _refresh(self) -> None:
        self.exercise.refresh_deck()
        self._next_card()

    def _next_card(self) -> None:
        card = self.exercise.next_card()
        if card is None:
            self.side_var.set("No cards")
            self.card_var.set("No cards available for this category.")
            self.translation_var.set("")
            self.ipa_var.set("")
            self.phonetic_var.set("")
            return
        self._update_view(card)
        self._attempt_state = PromptAttemptState()

    def _flip(self) -> None:
        card = self.exercise.flip()
        if card:
            self._attempt_state.mark_support("reveal")
            self._update_view(card)

    def _update_view(self, card) -> None:
        if self.exercise.showing_front:
            self.side_var.set(f"Front ({self.language_label})")
            self.card_var.set(card.french)
            self.translation_var.set("Flip to reveal the English meaning.")
        else:
            self.side_var.set("Back (English)")
            self.card_var.set(card.english)
            self.translation_var.set(f"{self.language_label}: {card.french}")
        self.ipa_var.set(card.ipa)
        self.phonetic_var.set(card.phonetic)
        if self._help_panel:
            explanation = explain_pronunciation(card.french)
            self._set_guide("Pronunciation guide", explanation)

    def _mark_result(self, knew: bool) -> None:
        self.exercise.mark_known(knew)
        card = self.exercise.current_card
        if card:
            evidence = self._attempt_state.resolve("correct" if knew else "incorrect")
            if evidence is not None:
                first_try, support_used, first_try_correct, answer = evidence
                self._on_resolution(AttemptResolution(
                    language=active_language_key(), exercise_id="flip_card", skill="card_recall",
                    direction="self_rating", item_id=card.id, outcome="correct" if knew else "incorrect",
                    first_try=first_try, support_used=support_used, answer=answer,
                    first_try_correct=first_try_correct, prompt=card.french, correct_answer=card.english,
                ))
        self.stats.update_state(self.exercise.state.accuracy, self.exercise.state.current_streak)
        self._next_card()

    def _open_lesson(self) -> None:
        card = self.exercise.current_card
        if card:
            self._attempt_state.mark_support("hint")
            lesson = card_lesson(card)
            self._open_guide(lesson.title, lesson.content)

    def _listen_card(self) -> None:
        card = self.exercise.current_card
        if card:
            _queue_tts_request(self, self.listen_indicator, card.french)


def other_conjugation_forms(
    pattern: ConjugationPattern, index: int,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Each other subject's forms, verb-only and with every written pronoun.

    A form shared with the asked subject is still listed; the caller checks
    correctness first, so a shared form is accepted before this is consulted.
    """

    forms = []
    for other, label in enumerate(pattern.pronouns):
        if other == index:
            continue
        variants = tuple(part.strip() for part in label.split("/"))
        forms.append((label, (pattern.answers[other],
                              *(pattern.full_answer(other, variant) for variant in variants))))
    return tuple(forms)


@dataclass(frozen=True)
class GuidedItem:
    """Presentation data for one planner recommendation."""

    recommendation: PlannerRecommendation
    prompt: str
    correct_answer: str
    accepted_answers: tuple[str, ...] = ()
    audio_text: str = ""
    lesson_title: str = "Active guide"
    lesson: str = ""
    scaffold: str = ""
    review_item: ReviewItem | None = None
    sentence: Sentence | None = None
    answer_audio_text: str = ""
    vocabulary: VocabularyItem | None = None
    # English answers tolerate dropped articles and contractions; target-language
    # answers must not, or French "il a" would accept "il".
    answer_in_english: bool = True
    # Shown with the answer once the item is finished, e.g. "door" for porte.
    meaning: str = ""
    # Conjugation only: the verb's other subjects and their forms, so a real
    # form for the wrong subject can be named in feedback.
    other_forms: tuple[tuple[str, tuple[str, ...]], ...] = ()
    infinitive: str = ""

    @property
    def spoken_answer(self) -> str:
        """The target-language text to speak once the item is finished."""
        if self.answer_audio_text:
            return self.answer_audio_text
        return self.audio_text if self.answer_in_english else self.correct_answer

    @property
    def answer_line(self) -> str:
        """The finished item's answer, paired with its meaning when useful."""
        target = self.spoken_answer or self.correct_answer
        meaning = self.meaning or (self.correct_answer if self.answer_in_english else "")
        return f"{target} — {meaning}" if meaning and meaning != target else target


class HomeTab(KeyboardNavigableTab):
    """Launch surface for guided learning and direct focused practice."""

    def __init__(
        self,
        master: tk.Misc,
        recommendation_provider: Callable[[], tuple[int, PlannerRecommendation]],
        on_continue: Callable[[], None],
        on_focus: Callable[[str], None],
    ) -> None:
        super().__init__(master, padding=18)
        self._recommendation_provider = recommendation_provider
        self._on_continue = on_continue
        self._on_focus = on_focus
        self.due_var = tk.StringVar()
        self.recommendation_var = tk.StringVar()

        ttk.Label(self, text=f"Learn {language_label()}", font=("Helvetica", 22, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w"
        )
        ttk.Label(
            self,
            text="A short mixed session balances due review, new targets, and useful repairs.",
            font=("Helvetica", 11),
            foreground="gray40",
            wraplength=680,
            justify=tk.LEFT,
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 18))
        ttk.Label(self, textvariable=self.due_var, font=("Helvetica", 14, "bold")).grid(
            row=2, column=0, columnspan=4, sticky="w"
        )
        ttk.Label(
            self,
            textvariable=self.recommendation_var,
            wraplength=680,
            justify=tk.LEFT,
            foreground="slateblue",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 14))

        self.continue_button = ttk.Button(self, text="Continue learning", command=self._on_continue)
        self.continue_button.grid(row=4, column=0, sticky="w", pady=(0, 24))

        ttk.Label(self, text="Focused practice", font=("Helvetica", 13, "bold")).grid(
            row=5, column=0, columnspan=4, sticky="w", pady=(0, 8)
        )
        focused = (
            ("Vocabulary", "Flashcards"),
            ("Conjugation", "Conjugation"),
            ("Sentences", "Sentence Practice"),
            ("Review", "Review"),
        )
        self.focus_buttons: list[ttk.Button] = []
        for column, (label, destination) in enumerate(focused):
            button = ttk.Button(
                self, text=label, command=lambda name=destination: self._on_focus(name)
            )
            button.grid(row=6, column=column, sticky="ew", padx=(0, 8))
            self.focus_buttons.append(button)
            self.columnconfigure(column, weight=1)
        self.register_action_buttons([self.continue_button, *self.focus_buttons])
        self.refresh()

    def refresh(self) -> None:
        due_count, recommendation = self._recommendation_provider()
        noun = "item" if due_count == 1 else "items"
        self.due_var.set(f"{due_count} due {noun}")
        if recommendation.source == "empty":
            self.recommendation_var.set(recommendation.reason)
            self.continue_button.configure(text="Open guided practice")
        else:
            self.recommendation_var.set(f"Recommended next: {recommendation.reason}")
            self.continue_button.configure(text="Continue learning")


class GuidedPracticeTab(KeyboardNavigableTab):
    """One consistent presentation for planner-selected mixed practice."""

    def __init__(
        self,
        master: tk.Misc,
        item_provider: Callable[[], GuidedItem | None],
        on_complete: Callable[
            [GuidedItem, AttemptResolution | None, str, bool, TargetKey | None, frozenset[str]], None
        ],
        on_support_change: Callable[[str | None], None],
        on_end: Callable[[], None],
        recap_provider: Callable[[], str],
        help_panel: PronunciationHelpPanel | None = None,
        default_support: str = "Recommended",
    ) -> None:
        super().__init__(master, padding=16)
        self._item_provider = item_provider
        self._on_complete = on_complete
        self._on_support_change = on_support_change
        self._on_end = on_end
        self._recap_provider = recap_provider
        self._help_panel = help_panel
        self.current_item: GuidedItem | None = None
        self._attempt_state = PromptAttemptState()
        self._trouble_target: TargetKey | None = None
        # The learner's latest wrong attempt, compared with the answer at the end.
        self._last_wrong: str | None = None
        # Enter checks an open answer, then moves to the next item.
        self._enter_advances = True
        self._guide_content = ("Active guide", "Start a guided session to see help for the current item.")
        self.reason_var = tk.StringVar()
        self.kind_var = tk.StringVar(value="Guided practice")
        self.prompt_var = tk.StringVar(value="Choose Start to begin.")
        self.scaffold_var = tk.StringVar()
        self.answer_var = tk.StringVar()
        self.feedback_var = tk.StringVar()
        self.support_var = tk.StringVar(value=default_support)
        self._build()

    def _build(self) -> None:
        self.kind_label = ttk.Label(
            self, textvariable=self.kind_var, font=("Helvetica", 18, "bold"),
            wraplength=650, justify=tk.LEFT,
        )
        self.kind_label.grid(row=0, column=0, columnspan=3, sticky="ew")
        self.reason_label = ttk.Label(
            self, textvariable=self.reason_var, foreground="slateblue",
            wraplength=650, justify=tk.LEFT,
        )
        self.reason_label.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(4, 12))
        self.prompt_label = ttk.Label(
            self, textvariable=self.prompt_var, font=("Helvetica", 17, "bold"),
            wraplength=650, justify=tk.LEFT,
        )
        self.prompt_label.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))

        self.listen_button = ttk.Button(self, text="Listen", command=self._listen)
        self.listen_button.grid(row=2, column=2, sticky="e")
        self.listen_indicator = TTSStatusIndicator(self)
        self.listen_indicator.grid(row=3, column=2, sticky="ew")
        self.scaffold_label = ttk.Label(
            self, textvariable=self.scaffold_var, wraplength=650, justify=tk.LEFT,
            foreground="gray35",
        )
        self.scaffold_label.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 10))

        ttk.Label(self, text="Your answer:", font=("Helvetica", 11, "bold")).grid(
            row=4, column=0, sticky="w"
        )
        self.answer_entry = ttk.Entry(self, textvariable=self.answer_var, width=38)
        self.answer_entry.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(3, 0))
        AccentToolbar(self, self.answer_entry).grid(row=6, column=0, columnspan=2, sticky="w")

        controls = ttk.Frame(self)
        controls.grid(row=5, column=2, rowspan=3, sticky="ns", padx=(10, 0))
        self.check_button = ttk.Button(controls, text="Check", command=self._check)
        self.check_button.pack(fill=tk.X, pady=2)
        self.hint_button = ttk.Button(controls, text="Hint", command=self._hint)
        self.hint_button.pack(fill=tk.X, pady=2)
        self.lesson_button = ttk.Button(controls, text="Open lesson", command=self._lesson)
        self.lesson_button.pack(fill=tk.X, pady=2)
        self.reveal_button = ttk.Button(controls, text="Reveal", command=self._reveal)
        self.reveal_button.pack(fill=tk.X, pady=2)
        self.skip_button = ttk.Button(controls, text="Skip", command=self._skip)
        self.skip_button.pack(fill=tk.X, pady=2)
        self.next_button = ttk.Button(controls, text="Next", command=self.load_next)
        self.next_button.pack(fill=tk.X, pady=2)

        self.feedback_label = ttk.Label(
            self, textvariable=self.feedback_var, foreground="steelblue",
            wraplength=650, justify=tk.LEFT,
        )
        self.feedback_label.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        for label in (
            self.kind_label, self.reason_label, self.prompt_label,
            self.scaffold_label, self.feedback_label,
        ):
            label.bind("<Configure>", self._resize_wrapped_content)
        self.comparison = AnswerComparison(self)
        self.comparison.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.comparison.clear()

        options = ttk.Frame(self)
        options.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(16, 0))
        ttk.Label(options, text="Sentence support:").pack(side=tk.LEFT)
        ttk.OptionMenu(
            options, self.support_var, self.support_var.get(), "Recommended", *SUPPORT_LEVELS,
            command=self._change_support,
        ).pack(side=tk.LEFT, padx=(6, 18))
        self.end_button = ttk.Button(options, text="End session", command=self._end_session)
        self.end_button.pack(side=tk.RIGHT)

        self.set_default_button(self.check_button)
        self.register_action_buttons([
            self.listen_button, self.check_button, self.hint_button, self.lesson_button,
            self.reveal_button, self.skip_button, self.next_button, self.end_button,
        ])
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self.columnconfigure(2, weight=0)
        self._set_active(False)

    def _resize_wrapped_content(self, event) -> None:
        # The canvas constrains this tab independently of its requested width.
        # Wrap inside the allocated grid cell, including room for label borders.
        width = max(1, event.width - 4)
        if int(event.widget.cget("wraplength")) != width:
            event.widget.configure(wraplength=width)

    def load_next(self) -> None:
        if self.current_item and not self._attempt_state.resolved:
            if self._attempt_state.answer_count:
                self._finish("incorrect", self._attempt_state.last_answer, False)
            else:
                self._finish("skipped", "", False)
        item = self._item_provider()
        self.current_item = item
        self.answer_var.set("")
        self.feedback_var.set("")
        self.comparison.clear()
        self._attempt_state = PromptAttemptState()
        self._trouble_target = None
        self._last_wrong = None
        if item is None:
            self.kind_var.set("Session recap")
            self.reason_var.set("")
            self.prompt_var.set(self._recap_provider())
            self.scaffold_var.set("Return Home or choose a focused tab whenever you are ready.")
            self._set_active(False)
            self._set_guide("Session complete", "Your durable progress has been saved.")
            return

        rec = item.recommendation
        labels = {
            "flashcard": "Vocabulary",
            "conjugation": "Conjugation",
            "sentence": "Sentence",
            "review": "Review",
        }
        kind = labels.get(rec.destination_exercise_id or "", "Guided practice")
        self.kind_var.set(f"{kind} · retry" if rec.source == "relearn" else kind)
        self.reason_var.set(rec.reason)
        self.prompt_var.set(item.prompt)
        self.scaffold_var.set(item.scaffold)
        if item.sentence and item.scaffold and rec.support_level != "Independent":
            self._attempt_state.mark_support("hint")
        self._set_active(True)
        self.listen_button.configure(state=tk.NORMAL if item.audio_text and tts_available() else tk.DISABLED)
        self.lesson_button.configure(state=tk.NORMAL if item.lesson else tk.DISABLED)
        self.next_button.configure(state=tk.DISABLED)
        self.answer_entry.focus_set()
        self.update_enter_target(self.answer_entry)
        if item.audio_text:
            self._set_guide("Pronunciation guide", explain_pronunciation(item.audio_text))
        else:
            self._set_guide("Active guide", "Answer the prompt. Hint gives a clue; Open lesson shows help for this item.")

    def _set_active(self, active: bool) -> None:
        state = tk.NORMAL if active else tk.DISABLED
        for button in (self.check_button, self.hint_button, self.reveal_button, self.skip_button):
            button.configure(state=state)
        self.answer_entry.configure(state=state)
        if not active:
            self.listen_button.configure(state=tk.DISABLED)
            self.lesson_button.configure(state=tk.DISABLED)
        self.next_button.configure(state=tk.NORMAL if not active else tk.DISABLED)
        self.update_enter_target(self.focus_get())

    def _check(self) -> None:
        item = self.current_item
        answer = self.answer_var.get()
        if item is None:
            return
        if not answer.strip():
            self.feedback_var.set("Type your answer first.")
            return
        diagnosis = self._diagnose(answer)
        correct = diagnosis.kind == "correct"
        self._attempt_state.note_answer(answer, correct)
        if correct:
            self._finish("correct", answer, True)
            self._show_result("Correct:")
            return
        self._last_wrong = answer
        message = diagnosis.message
        # A typo, accent, or word-order slip is not a failure of a sentence's
        # core word or form, so only a real miss names (and repairs) a target.
        if item.sentence and diagnosis.kind in ("wrong", "missing"):
            feedback = targeted_sentence_feedback(item.sentence, answer, {})
            self._trouble_target = feedback.target_key
            message = feedback.message
            if feedback.lesson:
                self._set_guide("Targeted sentence lesson", feedback.lesson)
        self.feedback_var.set(f"{message} Try again, or use Hint, Open lesson, Reveal, or Skip.")

    def _diagnose(self, answer: str):
        item = self.current_item
        assert item is not None
        return diagnose_answer(
            answer, item.correct_answer, item.accepted_answers,
            english=item.answer_in_english, other_forms=item.other_forms,
            infinitive=item.infinitive or None,
        )

    def _show_result(self, heading: str) -> None:
        """Show the finished item's answer, what differed, and speak it."""

        item = self.current_item
        if item is None:
            return
        self.feedback_var.set(
            f"{heading} {item.answer_line}\nPress Enter or choose Next to continue."
        )
        attempt = self._last_wrong
        typed = self.answer_var.get().strip()
        if typed and self._diagnose(typed).kind != "correct":
            attempt = typed
        if attempt:
            self.comparison.show(attempt, self._diagnose(attempt).closest)
        else:
            self.comparison.clear()
        spoken = item.spoken_answer
        if spoken and tts_available():
            self.listen_button.configure(state=tk.NORMAL)
        _speak_answer(self, self.listen_indicator, spoken)

    def _hint(self) -> None:
        item = self.current_item
        if item is None:
            return
        self._attempt_state.mark_support("hint")
        if item.sentence:
            feedback = targeted_sentence_feedback(item.sentence, self.answer_var.get(), {})
            self._trouble_target = feedback.target_key
            message = feedback.message
            self._set_guide("Sentence hint", feedback.lesson or message, show=True)
        elif item.recommendation.skill == "vocabulary" and item.recommendation.direction == "english_to_target":
            message = vocabulary_hint(item.vocabulary) if item.vocabulary else "Recall the target word."
            self._set_guide("Vocabulary hint", message, show=True)
        else:
            lengths = " + ".join(str(len(word)) for word in item.correct_answer.split())
            message = f'The answer starts with “{item.correct_answer[:1]}” and has word length: {lengths}.'
            self._set_guide("Answer hint", message, show=True)
        self.feedback_var.set(f"Hint: {message} Your answer will be recorded as helped.")

    def _lesson(self) -> None:
        item = self.current_item
        if item and item.lesson:
            self._attempt_state.mark_support("hint")
            self._set_guide(item.lesson_title, item.lesson, show=True)
            self.feedback_var.set("Lesson opened. Your answer will be recorded as helped.")

    def _reveal(self) -> None:
        item = self.current_item
        if item is None:
            return
        self._attempt_state.mark_support("reveal")
        self._finish("skipped", self.answer_var.get(), False)
        self._show_result("Answer:")

    def _skip(self) -> None:
        if self.current_item is None:
            return
        self._finish("skipped", self.answer_var.get(), False)
        self.feedback_var.set("Skipped. Choose Next to continue.")

    def _finish(self, outcome: str, answer: str, correct: bool) -> None:
        item = self.current_item
        if item is None:
            return
        evidence = self._attempt_state.resolve(outcome, answer)
        if evidence is None:
            return
        first_try, support_used, first_try_correct, final_answer = evidence
        rec = item.recommendation
        resolution = None
        if rec.key:
            resolution = AttemptResolution(
                language=rec.language,
                exercise_id=rec.destination_exercise_id or "review",
                skill=rec.skill or "card_recall",
                direction=rec.direction or "self_rating",
                item_id=rec.item_id or "unknown",
                outcome=outcome,
                first_try=first_try,
                support_used=support_used,
                answer=final_answer,
                first_try_correct=first_try_correct,
                prompt=item.prompt,
                correct_answer=item.correct_answer,
            )
        self._on_complete(item, resolution, final_answer or "", correct, self._trouble_target, support_used)
        self._set_active(False)
        self.next_button.configure(state=tk.NORMAL)
        self.next_button.focus_set()

    def _listen(self) -> None:
        item = self.current_item
        if item is None:
            return
        if self._attempt_state.resolved:
            # Replaying a finished item's answer is review, not help.
            _queue_tts_request(self, self.listen_indicator, item.spoken_answer)
            return
        if item.answer_audio_text or item.audio_text:
            if item.answer_audio_text:
                self._attempt_state.mark_support("hint")
            _queue_tts_request(self, self.listen_indicator, item.answer_audio_text or item.audio_text)

    def _change_support(self, selection: str) -> None:
        self._on_support_change(None if selection == "Recommended" else selection)
        if self.current_item and self.current_item.recommendation.destination_exercise_id == "sentence":
            updated = self._item_provider()
            if updated and updated.recommendation.key == self.current_item.recommendation.key:
                self.current_item = updated
                self.scaffold_var.set(updated.scaffold)
                if updated.scaffold and updated.recommendation.support_level != "Independent":
                    self._attempt_state.mark_support("hint")

    def _end_session(self) -> None:
        if self.current_item and not self._attempt_state.resolved:
            self._finish("skipped", self.answer_var.get(), False)
        self._on_end()
        self.current_item = None
        self.load_next()

    def resolve_unfinished_attempt(self) -> None:
        if (self.current_item and not self._attempt_state.resolved
                and self._attempt_state.answer_count):
            self._finish("incorrect", self._attempt_state.last_answer, False)


class ReviewTab(KeyboardNavigableTab):
    """Multiple-choice review tab based on wrong/missed answers from the previous session."""

    def __init__(
        self,
        master: tk.Misc,
        items: list[ReviewItem],
        on_attempt: Callable[[ReviewItem, str, bool], None],
        help_panel: PronunciationHelpPanel | None = None,
    ) -> None:
        super().__init__(master, padding=12)
        self._items = items
        self._on_attempt = on_attempt
        self._help_panel = help_panel
        self._index = 0

        self.title_var = tk.StringVar(value="Review")
        self.prompt_var = tk.StringVar(value="")
        self.feedback_var = tk.StringVar(value="")
        self.selected_var = tk.StringVar(value="")

        self._options_frame: ttk.Frame | None = None
        self._option_buttons: list[ttk.Radiobutton] = []
        self._translation_pool = self._build_translation_pool()
        self._conjugation_pool = self._build_conjugation_pool()

        self._build()
        self._load_current()

    def refresh_items(self, items: list[ReviewItem]) -> None:
        """Reload due cards when the learner enters Review during this session."""

        self._items = items
        self._index = 0
        self._load_current()

    def _build_translation_pool(self) -> list[str]:
        pool = [item.english for item in vocabulary_items()]
        pool.extend(sentence.english for sentence in sentences())
        return [value for value in pool if value]

    def _build_conjugation_pool(self) -> list[str]:
        pool: list[str] = []
        for pattern in present_tense_patterns():
            for pronoun, answer in zip(pattern.pronouns, pattern.answers):
                if pronoun and answer:
                    pool.append(f"{pronoun} {answer}")
        return pool

    def _build(self) -> None:
        ttk.Label(self, textvariable=self.title_var, font=("Helvetica", 18, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(self, textvariable=self.prompt_var, font=("Helvetica", 16, "bold"), wraplength=520).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(10, 10)
        )

        self._options_frame = ttk.Frame(self)
        self._options_frame.grid(row=2, column=0, columnspan=2, sticky="w")

        self.check_button = ttk.Button(self, text="Check", command=self._check)
        self.check_button.grid(row=3, column=0, sticky="w", pady=(12, 0))
        self.lesson_button = ttk.Button(self, text="Open lesson", command=self._open_lesson)
        self.lesson_button.grid(row=3, column=1, sticky="w", pady=(12, 0))
        self.set_default_button(self.check_button)
        self.register_action_buttons([self.check_button, self.lesson_button])
        self.update_enter_target(None)

        ttk.Label(self, textvariable=self.feedback_var, foreground="steelblue").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(10, 0)
        )

        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)

    def _load_current(self) -> None:
        if not self._items:
            self.prompt_var.set("No review items are due. Practice normally and missed items will appear here immediately.")
            self.feedback_var.set("")
            self.check_button.state(["disabled"])
            self.lesson_button.state(["disabled"])
            self._set_guide("Review help", "No review item selected.")
            return
        if self._index >= len(self._items):
            self.prompt_var.set("Review complete for this session.")
            self.feedback_var.set("")
            self.check_button.state(["disabled"])
            self.lesson_button.state(["disabled"])
            self._set_guide("Review help", "Review complete for this session.")
            return

        item = self._items[self._index]
        self.feedback_var.set("")
        self.selected_var.set("")
        self.check_button.state(["!disabled"])
        self.lesson_button.state(["!disabled"])
        self.prompt_var.set(f"{item.exercise}: {item.prompt}")
        self._set_guide("Review help", "Answer the prompt, or select Open lesson for help with this item.")

        options = self._build_options(item)
        self._render_options(options)

    def _open_lesson(self) -> None:
        if self._index < len(self._items):
            lesson = review_lesson(self._items[self._index])
            self._open_guide(lesson.title, lesson.content)

    def _build_options(self, item: ReviewItem) -> list[str]:
        correct = item.correct_answer
        pool = self._conjugation_pool if correct in self._conjugation_pool else self._translation_pool
        candidates = [value for value in pool if value and value != correct]
        distractors = sample(candidates, k=min(3, len(candidates))) if candidates else []
        options = [correct, *distractors]
        # Ensure uniqueness and stable order while keeping correct present.
        seen: set[str] = set()
        unique: list[str] = []
        for value in options:
            if value and value not in seen:
                unique.append(value)
                seen.add(value)
        return sample(unique, k=len(unique)) if len(unique) > 1 else unique

    def _render_options(self, options: list[str]) -> None:
        assert self._options_frame is not None
        for widget in self._options_frame.winfo_children():
            widget.destroy()
        self._option_buttons.clear()

        for idx, option in enumerate(options):
            btn = ttk.Radiobutton(self._options_frame, text=option, value=option, variable=self.selected_var)
            btn.grid(row=idx, column=0, sticky="w", pady=2)
            self._option_buttons.append(btn)

    def _check(self) -> None:
        if not self._items or self._index >= len(self._items):
            return
        item = self._items[self._index]
        choice = self.selected_var.get()
        if not choice:
            self.feedback_var.set("Pick an answer first.")
            return
        correct = choice == item.correct_answer
        self._on_attempt(item, choice, correct)
        self.feedback_var.set("Correct!" if correct else f"Not quite. Correct answer: {item.correct_answer}")
        self._index += 1
        self.after(650, self._load_current)


class LangPracticeApp(tk.Tk):
    """Main application window."""

    def __init__(self, registry: ExerciseRegistry | None = None) -> None:
        super().__init__()
        self.session_metrics = SessionMetrics()
        self._session_timer_job: str | None = None
        project_root = Path(__file__).resolve().parent.parent
        self.db_path = project_root / "cache" / "review.sqlite3"
        self.settings = load_settings()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.language_var = tk.StringVar(value=active_language_key())
        self.geometry("1080x720")
        self.minsize(760, 520)
        self.resizable(True, True)
        self._install_styles()
        database: ReviewDB | None = None
        try:
            database = ReviewDB(self.db_path)
            self.review_db = database
            self.session_id = database.start_session()
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            if database is not None:
                database.close()
            self.review_db = None
            self.session_id = ""
            self._build_database_recovery(exc)
            return

        self.registry = registry or build_exercise_registry()
        self._guided_states: dict[str, SessionState] = {}
        self._tab_hosts: dict[str, ScrollableTabHost] = {}
        self._tab_widgets: dict[str, KeyboardNavigableTab] = {}
        self.container: ttk.Frame | None = None
        self.notebook: ttk.Notebook | None = None
        self.help_panel: PronunciationHelpPanel | None = None
        self._build_menu()
        self._apply_window_title()
        self._build_tabs()
        self._install_keyboard_shortcuts()
        self.bind("<<NotebookTabChanged>>", self._on_tab_changed, add="+")
        self.after(0, self._on_tab_changed)
        self._start_session_timer()

    def _build_database_recovery(self, error: Exception) -> None:
        """Keep diagnostics reachable when study data prevents normal startup."""

        self.title("lang_practice - study data recovery")
        menu_bar = tk.Menu(self)
        tools_menu = tk.Menu(menu_bar, tearoff=False)
        tools_menu.add_command(label="Doctor", command=self._show_doctor)
        menu_bar.add_cascade(label="Tools", menu=tools_menu)
        self.config(menu=menu_bar)

        frame = ttk.Frame(self, padding=24)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="Study data needs attention", font=("Helvetica", 16, "bold")).pack(
            anchor="w", pady=(0, 12)
        )
        message = tk.Text(frame, wrap="word", height=12, width=78)
        message.insert("1.0", database_recovery_message(self.db_path, error))
        message.configure(state="disabled")
        message.pack(fill=tk.BOTH, expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(fill=tk.X, pady=(16, 0))
        doctor_button = ttk.Button(buttons, text="Open Doctor", command=self._show_doctor)
        doctor_button.pack(side=tk.LEFT)
        ttk.Button(buttons, text="Close", command=self._on_close).pack(side=tk.RIGHT)
        doctor_button.focus_set()

    def _install_styles(self) -> None:
        style = ttk.Style(self)
        base_font = tkfont.nametofont("TkDefaultFont")
        bold_font = base_font.copy()
        bold_font.configure(weight="bold")
        style.configure("EnterTarget.TButton", font=bold_font)

    def _apply_window_title(self) -> None:
        language_label = get_active_module().label
        self.title(f"lang_practice - {language_label}")

    def _build_menu(self) -> None:
        menu_bar = tk.Menu(self)
        language_menu = tk.Menu(menu_bar, tearoff=False)
        for key, module in sorted(available_modules().items(), key=lambda item: item[1].label):
            language_menu.add_radiobutton(
                label=module.label,
                value=key,
                variable=self.language_var,
                command=lambda lang_key=key: self._switch_language(lang_key),
            )
        menu_bar.add_cascade(label="Language", menu=language_menu)
        view_menu = tk.Menu(menu_bar, tearoff=False)
        view_menu.add_command(label="Progress", command=self._show_progress)
        menu_bar.add_cascade(label="View", menu=view_menu)
        menu_bar.add_command(label="Settings", command=self._show_settings)
        tools_menu = tk.Menu(menu_bar, tearoff=False)
        tools_menu.add_command(label="Doctor", command=self._show_doctor)
        menu_bar.add_cascade(label="Tools", menu=tools_menu)
        help_menu = tk.Menu(menu_bar, tearoff=False)
        help_menu.add_command(label="About", command=self._show_about)
        menu_bar.add_cascade(label="Help", menu=help_menu)
        self.config(menu=menu_bar)

    def _build_tabs(self) -> None:
        if self.container:
            self.container.destroy()

        self.container = ttk.Frame(self)
        self.container.pack(fill=tk.BOTH, expand=True)

        self.notebook = ttk.Notebook(self.container)
        self.notebook.grid(row=0, column=0, sticky="nsew")

        self.help_panel = PronunciationHelpPanel(self.container)
        self.help_panel.grid(row=0, column=1, sticky="nsew")
        self.guide_toggle_button = ttk.Button(self.container, text="Hide guide", command=self._toggle_help_panel)
        self.guide_toggle_button.grid(row=1, column=1, sticky="ne", padx=8, pady=(0, 6))

        self.session_footer = SessionFooter(self.container, self.session_metrics)
        self.session_footer.grid(row=1, column=0, sticky="ew")
        self.session_footer.refresh()

        self.container.columnconfigure(0, weight=3)
        self.container.columnconfigure(1, weight=2)
        self.container.rowconfigure(0, weight=1)
        self.container.rowconfigure(1, weight=0)

        self._tab_hosts = {}
        self._tab_widgets = {}

        home_host = ScrollableTabHost(self.notebook)
        home_tab = HomeTab(
            home_host.canvas,
            self._home_recommendation,
            lambda: self._select_tab("Guided Practice", start_guided=True),
            self._select_tab,
        )
        home_host.set_content(home_tab)
        self.notebook.add(home_host, text="Home")
        self._tab_hosts["Home"] = home_host
        self._tab_widgets["Home"] = home_tab

        guided_host = ScrollableTabHost(self.notebook)
        guided_tab = GuidedPracticeTab(
            guided_host.canvas,
            self._guided_item,
            self._complete_guided_item,
            self._adjust_guided_support,
            self._end_guided_session,
            self._guided_recap,
            self.help_panel,
            self.settings.default_sentence_support,
        )
        guided_host.set_content(guided_tab)
        self.notebook.add(guided_host, text="Guided Practice")
        self._tab_hosts["Guided Practice"] = guided_host
        self._tab_widgets["Guided Practice"] = guided_tab

        for name in self.registry.names():
            exercise = self.registry.create(name)
            host = ScrollableTabHost(self.notebook)
            if isinstance(exercise, FlashcardExercise):
                tab = FlashcardTab(host.canvas, exercise, self._record_resolution, self.help_panel)
            elif isinstance(exercise, SentencePracticeExercise):
                tab = SentencePracticeTab(
                    host.canvas,
                    exercise,
                    self._record_resolution,
                    self.help_panel,
                    self._sentence_readiness_snapshots,
                    self.settings.default_sentence_support,
                )
            elif isinstance(exercise, FlipCardExercise):
                tab = FlipCardTab(host.canvas, exercise, self._record_resolution, self.help_panel)
            elif isinstance(exercise, ConjugationExercise):
                tab = ConjugationTab(
                    host.canvas, exercise, self._record_resolution, self.help_panel,
                    practiced_vocabulary=lambda language: self.review_db.practiced_vocabulary_ids(language=language),
                )
            else:
                continue
            host.set_content(tab)
            self.notebook.add(host, text=name)
            self._tab_hosts[name] = host
            self._tab_widgets[name] = tab

        review_items = self._load_review_items()
        review_host = ScrollableTabHost(self.notebook)
        review_tab = ReviewTab(review_host.canvas, review_items, self._on_attempt, self.help_panel)
        review_host.set_content(review_tab)
        self.notebook.add(review_host, text="Review")
        self._tab_hosts["Review"] = review_host
        self._tab_widgets["Review"] = review_tab

    def _guided_state(self) -> SessionState:
        language = active_language_key()
        state = self._guided_states.get(language)
        if state is None:
            support = self.settings.default_sentence_support
            state = SessionState(
                self.session_id,
                language,
                goal=self.settings.session_goal,
                new_item_limit=self.settings.new_item_limit,
                support_override=None if support == "Recommended" else support,
            )
            self._guided_states[language] = state
        return state

    def _planner_recommendation(self) -> tuple[PlannerRecommendation, list[ReviewItem], dict[TargetKey, ReadinessSnapshot]]:
        now = datetime.now(timezone.utc)
        catalog, due, snapshots = load_planner_inputs(
            self.review_db, active_language_key(), now=now
        )
        recommendation = recommend_next(catalog, due, snapshots, self._guided_state(), now=now)
        return recommendation, due, snapshots

    def _home_recommendation(self) -> tuple[int, PlannerRecommendation]:
        recommendation, _due, _snapshots = self._planner_recommendation()
        due_count = self.review_db.due_count(language=active_language_key())
        return due_count, recommendation

    def _guided_item(self) -> GuidedItem | None:
        recommendation, due, _snapshots = self._planner_recommendation()
        if recommendation.source == "empty":
            return None
        return self._guided_item_for(recommendation, due)

    def _guided_item_for(
        self, recommendation: PlannerRecommendation, due: list[ReviewItem]
    ) -> GuidedItem:
        language = recommendation.language
        if recommendation.key is None:
            review_item = next((item for item in due if item.id == recommendation.queue_id), None)
            if review_item is None:
                raise ValueError("The recommended review item is no longer due")
            lesson = review_lesson(review_item)
            target_answer = (review_item.exercise.casefold() == "conjugation"
                             or review_item.prompt.startswith("Translate to "))
            if target_answer:
                # Speaking a production answer before it is checked counts
                # as help, as it does for guided verb forms.
                audio = {"answer_audio_text": review_item.correct_answer}
                meaning = review_item.prompt.partition(": ")[2] if review_item.prompt.startswith(
                    "Translate to ") else ""
            else:
                audio = {"audio_text": review_item.prompt.removeprefix("Translate: ").strip()}
                meaning = ""
            return GuidedItem(
                recommendation,
                review_item.prompt,
                review_item.correct_answer,
                review_item=review_item,
                lesson_title=lesson.title, lesson=lesson.content,
                answer_in_english=not target_answer,
                meaning=meaning,
                **audio,
            )

        if recommendation.skill == "vocabulary":
            word = next(
                item for item in vocabulary_items(language=language)
                if item.id == recommendation.item_id
            )
            lesson = vocabulary_lesson(word)
            if recommendation.direction == "english_to_target":
                prompt, answer = f"Translate to {language_label()}: {word.english}", word.french
                # accepted_answers lists English variants, so none apply here.
                return GuidedItem(
                    recommendation, prompt, answer,
                    lesson_title=lesson.title, lesson=lesson.content, vocabulary=word,
                    answer_in_english=False, meaning=word.english,
                )
            return GuidedItem(
                recommendation,
                f"Translate: {word.french}",
                word.english,
                tuple(word.accepted_answers),
                word.french,
                lesson.title,
                lesson.content,
                vocabulary=word,
            )

        if recommendation.skill == "verb_form":
            people = (
                "first_singular", "second_singular", "third_singular",
                "first_plural", "second_plural", "third_plural",
            )
            for pattern in present_tense_patterns(language):
                for index, person in enumerate(people):
                    if pattern.form_id(person) == recommendation.item_id:
                        pronoun = pattern.choose_pronoun(index)
                        full_answer = pattern.full_answer(index, pronoun)
                        lesson = conjugation_lesson(pattern, full_answer)
                        return GuidedItem(
                            recommendation,
                            f"Complete: {pronoun} ______ ({pattern.infinitive})",
                            full_answer,
                            accepted_answers=(pattern.answers[index],),
                            audio_text=pattern.infinitive,
                            lesson_title=lesson.title,
                            lesson=lesson.content,
                            scaffold="Enter the verb alone or the full subject + verb phrase.",
                            answer_audio_text=full_answer,
                            answer_in_english=False,
                            meaning=f"{pattern.infinitive}, {pattern.english}",
                            other_forms=other_conjugation_forms(pattern, index),
                            infinitive=pattern.infinitive,
                        )
            raise ValueError(f"Unknown guided form: {recommendation.item_id}")

        if recommendation.skill == "sentence_translation":
            sentence = next(
                item for item in guided_sentences(language) if item.id == recommendation.item_id
            )
            level = recommendation.support_level or "Independent"
            lesson = sentence_lesson(sentence)
            return GuidedItem(
                recommendation,
                f"Translate: {sentence.french}",
                sentence.english,
                tuple(sentence.accepted_answers),
                sentence.french,
                lesson.title,
                lesson.content,
                support_scaffold(sentence, level),
                sentence=sentence,
            )
        raise ValueError(f"Unsupported guided destination: {recommendation.destination_exercise_id}")

    def _complete_guided_item(
        self,
        item: GuidedItem,
        resolution: AttemptResolution | None,
        answer: str,
        correct: bool,
        trouble_target: TargetKey | None,
        support_used: frozenset[str] = frozenset(),
    ) -> None:
        state = self._guided_state()
        if resolution is not None:
            event = self._record_resolution(resolution)
            state.record_result(item.recommendation, event, trouble_target=trouble_target)
        else:
            review_item = item.review_item
            if review_item is None:
                raise ValueError("Legacy guided review is missing its queue row")
            self.review_db.resolve_review_item(review_item, user_answer=answer, correct=correct)
            # Legacy review has no semantic target identity. Keep its result in
            # the launch recap without appending invented durable evidence.
            event = AttemptEvent(
                event_id=uuid4().hex,
                occurred_at=datetime.now(timezone.utc),
                session_id=self.session_id,
                language=item.recommendation.language,
                exercise_id="review",
                skill="card_recall",
                direction="self_rating",
                item_id=f"legacy:{review_item.id}",
                outcome="correct" if correct else "skipped",
                first_try=False,
                support_used=support_used,
                answer=answer,
                first_try_correct=None,
            )
            state.record_result(item.recommendation, event)
            self.session_metrics.register_attempt(correct)
            self.session_footer.refresh()
        home = self._tab_widgets.get("Home")
        if isinstance(home, HomeTab):
            home.refresh()

    def _adjust_guided_support(self, level: str | None) -> None:
        self._guided_state().adjust_support(level)

    def _end_guided_session(self) -> None:
        self._guided_state().end_early()

    def _guided_recap(self) -> str:
        recap = self._guided_state().recap()
        # Sentence labels end in punctuation; trim it so the list reads cleanly.
        recovered = [self._target_label(key).rstrip(".!?") for key in recap.recovered]
        still = [self._target_label(key).rstrip(".!?") for key in recap.targets_to_revisit
                 if key not in recap.recovered]
        text = (
            f"Completed {recap.completed}. First-try: {recap.first_try_successes}/"
            f"{recap.first_try_attempts}. Helped: {recap.helped_attempts}. "
            f"Skipped: {recap.skipped}."
        )
        if recovered:
            text += f" Recalled on a retry: {'; '.join(recovered)}."
        text += f" Targets to revisit: {'; '.join(still) if still else 'none'}."
        return text

    def _target_label(self, key: TargetKey) -> str:
        skill, _direction, item_id = key
        language = active_language_key()
        if skill == "vocabulary":
            word = next(
                (item for item in vocabulary_items(language=language) if item.id == item_id), None
            )
            if word:
                return f"{word.french} ({word.english})"
        if skill == "verb_form":
            people = (
                "first_singular", "second_singular", "third_singular",
                "first_plural", "second_plural", "third_plural",
            )
            for pattern in present_tense_patterns(language):
                for index, person in enumerate(people):
                    if pattern.form_id(person) == item_id:
                        return f"{pattern.pronouns[index]} {pattern.answers[index]} ({pattern.infinitive})"
        if skill == "sentence_translation":
            sentence = next(
                (item for item in guided_sentences(language) if item.id == item_id), None
            )
            if sentence:
                return sentence.french
        return item_id.replace("_", " ")

    def _select_tab(self, name: str, *, start_guided: bool = False) -> None:
        if not self.notebook:
            return
        host = self._tab_hosts.get(name)
        if host is None:
            return
        self.notebook.select(host)
        if start_guided:
            tab = self._tab_widgets.get(name)
            if isinstance(tab, GuidedPracticeTab) and tab.current_item is None:
                tab.load_next()

    def _load_review_items(self) -> list[ReviewItem]:
        return self.review_db.due_items(language=active_language_key())

    def _sentence_readiness_snapshots(self, sentence: Sentence) -> dict[TargetKey, ReadinessSnapshot]:
        """Load only the explicit target evidence authored for this sentence."""

        language = sentence.language or active_language_key()
        return {
            key: self.review_db.readiness_snapshot(
                language=language, skill=key[0], direction=key[1], item_id=key[2]
            )
            for key in sentence_target_keys(sentence)
        }

    def _on_attempt(
        self,
        item: ReviewItem,
        user_answer: str,
        correct: bool,
    ) -> None:
        self.session_metrics.register_attempt(correct)
        self.review_db.resolve_review_item(item, user_answer=user_answer, correct=correct)
        footer = self.__dict__.get("session_footer")
        if footer:
            footer.refresh()

    def _record_resolution(self, resolution: AttemptResolution) -> AttemptEvent | None:
        """Turn one guarded focused-practice resolution into durable evidence."""

        event = AttemptEvent(
            event_id=uuid4().hex,
            occurred_at=datetime.now(timezone.utc),
            session_id=self.session_id,
            language=resolution.language,
            exercise_id=resolution.exercise_id,
            skill=resolution.skill,
            direction=resolution.direction,
            item_id=resolution.item_id,
            outcome=resolution.outcome,
            first_try=resolution.first_try,
            support_used=resolution.support_used,
            answer=resolution.answer,
            first_try_correct=resolution.first_try_correct,
        )
        stored = self.review_db.record_event(
            event, prompt=resolution.prompt, correct_answer=resolution.correct_answer
        )
        if stored:
            # A resolution is the meaningful unit in the session recap. A
            # helped/revealed response is intentionally not shown as correct.
            self.session_metrics.register_attempt(
                resolution.outcome == "correct" and not resolution.support_used
            )
        footer = self.__dict__.get("session_footer")
        if footer:
            footer.refresh()
        return event if stored else None

    def _active_exercise_name(self) -> str:
        if not self.notebook:
            return "Unknown"
        selected = self.notebook.select()
        if not selected:
            return "Unknown"
        try:
            text = self.notebook.tab(selected, "text")
        except tk.TclError:
            return "Unknown"
        return str(text) if text else "Unknown"

    def _start_session_timer(self) -> None:
        def _tick() -> None:
            if getattr(self, "session_footer", None):
                self.session_footer.refresh()
            self._session_timer_job = self.after(1000, _tick)

        if self._session_timer_job:
            self.after_cancel(self._session_timer_job)
        self._session_timer_job = self.after(1000, _tick)

    def _on_close(self) -> None:
        if self._session_timer_job:
            try:
                self.after_cancel(self._session_timer_job)
            except tk.TclError:
                pass
            self._session_timer_job = None
        database = getattr(self, "review_db", None)
        try:
            if database is not None:
                self._flush_unfinished_attempts()
                database.end_session(self.session_id)
                database.close()
        finally:
            self.destroy()

    def _install_keyboard_shortcuts(self) -> None:
        def _refresh_target(event=None) -> None:
            tab = self._active_tab()
            if tab:
                tab.update_enter_target(self.focus_get())

        def _enter(event) -> str | None:
            focus = self.focus_get()
            if focus is not None and focus.winfo_toplevel() is not self:
                # Dialogs own their keyboard handling. Never let Return in
                # Settings, Progress, or Doctor submit the practice behind it.
                return None
            tab = self._active_tab()
            if not tab:
                return None
            tab.update_enter_target(focus)
            tab.invoke_check_button()
            return "break"

        self.bind_all("<Return>", _enter, add="+")
        self.bind_all("<KP_Enter>", _enter, add="+")
        self.bind_all("<FocusIn>", _refresh_target, add="+")

    def _active_tab(self) -> KeyboardNavigableTab | None:
        if not self.notebook:
            return None
        selected = self.notebook.select()
        if not selected:
            return None
        try:
            widget = self.notebook.nametowidget(selected)
        except tk.TclError:
            return None
        if isinstance(widget, ScrollableTabHost):
            return widget.content
        if isinstance(widget, KeyboardNavigableTab):
            return widget
        return None

    def _on_tab_changed(self, event=None) -> None:
        tab = self._active_tab()
        if not tab:
            return
        if isinstance(tab, HomeTab):
            tab.refresh()
        if isinstance(tab, ReviewTab):
            tab.refresh_items(self._load_review_items())
        if isinstance(tab, HomeTab) and self.help_panel:
            self.help_panel.set_content(
                "Learning guide",
                "Continue learning follows due work, recent trouble, and a small new-item limit. "
                "Focused tabs remain available at any time.",
            )
        else:
            tab.show_help()
        tab.focus_default_button()
        tab.update_enter_target(self.focus_get())

    def _switch_language(self, key: str) -> None:
        if key == active_language_key():
            return
        self._flush_unfinished_attempts()
        set_active_module(key)
        self.language_var.set(key)
        self.registry = build_exercise_registry()
        self._apply_window_title()
        self._build_tabs()

    def _flush_unfinished_attempts(self) -> None:
        for tab in getattr(self, "_tab_widgets", {}).values():
            tab.resolve_unfinished_attempt()

    def _toggle_help_panel(self) -> None:
        if not self.help_panel:
            return
        if self.help_panel.winfo_ismapped():
            self.help_panel.grid_remove()
            self.guide_toggle_button.configure(text="Show guide")
        else:
            self.help_panel.grid()
            self.guide_toggle_button.configure(text="Hide guide")

    def _show_about(self) -> None:
        language_label = get_active_module().label
        messagebox.showinfo(
            "About lang_practice",
            f"Practice {language_label} vocabulary and conjugations with a friendly GUI."
            "\nDeveloped as a modular example app.",
        )

    def _show_text_window(self, title: str, content: str) -> tk.Toplevel:
        window = tk.Toplevel(self)
        window.title(title)
        window.transient(self)
        window.geometry("680x460")
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        text = tk.Text(frame, wrap="word", height=20, width=72)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        text.insert("1.0", content)
        text.configure(state="disabled")
        close_button = ttk.Button(frame, text="Close", command=window.destroy)
        close_button.grid(
            row=1, column=0, sticky="e", pady=(12, 0)
        )
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        window.bind("<Escape>", lambda _event: window.destroy())
        close_button.focus_set()
        return window

    def _show_progress(self) -> tk.Toplevel:
        language = active_language_key()
        try:
            events = self.review_db.attempts(language=language)
            summary = progress_summary(events)
            due_count = self.review_db.due_count(language=language)
        except Exception as exc:
            return self._show_text_window(
                "Progress",
                f"Progress could not be read: {exc}\n\nRun Tools → Doctor for storage and database checks.",
            )
        lines = [
            f"{get_active_module().label} progress",
            "",
            f"Due now: {due_count}",
            "Recent first-try performance (latest 50 recorded attempts):",
        ]
        if not summary.by_skill_direction:
            lines.append("No detailed attempt history yet. Legacy review rows contribute to Due now only.")
        else:
            for skill, direction, row in summary.by_skill_direction:
                lines.append(
                    f"  {skill.replace('_', ' ')} · {direction.replace('_', ' ')}: "
                    f"{row.successes}/{row.attempts} unaided first-try; {row.helped_attempts} helped"
                )
        lines.extend(("", "Troublesome targets:"))
        if not summary.troublesome_targets:
            lines.append("No recent misses or helped targets recorded.")
        else:
            for target, count in summary.troublesome_targets[:10]:
                lines.append(f"  {self._target_label(target)} — {count} recent miss/help event(s)")
        return self._show_text_window("Progress", "\n".join(lines))

    def _apply_settings(self, settings: AppSettings, language: str) -> None:
        save_settings(settings)
        self.settings = settings
        for state in self._guided_states.values():
            state.goal = settings.session_goal
            state.new_item_limit = settings.new_item_limit
        if language != active_language_key():
            self._switch_language(language)
        else:
            self._refresh_audio_preference()

    def _refresh_audio_preference(self) -> None:
        available = tts_available()
        for tab in self._tab_widgets.values():
            if isinstance(tab, ConjugationTab):
                tab._tts_enabled = available
                tab._refresh_audio_states()
            elif isinstance(tab, GuidedPracticeTab):
                item = tab.current_item
                audio = item and (item.spoken_answer if tab._attempt_state.resolved else item.audio_text)
                tab.listen_button.configure(state=tk.NORMAL if available and audio else tk.DISABLED)
            elif hasattr(tab, "listen_button"):
                tab.listen_button.configure(state=tk.NORMAL if available else tk.DISABLED)

    def _show_settings(self) -> tk.Toplevel:
        window = tk.Toplevel(self)
        window.title("Settings")
        window.transient(self)
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        modules = available_modules()
        language_labels = {module.label: key for key, module in modules.items()}
        language = tk.StringVar(value=modules[active_language_key()].label)
        goal = tk.StringVar(value=str(self.settings.session_goal))
        limit = tk.StringVar(value=str(self.settings.new_item_limit))
        audio = tk.BooleanVar(value=self.settings.audio_enabled)
        auto_play = tk.BooleanVar(value=self.settings.auto_play_answers)
        support = tk.StringVar(value=self.settings.default_sentence_support)
        fields = (
            ("Language", ttk.Combobox(frame, textvariable=language, state="readonly",
                                       values=tuple(sorted(language_labels)))),
            ("Session goal", ttk.Spinbox(frame, from_=1, to=100, textvariable=goal, width=8)),
            ("New-item limit", ttk.Spinbox(frame, from_=0, to=100, textvariable=limit, width=8)),
            ("Default sentence support", ttk.Combobox(
                frame, textvariable=support, state="readonly",
                values=("Recommended", *SUPPORT_LEVELS),
            )),
        )
        for row, (label, widget) in enumerate(fields):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=5)
            widget.grid(row=row, column=1, sticky="ew", pady=5)
        ttk.Checkbutton(frame, text="Enable audio when available", variable=audio).grid(
            row=len(fields), column=0, columnspan=2, sticky="w", pady=5
        )
        ttk.Checkbutton(
            frame, text="Speak the answer after each item", variable=auto_play,
        ).grid(row=len(fields) + 1, column=0, columnspan=2, sticky="w", pady=5)

        def save() -> None:
            try:
                updated = AppSettings(int(goal.get()), int(limit.get()), audio.get(), support.get(),
                                      auto_play.get())
                if updated.session_goal < 1 or not 0 <= updated.new_item_limit <= updated.session_goal:
                    raise ValueError("New-item limit must be between zero and the session goal.")
                self._apply_settings(updated, language_labels[language.get()])
            except (OSError, ValueError) as exc:
                messagebox.showerror("Settings", str(exc), parent=window)
                return
            window.destroy()

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(fields) + 2, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(buttons, text="Save", command=save).pack(side=tk.LEFT)
        window.bind("<Escape>", lambda _event: window.destroy())
        fields[0][1].focus_set()
        return window

    def _show_doctor(self) -> tk.Toplevel:
        report = diagnose(self.db_path, language_registry.STATE_PATH, self.settings)
        content = "\n\n".join((report.storage, report.database, report.tts, report.playback))
        return self._show_text_window("Doctor", content)


def main() -> None:
    """Entry point used by ``python -m lang_practice``."""

    app = LangPracticeApp()
    app.mainloop()


if __name__ == "__main__":
    main()
