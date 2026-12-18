# lang_practice

Modular Python application that provides a GUI for practicing vocabulary,
sentences, pronunciation, and verb conjugations. Modules live under
`lang_practice/languages/` (the current build ships with French and Italian modules) and
you can switch between them from the Language menu; the app remembers the last
language you used.

## Features

* Home recommends a mix of due review, vocabulary, conjugation, and ready sentences.
* Guided Practice explains why each item was selected, offers sentence support, and ends with a recap.
* Focused vocabulary, flip-card, sentence, conjugation, and review tabs remain available at any time.
* Progress reports recent unaided first tries, helped attempts, due work, and troublesome targets.
* Settings persist the language, session goal, new-item limit, audio preference, and default sentence support.
* Tools → Doctor reports storage, database health, and optional audio availability without changing study history.

## Getting started

Install Python dependencies (standard library + optional audio helpers) and launch the GUI:

```bash
# From the repo root (this folder), run the package as a module:
python -m lang_practice

# Note (Windows/PowerShell): these path-based invocations will fail:
#   python -m .\lang_practice\
#   python .\lang_practice\
```

The app opens on Home. Choose **Continue learning** for the recommended mixed
session, or use a focused link or tab when you want a specific activity. A
wrong word or verb form can lead to a supported sentence and then a targeted
repair item. You can change sentence support, skip an item, open its lesson,
return Home, or end the guided session early. Closing the app or changing
languages records an entered unresolved answer once; an untouched prompt is
not counted.

**Open lesson** uses the same lesson content in guided and focused practice,
including older Review items. Word lessons include their meaning, part of
speech, gender when available, and pronunciation; verb-form lessons include
pronunciation of the infinitive and full answer, the conjugation method, and
present forms. Sentence lessons combine pronunciation and authored sentence
help. Hint remains a clue. Typed practice answers and flip-card ratings record
lesson use as help.

French and Italian progress stay separate. Use **Language** to switch modules,
**View → Progress** for durable results, **Settings** for pacing and support,
and **Tools → Doctor** for read-only diagnostics. Enter and keypad Enter check
answers on practice tabs. Tab and Shift+Tab move through controls; arrow keys
move among the visible action buttons. Long screens scroll at the minimum
window size.

## Study data, backups, and recovery

Study data is stored inside this checkout:

- `cache/review.sqlite3` contains the review schedule, sessions, and append-only attempt history.
- `cache/settings.json` contains preferences and the last selected language.
- `cache/tts/` contains replaceable audio files.

To make a backup, close the app and copy `review.sqlite3`, `settings.json`, and
any `review.sqlite3-wal` or `review.sqlite3-shm` files that are present. Keeping
the matching SQLite files together avoids losing recently committed attempts.
The audio cache does not need to be backed up.

Older supported databases are migrated in place without fabricating or
discarding attempt history. If the database is corrupt, unreadable, or from a
newer app version, startup shows a recovery screen instead of replacing it.
Open Doctor there for a read-only report. Preserve the current database and
matching WAL/SHM files first; then install a compatible newer app or restore a
known-good backup. Do not delete the current file merely to make the app start.

## Text-to-speech (gTTS) support

Audio playback uses [gTTS](https://pypi.org/project/gTTS/) (Google Translate TTS) and
[`playsound`](https://pypi.org/project/playsound/). Install them to enable the “Listen”
buttons:

```bash
pip install gtts playsound==1.2.2
```

Notes:

- gTTS requires an active internet connection.
- Audio files are cached in `cache/tts/` so repeated sentences reuse the same MP3.
- If playback fails, ensure speakers are available and `playsound` is correctly installed.
- The Listen buttons now show a small progress indicator under them so you can confirm when audio is being requested/received.
- The TTS client logs when audio is requested or reused from cache; run with logging enabled to see those signals.
- Set `LANG_PRACTICE_TTS_ENABLED=0` (or the legacy `FRENCH_TTS_ENABLED=0`) in the environment to disable TTS. Listen controls remain visible but disabled.
- The most recent `playsound` release (1.3.0) can fail to build on Windows/Python 3.12; version `1.2.2` is known to work reliably.

## Vocabulary data

Core vocabulary lives inside each module's `data.py` file:

- French: `lang_practice/languages/french/data.py`
- Italian: `lang_practice/languages/italian/data.py`

Update the language module files or sentence generator when adding new vocab or categories.
