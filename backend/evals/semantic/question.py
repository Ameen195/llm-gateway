"""Decides whether two questions are the same one in different words.

Embeddings measure topic. To them "Can I evict my landlord?" and "Can my landlord evict me?" are
nearly identical. So before similarity is even considered, the questions must have the same wording:

    Every word counts, in the same order, and so do capitals and punctuation.

That is deliberately the default. Who does what to whom, "I" or "me", "did" or "should", "for" or
"by": small words and their order carry the meaning, and any list of the ones that matter would be
incomplete. Instead there is a list of the few differences that do not matter. A gap in that list
costs a normal model call. A gap in the other kind of list gives someone a wrong answer.

An exception belongs here only if swapping one form for the other always gives the same question, or
one that nobody would ask. Each has a test, with the nearest case that must not match.
"""

import re

MAX_LENGTH = 500

type Wording = tuple[str, ...]

_TOKEN = re.compile(
    r"\d+(?:st|nd|rd|th)\b"  # ordinals
    r"|\d+(?:[.,:]\d+)*"  # numbers and times
    r"|[^\W\d_]+(?:'[^\W\d_]+)*"  # words, with any apostrophes inside
    r"|\S"  # any other character by itself
)

# --- Not compared at all -------------------------------------------------------------------

# The answer depends on when it is asked, so an earlier one may be wrong now.
_TIME_WORDS = set(
    """
    today tonight tomorrow yesterday now nowadays currently current latest newest recent recently
    lately upcoming ongoing modern still yet already soon ago present presently moment weather
    forecast temperature news headline headlines score scores live trending
    """.split()
)
_TIME_PHRASES = re.compile(
    r"\b(?:this|last|next|past|coming|previous)\s+"
    r"(?:second|minute|hour|day|week|weekend|month|quarter|year|decade|century|season|election|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|spring|summer|autumn|fall|winter|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)\b"
    r"|\bso far\b|\bas of\b|\bup to date\b|\bthese days\b|\bto date\b"
    r"|\bwhat(?:'s| is) the (?:time|date|day)\b|\bwhat (?:time|date|day) is it\b"
    r"|\b(?:exchange rate|stock price|share price|interest rate)s?\b",
    re.IGNORECASE,
)

# Only used to recognise English, and to ignore the capital these words get at the start of a
# sentence. Any other word keeps it: "Turkey" and "turkey" are not the same.
_COMMON = set(
    """
    a an the this that these those there here it its i me my mine we us our you your he him his she
    her they them their
    am is are was were be been being do does did doing done have has had having
    can could will would shall should may might must
    and or but if then so as at by for of in on with without from to into than about between after
    before during not no never
    what which who whom whose when where why how
    please tell explain show describe give
    """.split()
)

# --- Differences that do not matter --------------------------------------------------------

_GREETINGS = {"hi", "hello", "hey"}

# One form for things that have several spellings. Each entry must be interchangeable everywhere.
# That is why "lb" and "pound" are not here (money), nor "c" and "celsius" (a language), nor
# "remove" and "delete" (a user removed from a group still exists).
_SAME = {
    word: group.split()[0]
    for group in (
        "a an",
        "km kilometer kilometre kilometers kilometres",
        "kg kilogram kilograms",
        "cm centimeter centimetre centimeters centimetres",
        "% percent",
        "buy purchase",
        "bought purchased",
        "buying purchasing",
        "car automobile",
        "cars automobiles",
        "maximum max",
        "minimum min",
        *(
            f"{value} {word}"
            for value, word in enumerate(
                """
                zero one two three four five six seven eight nine ten eleven twelve thirteen
                fourteen fifteen sixteen seventeen eighteen nineteen twenty
                """.split()
            )
        ),
        "1st first",
        "2nd second",
        "3rd third",
        "4th fourth",
        "5th fifth",
        "6th sixth",
        "7th seventh",
        "8th eighth",
        "9th ninth",
        "10th tenth",
    )
    for word in group.split()
}

_NOT = {
    "can't": ("can", "not"),
    "cannot": ("can", "not"),
    "won't": ("will", "not"),
    "shan't": ("shall", "not"),
}
# "'d" is missing because it can be "had" or "would".
_SHORTENED = {"m": "am", "re": "are", "ve": "have", "ll": "will"}

# After these, "'s" is short for "is". Elsewhere it may be "has": "Who's eaten?" is not "Who is
# eaten?".
_DETERMINERS = {"a", "an", "the", "my", "your", "our", "his", "her", "their", "this", "that"}

# "France's capital" is "the capital of France". True for a measurable property, but not in
# general: "Alice's photo" may show someone else.
_PROPERTIES = set(
    "capital population area currency flag height length depth weight size age diameter".split()
)

_QUESTION_WORDS = {"what", "which", "who", "whom", "whose", "when", "where", "why", "how"}

# "How do I look?" asks for an opinion, and "How can I look?" does not.
_NOT_A_TASK = set(
    "look feel know seem sound smell taste appear compare differ rank do be have like".split()
)


def comparable(question: str) -> Wording | None:
    """The wording to compare, or None if this question should not be matched with others."""
    text = question.replace("\u2019", "'").replace("\u2018", "'").strip()
    if not text or len(text) > MAX_LENGTH:
        return None
    tokens: list[str] = _TOKEN.findall(text)
    if any(token.lower().removesuffix("'s") in _TIME_WORDS for token in tokens):
        return None
    if _TIME_PHRASES.search(text) or not _is_english(tokens):
        return None
    words = _spell_out(_ignore_sentence_capitals(tokens))
    words = _standard_opening(_without_politeness(words))
    if not words:
        return None
    words = _which_to_what(_possessive_to_of(words))
    return tuple(_SAME.get(word, word) for word in words)


def _is_english(tokens: list[str]) -> bool:
    """The lists above are English. In another language they would not notice "today"."""
    words = [token.lower() for token in tokens if token[0].isalpha()]
    if any(ord(character) > 0x24F for word in words for character in word):
        return False
    known = sum(word in _COMMON or word.split("'")[0] in _COMMON or "n't" in word for word in words)
    return known > 0 and known * 5 >= len(words)


def _ignore_sentence_capitals(tokens: list[str]) -> list[str]:
    """Lower the capital of a common word that starts a sentence, and of "I"."""
    words = []
    at_start = True
    for token in tokens:
        lower = token.lower()
        plain = lower.split("'")[0]
        common = plain in _COMMON or plain in _GREETINGS or lower.endswith("n't")
        if plain == "i" or (at_start and common and not (token.isupper() and len(token) > 1)):
            token = lower
        words.append(token)
        at_start = words[-1] in (".", "?", "!", ":")
    return words


def _spell_out(words: list[str]) -> list[str]:
    """Write out contractions that can only mean one thing, and numbers without separators."""
    result: list[str] = []
    for index, word in enumerate(words):
        following = words[index + 1].lower() if index + 1 < len(words) else ""
        stem, _, ending = word.rpartition("'")
        if word in _NOT:
            result += _NOT[word]
        elif word.endswith("n't") and word[:-3] in _COMMON:
            result += [word[:-3], "not"]
        elif stem in _COMMON and ending in _SHORTENED:
            result += [stem, _SHORTENED[ending]]
        elif stem in _QUESTION_WORDS and ending == "s" and following in _DETERMINERS:
            result += [stem, "is"]
        elif re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", word):
            result.append(word.replace(",", ""))
        else:
            result.append(word)
    return result


def _without_politeness(words: list[str]) -> list[str]:
    """Drop "Hi," and "please" from the ends, and the question mark."""
    start, end = 0, len(words)
    while start < end and (words[start] in _GREETINGS or words[start] in ("please", ",", "!")):
        start += 1
    while end > start and words[end - 1] in ("?", ".", "!", "please", "thanks"):
        end -= 1
        if words[end] in ("please", "thanks") and end > start and words[end - 1] == ",":
            end -= 1
    return words[start:end]


def _standard_opening(words: list[str]) -> list[str]:
    """Different ways to start the same question."""
    # "Could you please tell me how ..." and "I want to know how ..." are "How ...". But not "Do
    # you know how to swim?", which asks about someone.
    text = " ".join(words[:8])
    asks = re.match(
        r"(?:(?:can|could|would|will) you (?:please )?)?(?:tell me|show me|explain(?: to me)?)"
        r" (?=(?:what|which|who|whom|whose|when|where|why|how)\b)"
        r"|i (?:want|would like) to know (?=(?:what|which|who|whom|whose|when|where|why|how)\b)",
        text,
    )
    if asks:
        words = words[len(asks.group().split()) :]

    # "Tell me the capital of ..." is "What is the capital of ...".
    if words[:3] == ["tell", "me", "the"] and words[4:5] == ["of"] and words[3] in _PROPERTIES:
        return ["what", "is", *words[2:]]

    for opening in (
        ["how", "can", "i"],
        ["how", "do", "i"],
        ["how", "to"],
        ["what", "is", "the", "way", "to"],
    ):
        size = len(opening)
        if words[:size] == opening and len(words) > size and words[size] not in _NOT_A_TASK:
            return ["how", "do", "i", *words[size:]]
    return words


def _possessive_to_of(words: list[str]) -> list[str]:
    result: list[str] = []
    for word in words:
        owner = result[-1].removesuffix("'s") if result else ""
        if word in _PROPERTIES and result and result[-1] != owner and owner[0].isupper():
            result[-1:] = ["the", word, "of", owner]
        else:
            result.append(word)
    return result


def _which_to_what(words: list[str]) -> list[str]:
    """Before a noun they ask the same. Alone they do not: "Which is it?", "What is it?"."""
    return [
        "what"
        if word == "which" and following[:1].isalpha() and following.lower() not in _COMMON
        else word
        for word, following in zip(words, [*words[1:], ""], strict=True)
    ]
