from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from lang_practice.doctor import diagnose
from lang_practice.models import AttemptEvent
from lang_practice.planner import SessionState
from lang_practice.progress import progress_summary
from lang_practice.review_db import ReviewDB
from lang_practice.settings import AppSettings, load_settings, save_settings
import lang_practice.language_registry as language_registry


@pytest.fixture
def workspace_tmp() -> Path:
    with TemporaryDirectory(dir=Path.cwd()) as directory:
        yield Path(directory)


def _event(
    event_id: str,
    session_id: str,
    *,
    item_id: str,
    first_try_correct: bool | None,
    support: frozenset[str] = frozenset(),
    outcome: str = "correct",
) -> AttemptEvent:
    return AttemptEvent(
        event_id, datetime.now(timezone.utc), session_id, "french", "flashcard",
        "vocabulary", "target_to_english", item_id, outcome,
        first_try_correct is not None, support, None, first_try_correct,
    )


def test_settings_merge_language_and_survive_restart(monkeypatch, workspace_tmp: Path) -> None:
    path = workspace_tmp / "settings.json"
    path.write_text(json.dumps({"last_language": "italian", "future_field": "keep"}), encoding="utf-8")
    selected = AppSettings(18, 6, False, "Guided")
    save_settings(selected, path)
    assert load_settings(path) == selected
    assert json.loads(path.read_text(encoding="utf-8"))["future_field"] == "keep"

    monkeypatch.setattr(language_registry, "STATE_PATH", path)
    language_registry._save_last_key("french")
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["last_language"] == "french"
    assert load_settings(path) == selected


@pytest.mark.parametrize(
    "settings",
    [AppSettings(True, 1), AppSettings(101, 1), AppSettings(5, 6), AppSettings(5, 1, "yes")],
)
def test_settings_reject_values_the_loader_would_not_accept(workspace_tmp: Path, settings: AppSettings) -> None:
    with pytest.raises(ValueError):
        save_settings(settings, workspace_tmp / "settings.json")


def test_progress_and_recap_share_known_first_try_and_help_definitions() -> None:
    events = [
        _event("success", "session", item_id="bonjour", first_try_correct=True),
        _event("helped", "session", item_id="merci", first_try_correct=True,
               support=frozenset({"hint"})),
        _event("miss", "session", item_id="merci", first_try_correct=False),
        _event("legacy", "session", item_id="legacy", first_try_correct=None),
    ]
    summary = progress_summary(events)
    state = SessionState("session", "french")
    # SessionState validates target identity, so use its event list directly to
    # compare the shared pure definitions without manufacturing recommendations.
    state.events.extend(events)
    recap = state.recap()
    assert (summary.overall.successes, summary.overall.attempts,
            summary.overall.helped_attempts) == (1, 3, 1)
    assert (recap.first_try_successes, recap.first_try_attempts,
            recap.helped_attempts) == (1, 3, 1)
    assert summary.troublesome_targets[0] == (("vocabulary", "target_to_english", "merci"), 2)


def test_progress_is_scoped_to_language_and_legacy_rows_are_due_only(workspace_tmp: Path) -> None:
    db = ReviewDB(workspace_tmp / "review.sqlite3")
    session = db.start_session()
    french = _event("french", session, item_id="bonjour", first_try_correct=False,
                    outcome="incorrect")
    italian = AttemptEvent(
        "italian", datetime.now(timezone.utc), session, "italian", "flashcard",
        "vocabulary", "target_to_english", "ciao", "correct", True,
        frozenset(), "hello", True,
    )
    db.record_event(french, prompt="bonjour", correct_answer="hello")
    db.record_event(italian, prompt="ciao", correct_answer="hello")
    db.record_attempt(language="french", exercise="Flashcards", prompt="legacy",
                      correct_answer="old", user_answer="", correct=False)
    french_summary = progress_summary(db.attempts(language="french"))
    italian_summary = progress_summary(db.attempts(language="italian"))
    assert (french_summary.overall.successes, french_summary.overall.attempts) == (0, 1)
    assert (italian_summary.overall.successes, italian_summary.overall.attempts) == (1, 1)
    assert db.due_count(language="french") == 2
    db.close()


def test_doctor_is_read_only_and_reports_corruption(workspace_tmp: Path, monkeypatch) -> None:
    path = workspace_tmp / "review.sqlite3"
    db = ReviewDB(path)
    session = db.start_session()
    event = _event("one", session, item_id="bonjour", first_try_correct=True)
    db.record_event(event, prompt="bonjour", correct_answer="hello")
    before = db.attempts(language="french")
    db.close()

    monkeypatch.setenv("LANG_PRACTICE_TTS_ENABLED", "0")
    report = diagnose(path, workspace_tmp / "settings.json", AppSettings())
    assert "read-only integrity check" in report.database
    assert "LANG_PRACTICE_TTS_ENABLED" in report.tts
    reopened = ReviewDB(path)
    assert reopened.attempts(language="french") == before
    reopened.close()

    corrupt = workspace_tmp / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")
    report = diagnose(corrupt, workspace_tmp / "settings.json", AppSettings())
    assert "could not be read" in report.database
    assert "restore" in report.database.lower()
