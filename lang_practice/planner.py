"""Pure mixed-session decisions and short-lived session bookkeeping.

The caller supplies a catalog, due rows, durable snapshots, a clock, and a
random chooser. Tkinter is deliberately absent from this module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from random import Random
from typing import Callable, Mapping, Sequence

from .data import guided_sentences, present_tense_patterns, vocabulary_items
from .models import AttemptEvent, ReadinessSnapshot
from .review_db import ReviewDB, ReviewItem
from .progress import summarize_attempts
from .sentence_readiness import (
    INDEPENDENT, SUPPORT_LEVELS, SessionTargetEvidence, TargetKey,
    recommend_sentence_support, sentence_target_keys,
)


@dataclass(frozen=True)
class PlannerItem:
    language: str
    exercise_id: str
    skill: str
    direction: str
    item_id: str
    prompt: str

    @property
    def key(self) -> TargetKey:
        return self.skill, self.direction, self.item_id

    @property
    def concept(self) -> tuple[str, str]:
        return self.skill, self.item_id


@dataclass(frozen=True)
class PlannerRecommendation:
    destination_exercise_id: str | None
    skill: str | None
    direction: str | None
    item_id: str | None
    support_level: str | None
    reason: str
    source: str
    language: str
    queue_id: int | None = None
    repair_target: TargetKey | None = None

    @property
    def key(self) -> TargetKey | None:
        if self.skill is None or self.direction is None or self.item_id is None:
            return None
        return self.skill, self.direction, self.item_id


# In-session relearning: a target that was missed, revealed, or answered with
# help returns as the same prompt after a few other items, so it is retrieved
# from memory rather than copied from feedback that is still on screen.
RELEARN_GAP = 3
# Each target may return this many times per session, so a hard item cannot
# trap the learner in a loop. It stays in the recap and the durable schedule.
RELEARN_MAX_RETURNS = 3


@dataclass(frozen=True)
class SessionRecap:
    completed: int
    first_try_successes: int
    first_try_attempts: int
    helped_attempts: int
    skipped: int
    targets_to_revisit: tuple[TargetKey, ...]
    # Targets missed earlier in the session, then recalled unaided on a return.
    recovered: tuple[TargetKey, ...] = ()


@dataclass
class SessionState:
    """Ephemeral pacing and repair context for one language in one launch."""

    session_id: str
    language: str
    goal: int = 12
    new_item_limit: int = 4
    completed: int = 0
    ended: bool = False
    focused_exercise_id: str | None = None
    support_override: str | None = None
    new_concepts: set[tuple[str, str]] = field(default_factory=set)
    presented: set[TargetKey] = field(default_factory=set)
    completed_due_ids: set[int] = field(default_factory=set)
    recent_trouble: dict[TargetKey, SessionTargetEvidence] = field(default_factory=dict)
    trouble_seen: dict[TargetKey, None] = field(default_factory=dict)
    repair_attempted: set[TargetKey] = field(default_factory=set)
    last_key: TargetKey | None = None
    events: list[AttemptEvent] = field(default_factory=list)
    skipped_count: int = 0
    # Target -> value of ``completed`` at which it may return for relearning.
    relearn_due: dict[TargetKey, int] = field(default_factory=dict)
    relearn_returns: dict[TargetKey, int] = field(default_factory=dict)
    recovered: dict[TargetKey, None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.session_id or not self.language:
            raise ValueError("A session needs an ID and language")
        if self.goal < 1 or self.new_item_limit < 0:
            raise ValueError("Session goal must be positive and new-item limit nonnegative")

    def choose_focused_mode(self, exercise_id: str | None) -> None:
        self.focused_exercise_id = exercise_id

    def adjust_support(self, level: str | None) -> None:
        if level is not None and level not in SUPPORT_LEVELS:
            raise ValueError(f"Unknown support level: {level}")
        self.support_override = level

    def end_early(self) -> None:
        self.ended = True

    def record_result(
        self,
        recommendation: PlannerRecommendation,
        event: AttemptEvent | None = None,
        *,
        trouble_target: TargetKey | None = None,
    ) -> None:
        """Consume one recommendation. ``event=None`` means the learner skipped it."""

        if recommendation.language != self.language or (event and event.language != self.language):
            raise ValueError("Cannot mix languages in a planner session")
        if recommendation.source == "empty":
            raise ValueError("An empty recommendation has no result")
        if event and (event.session_id != self.session_id or
                      any(prior.event_id == event.event_id for prior in self.events)):
            raise ValueError("Event belongs to another session or was already counted")
        if event and recommendation.key and (
            event.skill, event.direction, event.item_id
        ) != recommendation.key:
            raise ValueError("Event does not match the recommended target")

        self.completed += 1
        self.last_key = recommendation.key
        if recommendation.key:
            self.presented.add(recommendation.key)
        if recommendation.queue_id is not None:
            self.completed_due_ids.add(recommendation.queue_id)
        if recommendation.source == "new" and recommendation.skill and recommendation.item_id:
            self.new_concepts.add((recommendation.skill, recommendation.item_id))
        target = trouble_target or recommendation.repair_target or recommendation.key
        if recommendation.source == "repair" and recommendation.repair_target:
            self.repair_attempted.add(recommendation.repair_target)
        if recommendation.source == "relearn" and recommendation.key:
            self.relearn_returns[recommendation.key] = self.relearn_returns.get(recommendation.key, 0) + 1

        if event is None:
            self.skipped_count += 1
            if recommendation.key:
                self.relearn_due.pop(recommendation.key, None)
        else:
            self.events.append(event)
            if recommendation.key:
                self._schedule_relearn(recommendation, event)
            if target:
                miss = event.outcome != "correct" or event.first_try_correct is False
                helped = bool(event.support_used)
                if miss or helped:
                    self.trouble_seen[target] = None
                    previous = self.recent_trouble.get(target, SessionTargetEvidence())
                    self.recent_trouble[target] = SessionTargetEvidence(
                        previous.misses + int(miss), previous.help_uses + int(helped)
                    )
                elif target in self.recent_trouble and event.first_try_correct is True:
                    del self.recent_trouble[target]

    def _schedule_relearn(self, recommendation: PlannerRecommendation, event: AttemptEvent) -> None:
        key = recommendation.key
        assert key is not None
        unaided = (event.outcome == "correct" and event.first_try_correct is True
                   and not event.support_used)
        # A plain Skip with no answer and no help is the learner's choice to
        # move on; bringing it back would override that choice.
        chose_to_skip = (event.outcome == "skipped" and not event.support_used
                         and event.first_try_correct is None)
        if unaided:
            if recommendation.source == "relearn":
                self.recovered[key] = None
            self.relearn_due.pop(key, None)
        elif chose_to_skip or self.relearn_returns.get(key, 0) >= RELEARN_MAX_RETURNS:
            self.relearn_due.pop(key, None)
        else:
            self.relearn_due[key] = self.completed + RELEARN_GAP

    @property
    def pending_relearn(self) -> tuple[TargetKey, ...]:
        return tuple(self.relearn_due)

    def recap(self) -> SessionRecap:
        summary = summarize_attempts(self.events)
        return SessionRecap(
            completed=self.completed,
            first_try_successes=summary.successes,
            first_try_attempts=summary.attempts,
            helped_attempts=summary.helped_attempts,
            skipped=self.skipped_count + summary.skipped,
            targets_to_revisit=tuple(self.trouble_seen),
            recovered=tuple(self.recovered),
        )


_PEOPLE = (
    "first_singular", "second_singular", "third_singular",
    "first_plural", "second_plural", "third_plural",
)


def catalog_for_language(language: str) -> tuple[PlannerItem, ...]:
    """Build stable destinations from authored content, excluding generated sentences."""

    items: list[PlannerItem] = []
    for word in vocabulary_items(language=language):
        items.extend((
            PlannerItem(language, "flashcard", "vocabulary", "target_to_english", word.id, word.french),
            PlannerItem(language, "flashcard", "vocabulary", "english_to_target", word.id, word.english),
        ))
    for verb in present_tense_patterns(language):
        items.extend(
            PlannerItem(language, "conjugation", "verb_form", "target_form", verb.form_id(person),
                        f"{verb.infinitive} · {verb.pronouns[index]}")
            for index, person in enumerate(_PEOPLE)
        )
    items.extend(
        PlannerItem(language, "sentence", "sentence_translation", "target_to_english", sentence.id, sentence.french)
        for sentence in guided_sentences(language)
    )
    keys = [item.key for item in items]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Duplicate planner target in {language} catalog")
    return tuple(items)


def load_planner_inputs(
    db: ReviewDB, language: str, *, now: datetime, due_limit: int = 100
) -> tuple[tuple[PlannerItem, ...], list[ReviewItem], dict[TargetKey, ReadinessSnapshot]]:
    """Read current durable inputs once; planning itself remains pure."""

    catalog = catalog_for_language(language)
    due = db.due_items(language=language, limit=due_limit, now=now)
    snapshots = {
        item.key: db.readiness_snapshot(language=language, skill=item.skill,
                                        direction=item.direction, item_id=item.item_id)
        for item in catalog
    }
    return catalog, due, snapshots


def recommend_next(
    catalog: Sequence[PlannerItem],
    due_items: Sequence[ReviewItem],
    snapshots: Mapping[TargetKey, ReadinessSnapshot],
    state: SessionState,
    *,
    now: datetime,
    choose: Callable[[Sequence[PlannerItem]], PlannerItem] | None = None,
) -> PlannerRecommendation:
    """Choose relearning, due work, a targeted repair, or bounded new material.

    Due rows have priority at session start. After a miss, a different
    sentence or direction may repair the target, and the missed prompt itself
    returns after ``RELEARN_GAP`` other items. A consumed due row cannot
    immediately loop back through the same session. Before the session ends,
    any target still awaiting relearning gets a final check.
    """

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Planner clock must be timezone-aware")
    if state.ended:
        return _empty(state, "Your session is complete. You can stop or choose a focused mode.")
    if any(item.language != state.language for item in catalog):
        raise ValueError("Planner catalog contains another language")
    if any(row.language and row.language != state.language for row in due_items):
        raise ValueError("Due work contains another language")
    choose = choose or Random(0).choice
    catalog_by_key = {item.key: item for item in catalog}

    if state.completed >= state.goal:
        return _final_check_or_empty(
            catalog_by_key, state, snapshots,
            "Your session is complete. You can stop or choose a focused mode.",
        )

    relearn = _relearn_candidate(catalog_by_key, state, ignore_gap=False)
    if relearn:
        return _recommend(relearn, state, snapshots, "relearn",
                          "Try this again from memory: it was missed or needed help a few items ago.")

    if state.completed:
        repair = _repair_candidate(catalog, state, choose)
        if repair:
            item, trouble = repair
            return _recommend(item, state, snapshots, "repair",
                              f"Practice {trouble[2]} in a different prompt after a recent miss or hint.",
                              repair_target=trouble)

    for row in due_items:
        if row.id in state.completed_due_ids:
            continue
        parts = row.item_key.split("\x1f")
        if len(parts) == 5 and parts[0] == "v2" and parts[1] == state.language:
            key: TargetKey = parts[2], parts[3], parts[4]
            item = catalog_by_key.get(key)
            if item and _allowed(item, state) and key not in state.presented and key != state.last_key:
                return _recommend(item, state, snapshots, "due",
                                  "This target is due for review based on earlier practice.", queue_id=row.id)
            if item is None and state.focused_exercise_id in (None, "review"):
                return PlannerRecommendation("review", None, None, None, None,
                                             "An earlier practice item is due for review.",
                                             "due", state.language, row.id)
        elif state.focused_exercise_id in (None, "review"):
            return PlannerRecommendation("review", None, None, None, None,
                                         "An earlier review item is due; its detailed proficiency is unknown.",
                                         "due", state.language, row.id)

    if state.focused_exercise_id is None and len(state.new_concepts) >= state.new_item_limit:
        return _final_check_or_empty(
            catalog_by_key, state, snapshots,
            "Today's new-item limit is reached. You can review a focused mode or stop.",
        )
    new = [item for item in catalog if _allowed(item, state)
           and item.key not in state.presented and item.key != state.last_key
           and item.concept not in state.new_concepts
           and (item.key not in snapshots or snapshots[item.key].last_attempt_at is None)]
    if not new:
        return _final_check_or_empty(
            catalog_by_key, state, snapshots,
            "There is no due or new work in this session. Choose a focused mode or finish.",
        )

    # Pacing makes room for vocabulary, forms, and a validated sentence without
    # allowing the larger vocabulary catalog to crowd out the other skills.
    preferred = ("vocabulary", "verb_form", "sentence_translation")[state.completed % 3]
    paced = [item for item in new if item.skill == preferred] or new
    item = choose(paced)
    if item not in paced:
        raise ValueError("Chooser returned an item outside the candidate pool")
    return _recommend(item, state, snapshots, "new",
                      "A new target fits today's small learning load.")


def _allowed(item: PlannerItem, state: SessionState) -> bool:
    return state.focused_exercise_id in (None, item.exercise_id)


def _relearn_candidate(
    catalog_by_key: Mapping[TargetKey, PlannerItem], state: SessionState, *, ignore_gap: bool,
) -> PlannerItem | None:
    """Return the longest-waiting target whose relearning gap has passed.

    The item just answered is never repeated back-to-back, even at the end of
    a session: its answer is still on screen, so the retry would be copying.
    """

    ready = [
        (eligible_at, key) for key, eligible_at in state.relearn_due.items()
        if key != state.last_key and key in catalog_by_key
        and _allowed(catalog_by_key[key], state)
        and (ignore_gap or state.completed >= eligible_at)
    ]
    return catalog_by_key[min(ready)[1]] if ready else None


def _final_check_or_empty(
    catalog_by_key: Mapping[TargetKey, PlannerItem], state: SessionState,
    snapshots: Mapping[TargetKey, ReadinessSnapshot], reason: str,
) -> PlannerRecommendation:
    item = _relearn_candidate(catalog_by_key, state, ignore_gap=True)
    if item is None:
        return _empty(state, reason)
    return _recommend(item, state, snapshots, "relearn",
                      "Final check before you finish: recall this once more from memory.")


def _repair_candidate(
    catalog: Sequence[PlannerItem],
    state: SessionState,
    choose: Callable[[Sequence[PlannerItem]], PlannerItem],
) -> tuple[PlannerItem, TargetKey] | None:
    for trouble in reversed(tuple(state.recent_trouble)):
        if trouble in state.repair_attempted:
            continue
        # An authored sentence gives the same target useful context. Otherwise
        # use the opposite vocabulary direction, if one is available.
        sentences = {
            sentence.id for sentence in guided_sentences(state.language)
            if trouble in sentence_target_keys(sentence)
        }
        alternatives = [item for item in catalog if _allowed(item, state)
                        and item.key not in state.presented and item.key != state.last_key
                        and ((item.skill == "sentence_translation" and item.item_id in sentences)
                             or (trouble[0] == "vocabulary" and item.skill == "vocabulary"
                                 and item.item_id == trouble[2] and item.key != trouble))]
        if alternatives:
            # Prefer context before another isolated card.
            contextual = [item for item in alternatives if item.skill == "sentence_translation"]
            pool = contextual or alternatives
            item = choose(pool)
            if item not in pool:
                raise ValueError("Chooser returned an item outside the repair pool")
            return item, trouble
    return None


def _recommend(
    item: PlannerItem, state: SessionState,
    snapshots: Mapping[TargetKey, ReadinessSnapshot], source: str, reason: str,
    queue_id: int | None = None,
    repair_target: TargetKey | None = None,
) -> PlannerRecommendation:
    support = None
    if item.skill == "sentence_translation":
        sentence = next(sentence for sentence in guided_sentences(state.language) if sentence.id == item.item_id)
        # A relearning return tests recall, so it starts without a scaffold
        # (Hint stays available) unless the learner chose a support level.
        override = state.support_override or (INDEPENDENT if source == "relearn" else None)
        support = recommend_sentence_support(
            sentence, snapshots, state.recent_trouble, override
        ).presentation_level
    return PlannerRecommendation(item.exercise_id, item.skill, item.direction, item.item_id,
                                 support, reason, source, state.language, queue_id, repair_target)


def _empty(state: SessionState, reason: str) -> PlannerRecommendation:
    return PlannerRecommendation(None, None, None, None, None, reason, "empty", state.language)
