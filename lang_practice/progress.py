"""Pure definitions shared by persisted Progress and the session recap."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from .models import AttemptEvent


@dataclass(frozen=True)
class FirstTrySummary:
    successes: int
    attempts: int
    helped_attempts: int
    skipped: int


@dataclass(frozen=True)
class ProgressSummary:
    overall: FirstTrySummary
    by_skill_direction: tuple[tuple[str, str, FirstTrySummary], ...]
    troublesome_targets: tuple[tuple[tuple[str, str, str], int], ...]


def summarize_attempts(events: Iterable[AttemptEvent]) -> FirstTrySummary:
    """Use known first responses as the denominator across every UI surface."""

    materialized = tuple(events)
    known = tuple(event for event in materialized if event.first_try_correct is not None)
    return FirstTrySummary(
        successes=sum(event.first_try_correct is True and not event.support_used for event in known),
        attempts=len(known),
        helped_attempts=sum(bool(event.support_used) for event in materialized),
        skipped=sum(event.outcome == "skipped" for event in materialized),
    )


def progress_summary(events: Iterable[AttemptEvent], *, recent_limit: int = 50) -> ProgressSummary:
    """Summarize the most recent durable events without interpreting legacy rows."""

    if recent_limit < 1:
        raise ValueError("Recent limit must be positive")
    recent = tuple(events)[-recent_limit:]
    grouped: dict[tuple[str, str], list[AttemptEvent]] = {}
    trouble: Counter[tuple[str, str, str]] = Counter()
    for event in recent:
        grouped.setdefault((event.skill, event.direction), []).append(event)
        if event.outcome != "correct" or event.first_try_correct is False or event.support_used:
            trouble[(event.skill, event.direction, event.item_id)] += 1
    rows = tuple(
        (skill, direction, summarize_attempts(group))
        for (skill, direction), group in sorted(grouped.items())
    )
    troublesome = tuple(sorted(trouble.items(), key=lambda item: (-item[1], item[0])))
    return ProgressSummary(summarize_attempts(recent), rows, troublesome)
