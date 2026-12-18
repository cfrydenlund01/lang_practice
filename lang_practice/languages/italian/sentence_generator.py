"""Template-based Italian sentence generator built from the core vocabulary."""

from __future__ import annotations

from random import choice
from typing import Callable, Sequence

from ...models import ConjugationComplement, Sentence, VocabularyItem, random_sentence_id
from .data import LANGUAGE_KEY

VOWEL_STARTS = (
    "a",
    "e",
    "i",
    "o",
    "u",
    "\u00e0",
    "\u00e8",
    "\u00e9",
    "\u00ec",
    "\u00f2",
    "\u00f3",
    "\u00f9",
)


def _starts_with_vowel(word: str) -> bool:
    return word.lower().startswith(tuple(VOWEL_STARTS))


def _format_article(article: str, word: str) -> str:
    if article.endswith("'"):
        return f"{article}{word}"
    return f"{article} {word}"


def _uses_lo_article(word: str) -> bool:
    """Return whether a masculine singular noun takes ``lo``/``uno``."""

    normalized = word.lower()
    return normalized.startswith(("z", "gn", "ps", "pn", "x", "y")) or (
        normalized.startswith("s") and len(normalized) > 1 and normalized[1] not in VOWEL_STARTS
    )


def _definite_article_it(gender: str | None, word: str) -> str:
    if _starts_with_vowel(word):
        return "l'"
    if gender == "m" and _uses_lo_article(word):
        return "lo"
    if gender == "f":
        return "la"
    return "il"


def _indefinite_article_it(gender: str | None, word: str) -> str:
    if gender == "f":
        return "un'" if _starts_with_vowel(word) else "una"
    if _uses_lo_article(word):
        return "uno"
    return "un"


_CONTRACTED_ARTICLES = {
    "a": {"il": "al", "lo": "allo", "la": "alla", "l'": "all'"},
    "da": {"il": "dal", "lo": "dallo", "la": "dalla", "l'": "dall'"},
    "di": {"il": "del", "lo": "dello", "la": "della", "l'": "dell'"},
    "in": {"il": "nel", "lo": "nello", "la": "nella", "l'": "nell'"},
}


def _definite_noun(noun: VocabularyItem, preposition: str = "") -> str:
    article = _definite_article_it(noun.gender, noun.french)
    if preposition:
        article = _CONTRACTED_ARTICLES[preposition][article]
    return _format_article(article, noun.french)


def _english_indef_article(word: str) -> str:
    return "an" if word.lower().startswith(("a", "e", "i", "o", "u")) else "a"


def _choose_noun(category: str | None = None):
    from ...data import vocabulary_items

    pool = vocabulary_items(part_of_speech="noun", category=category, language=LANGUAGE_KEY)
    if not pool:
        pool = vocabulary_items(part_of_speech="noun", language=LANGUAGE_KEY)
    return choice(pool)


def _sentence_io_vedo(category: str | None = None) -> Sentence:
    noun = _choose_noun(category)
    italian = f"Vedo {_definite_noun(noun)}."
    english = f"I see the {noun.english}."
    return Sentence(random_sentence_id("see"), italian, english, ("sentence_practice", "generated"), LANGUAGE_KEY)


def _sentence_noi_abbiamo(category: str | None = None) -> Sentence:
    noun = _choose_noun(category)
    article_it = _indefinite_article_it(noun.gender, noun.french)
    article_en = _english_indef_article(noun.english)
    italian = f"Noi abbiamo {_format_article(article_it, noun.french)}."
    english = f"We have {article_en} {noun.english}."
    return Sentence(random_sentence_id("have"), italian, english, ("sentence_practice", "generated"), LANGUAGE_KEY)


def _sentence_c_e(category: str | None = None) -> Sentence:
    noun = _choose_noun(category)
    article_it = _indefinite_article_it(noun.gender, noun.french)
    article_en = _english_indef_article(noun.english)
    italian = f"C'\u00e8 {_format_article(article_it, noun.french)} qui."
    english = f"There is {article_en} {noun.english} here."
    return Sentence(
        random_sentence_id("there_is"),
        italian,
        english,
        ("sentence_practice", "generated"),
        LANGUAGE_KEY,
    )


def _sentence_animale_casa(_: str | None = None) -> Sentence:
    animal = _choose_noun("animals")
    home = _choose_noun("home")
    italian = (
        f"{_format_article(_definite_article_it(animal.gender, animal.french), animal.french)} "
        f"\u00e8 vicino a {_format_article(_definite_article_it(home.gender, home.french), home.french)}."
    )
    english = f"The {animal.english} is near the {home.english}."
    return Sentence(random_sentence_id("animal_home"), italian, english, ("sentence_practice", "generated"), LANGUAGE_KEY)


def _sentence_cibo_casa(category: str | None = None) -> Sentence:
    food = _choose_noun(category or "food")
    place = _choose_noun("home")
    italian = (
        f"{_format_article(_definite_article_it(food.gender, food.french), food.french)} "
        f"\u00e8 in {_format_article(_definite_article_it(place.gender, place.french), place.french)}."
    )
    english = f"The {food.english} is in the {place.english}."
    return Sentence(random_sentence_id("food_home"), italian, english, ("sentence_practice", "generated"), LANGUAGE_KEY)


def _sentence_mi_piace(category: str | None = None) -> Sentence:
    noun = _choose_noun(category)
    italian = f"Mi piace {_definite_noun(noun)}."
    english = f"I like the {noun.english}."
    return Sentence(random_sentence_id("like"), italian, english, ("sentence_practice", "generated"), LANGUAGE_KEY)


_LOCATIONS = {
    "casa", "appartamento", "stanza", "cucina", "bagno", "stazione", "aeroporto",
    "albergo", "piazza", "museo", "farmacia", "ospedale", "scuola", "ufficio",
}
_MEALS = {"colazione", "pranzo", "cena"}
_FARE_TRANSLATIONS = {
    "colazione": ("have", "breakfast"),
    "pranzo": ("have", "lunch"),
    "cena": ("have", "dinner"),
    "conto": ("prepare", "the bill"),
    "lavoro": ("do", "the work"),
    "prenotazione": ("make", "the reservation"),
    "riunione": ("hold", "the meeting"),
}
_MODAL_TRANSLATIONS = {"potere": ("can", ""), "volere": ("want", "to "), "dovere": ("must", "")}
_INFINITIVE_COMPLEMENTS = {"parlare", "mangiare", "bere", "andare", "venire"}

# Some verbs can take any noun. Others need a place, a drink, or another specific complement.
_NOUN_COMPLEMENTS = {
    "parlare": ("di", "speak", "about the", None),
    "mangiare": ("", "eat", "the", {"pane", "formaggio", "mela", "pesce"}),
    "dormire": ("in", "sleep", "in the", _LOCATIONS),
    "capire": ("", "understand", "the", {"lingua", "persona", "amico", "amica", "insegnante", "bambino", "bambina"}),
    "avere": ("", "have", "the", None),
    "essere": ("in", "be", "in the", _LOCATIONS),
    "andare": ("a", "go", "to the", _LOCATIONS),
    "venire": ("da", "come", "from the", _LOCATIONS),
    "prendere": ("", "take", "the", {"treno", "biglietto", "valigia", "mappa", "chiave", "libro", "caffe", "te"}),
    "bere": ("", "drink", "the", {"acqua", "vino", "caffe", "te"}),
    "uscire": ("da", "leave", "the", _LOCATIONS),
    "sapere": ("", "know", "the", {"ora", "strada", "lingua"}),
    "studiare": ("", "study", "the", {"lingua", "mappa", "libro"}),
}
_CONTEXTUAL_NOUNS = {("sapere", "ora"): "time", ("sapere", "strada"): "way"}


def conjugation_complements(verb_id: str, words: Sequence[VocabularyItem]) -> list[ConjugationComplement]:
    if verb_id in _MODAL_TRANSLATIONS:
        verb, prefix = _MODAL_TRANSLATIONS[verb_id]
        return [
            ConjugationComplement(word.french, verb, prefix + word.english.removeprefix("to "))
            for word in words if word.id in _INFINITIVE_COMPLEMENTS
        ]
    if verb_id == "fare":
        return [
            ConjugationComplement(
                word.french if word.id in _MEALS else _definite_noun(word),
                *_FARE_TRANSLATIONS[word.id],
            )
            for word in words if word.id in _FARE_TRANSLATIONS
        ]
    if verb_id not in _NOUN_COMPLEMENTS:
        return []
    preposition, verb, english_prefix, allowed_ids = _NOUN_COMPLEMENTS[verb_id]
    return [
        ConjugationComplement(
            _definite_noun(word, preposition),
            verb,
            f"{english_prefix} {_CONTEXTUAL_NOUNS.get((verb_id, word.id), word.english)}",
        )
        for word in words
        if word.part_of_speech == "noun" and (allowed_ids is None or word.id in allowed_ids)
    ]


TemplateBuilder = Callable[[str | None], Sentence]

TEMPLATES: Sequence[TemplateBuilder] = (
    _sentence_io_vedo,
    _sentence_noi_abbiamo,
    _sentence_c_e,
    _sentence_animale_casa,
    _sentence_cibo_casa,
    _sentence_mi_piace,
)


def generate_sentence(category: str | None = None) -> Sentence:
    """Generate a new practice sentence using vocabulary-driven templates."""

    from .data import SENTENCES

    generatable_categories = {None, "all", "food", "home", "animals", "people", "travel", "city", "learning", "work"}
    if category not in generatable_categories:
        matching_sentences = [sentence for sentence in SENTENCES if category in sentence.tags]
        if matching_sentences:
            return choice(matching_sentences)

    templates = list(TEMPLATES)
    if category not in {None, "all", "animals", "home"}:
        templates.remove(_sentence_animale_casa)
    if category not in {None, "all", "food", "home"}:
        templates.remove(_sentence_cibo_casa)
    builder = choice(templates)
    return builder(category)
