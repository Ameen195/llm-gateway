"""The rules that stop the semantic cache from giving someone else's answer."""

import pytest

from app.services.question import MAX_LENGTH, comparable


def share_an_answer(first: str, second: str) -> bool:
    a, b = comparable(first), comparable(second)
    assert a is not None, first
    assert b is not None, second
    assert a.same_as(b) == b.same_as(a)
    return a.same_as(b)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("What is the capital of Norway?", "what's the capital of norway"),
        ("What is the capital of Norway?", "Tell me the capital of Norway, please."),
        ("How do I boil an egg?", "How can I boil an egg?"),
        ("How do I boil an egg?", "What is the way to boil eggs?"),
        ("Why is the sky blue?", "What is the reason the sky is blue?"),
        ("How many bones are in 2 hands?", "How many bones do two hands have?"),
        ("What does a DNS server do?", "Explain what DNS servers do"),
        ("What is the biggest ocean?", "Which ocean is the largest?"),
        ("I don't eat meat. What has iron?", "I do not eat meat. What has iron?"),
        ("How do I convert 1,000 km to miles?", "How do I convert 1000 kilometers to miles?"),
    ],
)
def test_rephrased_questions_match(first: str, second: str) -> None:
    assert share_an_answer(first, second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        # numbers
        ("What is 15% of 200?", "What is 15% of 300?"),
        ("How do I cook rice for 4 people?", "How do I cook rice for six people?"),
        ("Who won the 1998 World Cup?", "Who won the 2002 World Cup?"),
        ("What is the 3rd planet?", "What is the fourth planet?"),
        ("Is 2 2 a pair?", "Is 2 a pair?"),
        # dates
        ("What happened in March 1912?", "What happened in April 1912?"),
        ("Are banks open on Monday?", "Are banks open on Sunday?"),
        # names, their order, and names without capitals
        ("What is the capital of Norway?", "What is the capital of Sweden?"),
        ("what is the capital of norway", "what is the capital of sweden"),
        ("Did Alice call Bob?", "Did Bob call Alice?"),
        ("did alice call bob", "did bob call alice"),
        ("How do I fly from Oslo to Rome?", "How do I fly from Rome to Oslo?"),
        ("train from oslo to rome how do i book it", "train from rome to oslo how do i book it"),
        ("How do I convert miles to km?", "How do I convert km to miles?"),
        # negation and its relatives
        ("Which foods contain gluten?", "Which foods do not contain gluten?"),
        ("Which foods contain gluten?", "Which foods don't contain gluten?"),
        ("Can I bake bread with yeast?", "Can I bake bread without yeast?"),
        ("Is it a smoking room?", "Is it a non-smoking room?"),
        ("Which birds fly?", "Which birds never fly?"),
        # opposites
        ("Should I stretch before running?", "Should I stretch after running?"),
        ("What is the highest mountain?", "What is the lowest mountain?"),
        ("How do I turn on dark mode?", "How do I turn off dark mode?"),
        ("How do I log in?", "How do I log out?"),
        ("Is this mushroom safe to eat?", "Is this mushroom unsafe to eat?"),
        ("What are the advantages of steel?", "What are the disadvantages of steel?"),
        ("Do I have to file a form?", "Can I file a form?"),
        # units and symbols
        ("How far is 5 km?", "How far is 5 miles?"),
        ("Is $5 a lot?", "Is €5 a lot?"),
        ("What is 6 + 3?", "What is 6 - 3?"),
        ("What is C++?", "What is C#?"),
        # the kind of question
        ("When was the bridge built?", "Where was the bridge built?"),
        ("Who built the bridge?", "Why was the bridge built?"),
        ("How long is the bridge?", "How old is the bridge?"),
        # anything else that carries meaning
        ("How do I feed a cat?", "How do I feed a dog?"),
        ("What is your name?", "What is my name?"),
    ],
)
def test_questions_with_different_answers_do_not_match(first: str, second: str) -> None:
    assert not share_an_answer(first, second)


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
        "x" * (MAX_LENGTH + 1),
        "What is it?",  # means nothing by itself
        "¿Cuál es la capital de Noruega?",
        "Was ist die Hauptstadt von Norwegen?",
        "ノルウェーの首都はどこですか",
        "Какая столица Норвегии?",
        "नॉर्वे की राजधानी क्या है?",
    ],
)
def test_questions_that_cannot_be_compared_are_skipped(question: str) -> None:
    assert comparable(question) is None


def test_a_time_word_inside_another_word_is_fine() -> None:
    assert comparable("How do I grow snowdrops in a knownledge garden?") is not None
