"""Decides whether two questions could share an answer, beyond having similar embeddings.

Embeddings measure topic. "Can I take ibuprofen with alcohol?" and "Can I take ibuprofen without
alcohol?" are almost identical to them. So the parts that change an answer are taken out of each
question and must match exactly: numbers, dates, names, units, negation, opposites, the kind of
question, and in general every word that is not on a short list of filler words.

Being strict costs some hits. That is the right trade: a miss costs a normal model call, but a wrong
hit gives someone a wrong answer. If anything is unclear, `comparable` returns None and the
semantic cache is not used at all.
"""

import re
from dataclasses import dataclass

MAX_LENGTH = 500

_TOKEN = re.compile(
    r"\d+(?:st|nd|rd|th)\b"  # ordinals
    r"|\d+(?:[.,:]\d+)*"  # numbers and times
    r"|[a-z]+(?:'[a-z]+)?"  # words
    r"|[%$€£¥°+*/=<>^&#@~|\\-]",  # symbols
    re.IGNORECASE,
)

# The answer depends on when it is asked, so an earlier one may be wrong now.
_TIME_WORDS = set(
    """
    today todays tonight tomorrow yesterday now nowadays currently current latest newest
    recent recently lately upcoming ongoing modern still yet already soon ago present
    presently moment weather forecast temperature news headline headlines score scores live
    trending
    """.split()
)
_TIME_PHRASES = re.compile(
    r"\b(?:this|last|next|past|coming|previous)\s+"
    r"(?:second|minute|hour|day|week|weekend|month|quarter|year|decade|century|season|election|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|spring|summer|autumn|fall|winter|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)\b"
    r"|\bso far\b|\bas of\b|\bup to date\b|\bwhat time is it\b|\bthese days\b|\bto date\b"
    r"|\b(?:exchange rate|stock price|share price|interest rate)s?\b",
    re.IGNORECASE,
)

# Words that can be swapped or left out without changing what is being asked. Everything else
# counts as meaningful, so a word missing from this list can only cause a miss.
_FILLER = set(
    """
    a an the this that these those there here it its itself i me my mine we us our ours
    one's am is are was were be been being do does did doing done have has had having can
    could will would shall should might and or but if then so as at by for of in on with
    about to regarding concerning what which whats how hows please kindly just simply really
    actually basically exactly tell explain describe show give say know understand learn
    help find make makes making made get gets getting got use uses using used want wanted
    like go going goes work works working happen happens happened way ways method approach
    thing things kind kinds type types sort sorts define defined definition mean means
    meaning meant refer refers called term some any also too very much many well quick
    quickly short brief briefly simple easy easily question answer information info details
    detail idea hi hello hey thanks thank ok okay
    """.split()
)

_NEGATIONS = {
    "not": "not", "no": "not", "non": "not", "never": "never", "none": "none", "nobody": "none",
    "nothing": "none", "neither": "neither", "nor": "neither", "without": "without",
    "lack": "without", "lacking": "without", "except": "except", "excluding": "except",
    "besides": "except", "unless": "unless", "instead": "instead", "rather": "instead",
}  # fmt: skip

# Different words for the same thing. Only true synonyms belong here. Opposites need no list of
# their own: "before" and "after" are both meaningful words, and they are not equal.
_SAME = {
    word: group.split()[0]
    for group in (
        "big large huge",
        "biggest largest greatest",
        "bigger larger greater",
        "small little tiny",
        "smallest littlest tiniest",
        "smaller littler",
        "start begin commence starts begins started began starting beginning",
        "stop end finish stops ends ended stopped finished ending",
        "buy purchase buys purchases bought purchased buying purchasing",
        "fix repair fixes repairs fixed repaired fixing repairing",
        "car automobile cars automobiles",
        "movie film movies films",
        "doctor physician doctors physicians",
        "kid child kids children",
        "phone telephone smartphone phones telephones smartphones",
        "photo picture photograph photos pictures photographs",
        "job occupation jobs occupations",
        "km kilometer kilometre kilometers kilometres kms",
        "kg kilogram kilo kilograms kilos kgs",
        "lb pound lbs pounds",
        "cm centimeter centimetre centimeters centimetres",
        "mi mile miles",
        "fahrenheit f",
        "celsius c centigrade",
        "percent % percentage",
        "must required require requires mandatory necessary need needs needed obligatory",
        "allowed permitted permissible may",
        "more additional extra",
        "maximum max",
        "minimum min",
        "reason cause reasons causes why",
        "usa us america",
        "uk britain",
        "delete remove erase deletes removes deleted removed deleting removing",
        "create build construct creates builds created built creating building",
        "error bug errors bugs",
        "create new",
    )
    for word in group.split()
}

_NUMBERS = {
    word: str(value)
    for value, word in enumerate(
        """
        zero one two three four five six seven eight nine ten eleven twelve thirteen
        fourteen fifteen sixteen seventeen eighteen nineteen twenty
        """.split()
    )
} | {
    "thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80",
    "ninety": "90", "hundred": "100", "thousand": "1000", "million": "1000000",
    "billion": "1000000000", "dozen": "12", "half": "0.5", "once": "1x", "twice": "2x",
    "first": "1st", "second": "2nd", "third": "3rd", "fourth": "4th", "fifth": "5th",
    "sixth": "6th", "seventh": "7th", "eighth": "8th", "ninth": "9th", "tenth": "10th",
}  # fmt: skip

_DATES = {
    name: name[:3]
    for name in """
    january february march april june july august september october november december monday
    tuesday wednesday thursday friday saturday sunday
    """.split()
}

# After these, "on", "off", "in", "out", "up" and "down" carry the meaning.
_SWITCHES = {"turn", "turned", "turning", "switch", "switching", "log", "logging", "sign",
             "signing", "opt", "check", "scale", "zoom", "plug", "power"}  # fmt: skip

# These compare or relate two things, so swapping the two changes the answer.
_DIRECTIONS = {"from", "than", "versus", "vs", "into", "against", "minus", "divided", "per", "over",
               "under", "between"}  # fmt: skip


@dataclass(frozen=True)
class Facts:
    """What must be equal for two questions to share an answer."""

    words: tuple[str, ...]  # sorted, so that rephrasing is allowed
    in_order: tuple[str, ...]
    order_matters: bool

    def same_as(self, other: Facts) -> bool:
        if self.words != other.words:
            return False
        ordered = self.order_matters or other.order_matters
        return not ordered or self.in_order == other.in_order


def comparable(question: str) -> Facts | None:
    """The facts in a question, or None if comparing it would not be safe."""
    text = question.replace("\u2019", "'").strip()  # curly apostrophes
    if not text or len(text) > MAX_LENGTH:
        return None
    if _TIME_PHRASES.search(text) or not _is_plain_english(text):
        return None
    tokens = [(match.group(), match.start()) for match in _TOKEN.finditer(text)]
    if any(token.lower().removesuffix("'s") in _TIME_WORDS for token, _ in tokens):
        return None

    facts: list[str] = []
    names_and_numbers = 0
    directional = False
    previous = ""
    for index, (token, start) in enumerate(tokens):
        word = token.lower()
        following = tokens[index + 1][0].lower() if index + 1 < len(tokens) else ""
        fact = _fact(word, previous, following)
        if word == "-" and _joins_words(text, start):
            fact = None  # A hyphen, not a minus.
        # "Oslo to Rome" relates two things. "How to bake" does not.
        if word in _DIRECTIONS or (
            word == "to" and _is_specific(previous) and _is_specific(_skip_article(tokens, index))
        ):
            directional = True
        if fact is not None:
            facts.append(fact)
            is_name = token[0].isupper() and not _starts_sentence(text, start) and word != "i"
            names_and_numbers += is_name or fact[0].isdigit()
        previous = word

    kind = _kind_of_question([token.lower() for token, _ in tokens])
    if not facts:
        return None  # "What is it?" means nothing without the conversation around it.
    words = sorted({*facts, f"?{kind}"}) + sorted(
        fact for fact in facts if fact[0].isdigit() or fact in _NEGATIONS.values()
    )
    never_capitalised = text == text.lower()
    return Facts(
        words=tuple(words),
        in_order=tuple(facts),
        # Without capitals names cannot be recognised, so any two words might be names.
        order_matters=directional
        or names_and_numbers >= 2
        or (never_capitalised and len(facts) > 1),
    )


def _fact(word: str, previous: str, following: str) -> str | None:
    """The part of the meaning this word carries, in a standard form. None for filler."""
    if word.endswith("n't") or word in (
        "cannot",
        "cant",
        "dont",
        "doesnt",
        "isnt",
        "wont",
        "didnt",
    ):
        return "not"
    word = word.removesuffix("'s").replace("'", "")
    if word[0].isdigit():
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", word):
            word = word.replace(",", "")
        return word
    if word in _NEGATIONS:
        return _NEGATIONS[word]
    if word in _NUMBERS:
        return _NUMBERS[word]
    if word in _DATES:
        return _DATES[word]
    if word in ("on", "in", "up", "down", "off", "out") and previous in _SWITCHES:
        return word
    if word in ("have", "has", "had") and following == "to":
        return "must"
    if word in _SAME:
        return _SAME[word]
    return None if word in _FILLER else _stem(word)


def _stem(word: str) -> str:
    """Drop the common endings, so that singular and plural, or bake and baking, are equal."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[: -len(ending)]
            if word[-1] == word[-2] and word[-1] not in "aeiousl":
                word = word[:-1]
            return word.removesuffix("e")
    if len(word) > 4 and word.endswith(("ses", "xes", "zes", "ches", "shes")):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    return word.removesuffix("e") if len(word) > 3 else word


def _is_specific(word: str) -> bool:
    return bool(word) and _fact(word, "", "") is not None


def _skip_article(tokens: list[tuple[str, int]], index: int) -> str:
    """The word after position `index`, looking past "the" or "a"."""
    rest = [token.lower() for token, _ in tokens[index + 1 : index + 3]]
    return next((word for word in rest if word not in ("the", "a", "an")), "")


def _kind_of_question(words: list[str]) -> str:
    """Where, when and who need different answers even about the same thing."""
    for index, word in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else ""
        if word in ("who", "whom", "whose", "when", "where", "why"):
            return word
        if word == "how" and following in (
            "many", "much", "long", "far", "old", "often", "tall", "high", "deep", "fast", "heavy",
            "wide", "big", "large", "late", "early", "soon", "hot", "cold",
        ):  # fmt: skip
            return f"how {following}"
        if word in ("what", "which") and following in ("year", "date", "day", "time", "month"):
            return following
    if "reason" in words and "what" in words:
        return "why"
    return "other"


def _starts_sentence(text: str, start: int) -> bool:
    before = text[:start].rstrip(" \"'([{\t\n")
    return not before or before[-1] in ".!?:;\n"


def _joins_words(text: str, position: int) -> bool:
    before, after = text[position - 1 : position], text[position + 1 : position + 2]
    return before.isalpha() and after.isalpha()


def _is_plain_english(text: str) -> bool:
    """The word lists are English, so they protect nothing in another language."""
    letters = [character for character in text if character.isalpha()]
    if not letters or any(ord(character) > 0x24F for character in letters):
        return False
    words = re.findall(r"[^\W\d_]+(?:'[a-z]+)?", text.lower())
    known = sum(
        word in _FILLER or word in _QUESTION_WORDS or word.endswith(("n't", "'s")) for word in words
    )
    return known * 5 >= len(words)


_QUESTION_WORDS = {"who", "whom", "whose", "when", "where", "why", "from", "not", "than", "into",
                   "between", "must", "need", "best", "difference"}  # fmt: skip
