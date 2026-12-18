"""Persistent user preferences stored alongside the active language choice."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from . import language_registry
from .sentence_readiness import SUPPORT_LEVELS


@dataclass(frozen=True)
class AppSettings:
    session_goal: int = 12
    new_item_limit: int = 4
    audio_enabled: bool = True
    default_sentence_support: str = "Recommended"
    # Speak the target-language answer once an item is finished. Hearing it
    # after every item is not counted as help.
    auto_play_answers: bool = True


def _read_payload(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def load_settings(path: Path | None = None) -> AppSettings:
    """Load validated preferences, falling back per field when data is malformed."""

    payload = _read_payload(path or language_registry.STATE_PATH)
    goal = payload.get("session_goal", 12)
    limit = payload.get("new_item_limit", 4)
    audio = payload.get("audio_enabled", True)
    support = payload.get("default_sentence_support", "Recommended")
    auto_play = payload.get("auto_play_answers", True)
    if not isinstance(goal, int) or isinstance(goal, bool) or not 1 <= goal <= 100:
        goal = 12
    if not isinstance(limit, int) or isinstance(limit, bool) or not 0 <= limit <= goal:
        limit = min(4, goal)
    if not isinstance(audio, bool):
        audio = True
    if support not in ("Recommended", *SUPPORT_LEVELS):
        support = "Recommended"
    if not isinstance(auto_play, bool):
        auto_play = True
    return AppSettings(goal, limit, audio, support, auto_play)


def save_settings(settings: AppSettings, path: Path | None = None) -> None:
    """Merge preferences into the shared payload without erasing language state."""

    target = path or language_registry.STATE_PATH
    if (not isinstance(settings.session_goal, int) or isinstance(settings.session_goal, bool)
            or not 1 <= settings.session_goal <= 100):
        raise ValueError("Session goal must be between 1 and 100")
    if (not isinstance(settings.new_item_limit, int) or isinstance(settings.new_item_limit, bool)
            or not 0 <= settings.new_item_limit <= settings.session_goal):
        raise ValueError("New-item limit must be between zero and the session goal")
    if not isinstance(settings.audio_enabled, bool):
        raise ValueError("Audio preference must be true or false")
    if settings.default_sentence_support not in ("Recommended", *SUPPORT_LEVELS):
        raise ValueError("Unknown default sentence support")
    if not isinstance(settings.auto_play_answers, bool):
        raise ValueError("Answer audio preference must be true or false")
    payload = _read_payload(target)
    payload.update(asdict(settings))
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
