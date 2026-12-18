"""Read-only environment diagnostics for the Tools menu."""

from __future__ import annotations

from dataclasses import dataclass
from contextlib import closing
import os
from pathlib import Path
import sqlite3

from .audio import playback_available
from .settings import AppSettings
from .tts_client import available as synthesis_available
from .review_db import ReviewDB


@dataclass(frozen=True)
class DiagnosticReport:
    storage: str
    database: str
    tts: str
    playback: str


def database_recovery_message(db_path: Path, error: Exception) -> str:
    """Return actionable startup guidance without attempting a repair."""

    detail = str(error).strip() or error.__class__.__name__
    if "newer than this app supports" in detail:
        next_step = "Install the app version that created this database (or a newer version), then reopen it."
    else:
        next_step = "Restore a known-good backup only after preserving the current files."
    return (
        "Study data could not be opened. The database was not deleted or replaced.\n\n"
        f"Data file: {db_path}\n"
        f"Error: {detail}\n\n"
        "Close the app, then copy the database and any matching -wal and -shm files to a safe "
        "location before recovery. " + next_step + " Use Tools → Doctor for a read-only health report."
    )


def diagnose(db_path: Path, settings_path: Path, settings: AppSettings) -> DiagnosticReport:
    """Inspect storage and optional audio dependencies without writing anything."""

    storage = f"Settings: {settings_path}\nStudy database: {db_path}"
    if not db_path.exists():
        database = "Database not found. Start the app normally to create it."
    else:
        try:
            uri = db_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
                foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
                schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
                tables = {row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )}
                missing = {"sessions", "review_queue", "attempt_events"} - tables
            database = "Database health: OK (read-only integrity check)."
            if integrity.lower() != "ok":
                database = f"Database health: {integrity}. Restore a backup before more study."
            elif missing:
                database = "Database is readable but missing: " + ", ".join(sorted(missing)) + "."
            elif foreign_key_errors:
                database = "Database has broken references. Restore a known-good backup before more study."
            elif schema_version > ReviewDB.SCHEMA_VERSION:
                database = (
                    f"Database schema {schema_version} is newer than this app supports "
                    f"({ReviewDB.SCHEMA_VERSION}). Update the app before studying."
                )
        except (OSError, sqlite3.Error) as exc:
            database = f"Database could not be read: {exc}. Close other tools and restore a known-good backup if this persists."
    environment_enabled = os.getenv(
        "LANG_PRACTICE_TTS_ENABLED", os.getenv("FRENCH_TTS_ENABLED", "1")
    ).lower() not in {"0", "false", "off"}
    if not environment_enabled:
        tts = "Speech is disabled by LANG_PRACTICE_TTS_ENABLED. Remove the override to use Listen."
    elif not settings.audio_enabled:
        tts = "Speech is disabled in Settings. Enable audio to use Listen."
    elif synthesis_available():
        tts = "Text-to-speech dependency: available. Network access may still be required for new audio."
    else:
        tts = "Text-to-speech dependency unavailable. Install gTTS to enable speech synthesis."
    playback = (
        "Audio playback dependency: available."
        if playback_available()
        else "Audio playback unavailable. Install playsound to hear synthesized files."
    )
    return DiagnosticReport(storage, database, tts, playback)
