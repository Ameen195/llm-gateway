"""The rules that stop the semantic cache from giving someone the answer to another question.

None of these questions are in the labelled set in evals/semantic, which measures the rules.
"""

import itertools

import pytest

from app.services.question import MAX_LENGTH, comparable


def same_question(first: str, second: str) -> bool:
    a, b = comparable(first), comparable(second)
    assert a is not None, first
    assert b is not None, second
    return a == b


# Found in review. Each has the same words as its partner, or nearly, and a different answer.
@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Can my landlord evict me?", "Can I evict my landlord?"),
        ("Can I sue my employer?", "Could my employer sue me?"),
        ("Who does Alice manage?", "Who manages Alice?"),
        ("Does the dog bite the man?", "Does the man bite the dog?"),
        ("What should I eat?", "What did I eat?"),
        ("Was he born in the city?", "Will he be born in the city?"),
        ("How do I pay for parking?", "How do I pay by parking?"),
        ("Can I use this in the US?", "Can I use this in us?"),
    ],
)
def test_pairs_found_in_review(first: str, second: str) -> None:
    assert not same_question(first, second)


# --- Every word counts, in order -----------------------------------------------------------

PLAIN_QUESTIONS = [
    "Can my landlord evict me?",
    "Who does Alice manage?",
    "Does the dog bite the man?",
    "What should I eat before the race?",
    "Was he born in the city?",
    "How do I pay for parking with coins?",
    "Did the teacher call my mother?",
    "Why do some birds not fly?",
    "When will she send them to us?",
    "Is a whale bigger than a bus?",
    "Where did you put his keys?",
    "Should we sell the house to our son?",
    "What happens if I mix bleach with vinegar?",
    "How many eggs does a hen lay in 30 days?",
    "Which train goes from Oslo to Bergen?",
]

SMALL_WORDS = """
not never only i me my you your he him she her we us our they them the a
do did does will would should could must may might is was are were has had
for by from to with without in on of at into over under before after two 3 Alice
""".split()


@pytest.mark.parametrize("question", PLAIN_QUESTIONS)
def test_any_change_to_any_word_makes_it_another_question(question: str) -> None:
    """Remove, swap, replace or add a word anywhere. None of the exceptions apply to these."""
    words = question.removesuffix("?").split()
    original = comparable(question)
    assert original is not None

    changed = [words[:i] + words[i + 1 :] for i in range(len(words))]
    for i, j in itertools.combinations(range(len(words)), 2):
        swapped = [*words]
        swapped[i], swapped[j] = swapped[j], swapped[i]
        changed.append(swapped)
    for i, small in itertools.product(range(len(words) + 1), SMALL_WORDS):
        changed.append([*words[:i], small, *words[i:]])
        changed.append([*words[:i], small, *words[i + 1 :]])

    tried = 0
    for other in changed:
        if [word.lower() for word in other] == [word.lower() for word in words]:
            continue
        tried += 1
        assert comparable(" ".join(other) + "?") != original, " ".join(other)
    assert tried > 500


# --- General causes, each with several examples ----------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        # who does what to whom
        ("Does Google own YouTube?", "Does YouTube own Google?"),
        ("does google own youtube?", "does youtube own google?"),
        ("Do wolves hunt bears?", "Do bears hunt wolves?"),
        ("Who called Bob?", "Who did Bob call?"),
        ("Should a nurse tell the doctor?", "Should the doctor tell a nurse?"),
        ("Is an apple heavier than a pear?", "Is a pear heavier than an apple?"),
        # I, me, my and others
        ("Does she owe me money?", "Do I owe her money?"),
        ("What is my name?", "What is your name?"),
        ("Can he see us?", "Can he see them?"),
        ("Is this my fault?", "Is this our fault?"),
        # tense and modal verbs
        ("What do I owe?", "What did I owe?"),
        ("Who manages the team?", "Who managed the team?"),
        ("Must I sign it?", "May I sign it?"),
        ("Where is the king buried?", "Where will the king be buried?"),
        ("Has it been fixed?", "Can it be fixed?"),
        ("Why should I vote?", "Why did I vote?"),
        ("How should I ask her?", "How did I ask her?"),
        # prepositions and other small words
        ("How do I get into the car?", "How do I get out of the car?"),
        ("Can I walk to the station?", "Can I walk from the station?"),
        ("Who is it by?", "Who is it for?"),
        ("Is it under the bed?", "Is it on the bed?"),
        ("What is the matter?", "What is matter?"),
        ("Do a few people agree?", "Do few people agree?"),
        ("Who has only one son?", "Who only has one son?"),
        # negation, also at a distance
        ("Which foods contain gluten?", "Which foods don't contain gluten?"),
        ("Can I bake bread with yeast?", "Can I bake bread without yeast?"),
        ("Is it a smoking room?", "Is it a non-smoking room?"),
        ("Why do cats not swim?", "Why do cats swim?"),
        # numbers, dates and units
        ("What is 15% of 200?", "What is 15% of 300?"),
        ("What is 1.5 times 2?", "What is 15 times 2?"),
        ("What happened in March 1912?", "What happened in April 1912?"),
        ("How far is 5 km?", "How far is 5 miles?"),
        ("Is $5 a lot?", "Is €5 a lot?"),
        ("What is 6 + 3?", "What is 6 - 3?"),
        # names, opposites, and other words
        ("What is the capital of Norway?", "What is the capital of Sweden?"),
        ("What is the highest mountain?", "What is the lowest mountain?"),
        ("How do I make beer?", "How do I use beer?"),
        ("How do I clean glass?", "How do I clean glasses?"),
        ("What is a question mark?", "What is a mark?"),
        # capitals and punctuation
        ("Is it Polish?", "Is it polish?"),
        ("Who is IT for?", "Who is it for?"),
        ("What does WHO do?", "What does who do?"),
        ("Is it in Turkey?", "Is it in turkey?"),
        ("Should we eat, Grandma?", "Should we eat Grandma?"),
        ("What is C++?", "What is C?"),
    ],
)
def test_small_differences_that_change_the_answer(first: str, second: str) -> None:
    assert not same_question(first, second)


# --- The exceptions, each with the nearest case that must not match --------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        # punctuation at the end, politeness, and the capital of the first word
        ("What is the capital of Norway?", "what is the capital of Norway"),
        ("What is the capital of Norway?", "Hi, what is the capital of Norway, please?"),
        ("How do I boil an egg?", "Please, how do i boil an egg"),
        # contractions
        ("What is the capital of Norway?", "What's the capital of Norway?"),
        ("Why do cats not swim if they can't float?", "Why do cats not swim if they cannot float?"),
        ("What if I don't sign?", "What if I do not sign?"),
        ("What if I\u2019m late?", "What if I am late?"),
        # spelling of numbers and units
        ("How many bones are in 2 hands?", "How many bones are in two hands?"),
        ("Who was the 3rd king?", "Who was the third king?"),
        ("Is 1,000 km far?", "Is 1000 kilometres far?"),
        ("What is 5% of 80?", "What is 5 percent of 80?"),
        # exact synonyms
        ("Where can I buy a car?", "Where can I purchase an automobile?"),
        # openings
        ("How do I boil an egg?", "How can I boil an egg?"),
        ("How do I boil an egg?", "How to boil an egg"),
        ("How do I boil an egg?", "What's the way to boil an egg?"),
        ("Why is the sky blue?", "Can you tell me why is the sky blue?"),
        ("How do I boil an egg?", "Could you please explain how to boil an egg?"),
        ("How do I boil an egg?", "I want to know how to boil an egg."),
        ("What is the capital of Norway?", "Tell me the capital of Norway, please."),
        # possessives of a property
        ("What is the capital of Norway?", "What is Norway's capital?"),
        ("How is the height of Everest measured?", "How is Everest's height measured?"),
        # "which" before a noun
        ("Which foods contain iron?", "What foods contain iron?"),
    ],
)
def test_the_same_question_in_other_words(first: str, second: str) -> None:
    assert same_question(first, second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Who should I please?", "Who should I call?"),
        ("Who's eaten?", "Who is eaten?"),  # has, or is
        ("What if I'd signed?", "What if I would signed?"),
        ("Is it 5 pounds?", "Is it 5 lbs?"),  # money, or weight
        ("How do I learn C?", "How do I learn Celsius?"),
        ("How do I remove a user?", "How do I delete a user?"),
        ("How do I look?", "How can I look?"),
        ("How do I feel?", "How to feel?"),
        ("How should I boil an egg?", "How do I boil an egg?"),
        ("How do you boil an egg?", "How do I boil an egg?"),
        ("Do you know how to swim?", "How to swim?"),
        ("Can you explain who does Alice manage?", "Who manages Alice?"),
        ("Tell me the truth of it", "What is the truth of it?"),
        ("Is this Alice's photo?", "Is this the photo of Alice?"),
        ("What is Norway's capital?", "What is Sweden's capital?"),
        ("Which is it?", "What is it?"),
        ("Is it a 1st edition?", "Is it a 2nd edition?"),
    ],
)
def test_where_the_exceptions_stop(first: str, second: str) -> None:
    assert not same_question(first, second)


# --- Not compared at all -------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "What happened today?",
        "What is today's date?",
        "Who is the current president of France?",
        "What is the latest version of Python?",
        "What are the newest phones?",
        "Is the museum open now?",
        "What films came out last week?",
        "Who won the election this year?",
        "Is it still raining?",
        "What's the weather in Oslo?",
        "What is the exchange rate of the euro?",
        "How many people have signed up so far?",
        "What time is it?",
        "What is the time?",
        "What's the date?",
    ],
)
def test_questions_that_depend_on_the_time_are_skipped(question: str) -> None:
    assert comparable(question) is None


@pytest.mark.parametrize(
    "question",
    [
        "",
        "   ",
        "?!",
        "please",
        "x" * (MAX_LENGTH + 1),
        "¿Cuál es la capital de Noruega?",
        "Wie heißt die Hauptstadt von Norwegen?",
        "ノルウェーの首都はどこですか",
        "Какая столица Норвегии?",
        "नॉर्वे की राजधानी क्या है?",
    ],
)
def test_questions_that_cannot_be_compared_are_skipped(question: str) -> None:
    assert comparable(question) is None
