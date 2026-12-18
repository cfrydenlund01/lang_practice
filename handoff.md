# Handoff: learning-format improvements

For a fresh Claude Code session continuing this work. Read this first, then the last two entries of `runbook.md`. Those entries list every change made so far, file by file.

## What this project is

`lang_practice` is a Tkinter desktop app for practising French and Italian. Run it with `python -m lang_practice`. Tests: `python -m pytest -q`; the baseline is **142 passed, 176 subtests passed**.

The pieces you will touch most:

- `planner.py`: chooses each item in a guided session. Pure Python, no Tk.
- `review_db.py`: SQLite storage. It keeps an append-only history of attempts and a separate review schedule.
- `answer_feedback.py`: diagnoses and compares answers. Pure Python.
- `gui.py`: every screen, about 3,200 lines.
- `languages/<lang>/`: content (words, verbs, sentences). The user asked us **not** to review the language modules yet.

## How the user works

- They asked for a review of whether the app's *format* is good for learning a language. They then approve one step at a time. **Do not start the next step until they ask for it.**
- The branch `basic_complete` has a large amount of the user's own **uncommitted** work. Never commit, stash, reset or revert. Leave git alone unless asked.
- Project convention: append a dated entry to `runbook.md` after each step. Cover scope, files changed, tests, decisions and known issues.

## The review's findings, and their status

The verdict: record-keeping and the planner are solid. What was weak is the learning loop itself: teaching, in-session repetition, and the learner's own output.

1. **Done: grading bug.** French/Italian answers were having English articles stripped (`il` was accepted for `il a`). Fixed with `normalize_answer(..., english=...)`.
2. **Done: in-session relearning.** Missed, revealed or helped items return as the same prompt after 3 other items (at most 3 times per session). There is a final check before the session ends. Constants: `RELEARN_GAP` and `RELEARN_MAX_RETURNS` in `planner.py`.
3. **Done: answer audio and feedback.** The target-language answer is spoken after each item, not counted as help, with a setting to turn it off. Wrong answers get a diagnosis (accents, typo, word order, form for another subject, and so on). Finished items show a marked comparison. Flashcards and Sentences now pause on the result, and Enter advances.
4. **Next: introduce new items before testing them.** At present a brand-new word is shown as a cold test ("Translate to French: apple"). The learner can only press Reveal, so it counts as a miss. Add an introduce step instead: word, audio, pronunciation and an example, then a recognition check soon after, then production later.
   - Where: `planner.recommend_next` (source `"new"`) and the item builder `LangPracticeApp._guided_item_for` in `gui.py`.
   - Decide how an introduction is recorded. It should not create a miss.
5. **Later: English → French sentence production.** Sentences only ever go French → English today. The levels Supported/Guided/Independent differ only in hint text. Supported gives the answer away: `sentence_readiness.support_scaffold` explains the target words.
   - Intended design (see `ideas.md`): fill-in-the-blank production. Supported = word bank or blanks for the targets only; Guided = one blank; Independent = type the whole sentence.
   - Sentences already list their targets (`target_vocabulary_ids`, `target_verb_form_ids`, `target_notes`), so grading and feedback can reuse them.
6. **Later: listening as a skill.** Add dictation (hear French, type French) and listening comprehension (hear French, give the English). Possibly a "say it aloud" step the learner rates themselves.
7. **Later: graded scheduling.** In `review_db._schedule`, any non-unaided result resets the item to level 0.
   - Proposed: unaided → next interval; helped → stay at the current interval; wrong → drop one or two steps.
   - Scaffolded sentences are always recorded as helped (`GuidedPracticeTab.load_next` marks a hint). So they never advance; for now the relearning step gives them one unscaffolded return.
   - A correct sentence should also credit its target words and forms, at a lower weight.

A content limit affects items 5 and 6: there are only 4 sentences per language marked up with their target words.

## Pitfalls already hit

- **Backslash escapes get mangled** when Python source is written through Bash heredocs in this environment: `\n` inside a string became a real newline twice. Edit source containing escapes with the Edit tool.
- Real-Tk tests share **one Tk interpreter**. A second interpreter intermittently fails on Windows. Add GUI tests to `tests/test_home_guided_gui.py` and use its module-scoped `app_factory` fixture. It isolates settings and the database and disables audio.
- To test audio, monkeypatch `gui_module.auto_play_enabled` and `gui_module._queue_tts_request`; see `_record_speech` in that test file. Never use real text-to-speech in tests: it needs the network.
- `test_guided_targeted_sentence_repair_keeps_support_and_focus` asserts which widget has keyboard focus. It can fail if another window takes OS focus during the run; rerun before treating it as a regression.
- Scripted checks and screenshots: put a pytest file in the scratchpad that does `from test_home_guided_gui import app_factory`. Run it with `--import-mode=importlib -o pythonpath=tests --rootdir=.`. Capture with `PIL.ImageGrab` (Pillow is installed).
- The rules for what counts as help are load-bearing for Progress, scheduling and relearning:
  - Hint, lesson, reveal, a shown sentence scaffold, or hearing the answer **before** an item is finished all mark support.
  - Once an item is finished, `PromptAttemptState.mark_support` does nothing.
- Some tests check the Conjugation screen's exact `"Correct: …"` and `"Answer: …"` text.
- Known existing limit: at the 760x520 minimum window size, long sentence prompts and translations are clipped (those labels don't wrap). This came before our changes.
