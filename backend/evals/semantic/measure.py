"""Measures the semantic cache exactly as DECISION.md says. Uses the saved embeddings: no network.

The cache itself has been removed from the gateway: see REMOVAL.md.

Run from `backend`: python -m evals.semantic.measure
"""

import csv
import hashlib
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from evals.semantic.embed import load_embeddings
from evals.semantic.question import comparable

HERE = Path(__file__).parent
RULES_COMMIT = "e43cadf452865507e0fba03887294e002f61d558"
QUESTIONS_SHA256 = "3874c2afd8435318ec0d3870af959288326d350e62eecb1798a45bcb4b16d5e1"
# What the gateway used until this was measured. DECISION.md does not ask about it.
OLD_THRESHOLD = 0.95
CLAUDE_LABELS_SHA256 = "c9c065b35b1ceec6692d958b9fa5d4cb2bd1f7b9798c0d88aac18f13fcb78053"


@dataclass(frozen=True)
class Pair:
    id: int
    group: int
    a: str
    b: str
    label: str
    rules: bool
    similarity: float


Way = Callable[[Pair], bool]


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sumprod(a, b) / math.sqrt(math.sumprod(a, a) * math.sumprod(b, b))


def rules_match(a: str, b: str) -> bool:
    wording = comparable(a)
    return wording is not None and wording == comparable(b)


def choose_threshold(pairs: Sequence[Pair]) -> float:
    """The lowest threshold with three decimals that has no wrong hits on these pairs."""
    highest = max(pair.similarity for pair in pairs if pair.label == "different")
    return (math.floor(highest * 1000) + 1) / 1000


def interval(hits: int, total: int) -> tuple[float, float]:
    """The 95% Clopper-Pearson interval, found by halving."""

    def at_most(count: int, p: float) -> float:
        return sum(math.comb(total, k) * p**k * (1 - p) ** (total - k) for k in range(count + 1))

    def solve(is_below: Callable[[float], bool]) -> float:
        low, high = 0.0, 1.0
        for _ in range(60):
            middle = (low + high) / 2
            low, high = (middle, high) if is_below(middle) else (low, middle)
        return low

    lower = 0.0 if hits == 0 else solve(lambda p: 1 - at_most(hits - 1, p) < 0.025)
    upper = 1.0 if hits == total else solve(lambda p: at_most(hits, p) > 0.025)
    return lower, upper


def load_pairs() -> list[Pair]:
    claude_labels = (HERE / "claude_labels.csv").read_bytes()
    with (HERE / "pairs_to_label.csv").open(encoding="ascii", newline="") as file:
        rows = list(csv.DictReader(file))
    questions = "".join(f"{r['id']}\t{r['question_a']}\t{r['question_b']}\n" for r in rows)
    if sha256(questions.encode()) != QUESTIONS_SHA256:
        raise SystemExit("The questions do not match DECISION.md")
    if sha256(claude_labels) != CLAUDE_LABELS_SHA256:
        raise SystemExit("claude_labels.csv does not match DECISION.md")
    groups = {
        row["id"]: int(row["family"])
        for row in csv.DictReader(claude_labels.decode("ascii").splitlines())
    }
    vectors = load_embeddings()
    return [
        Pair(
            id=int(row["id"]),
            group=groups[row["id"]],
            a=row["question_a"],
            b=row["question_b"],
            label=row["label"],
            rules=rules_match(row["question_a"], row["question_b"]),
            similarity=cosine(vectors[row["question_a"]], vectors[row["question_b"]]),
        )
        for row in rows
    ]


def split(pairs: Sequence[Pair]) -> tuple[list[Pair], list[Pair]]:
    order = sorted(range(1, 101), key=lambda group: sha256(f"{RULES_COMMIT}:{group}".encode()))
    first = set(order[:50])
    return [p for p in pairs if p.group in first], [p for p in pairs if p.group not in first]


def report(name: str, pairs: Sequence[Pair], ways: dict[str, Way]) -> None:
    left_out = sum(pair.label == "?" for pair in pairs)
    print(f"\n{name}: {len(pairs)} pairs, {left_out} left out as `?`\n")
    print("| | Wrong hits | 95% interval | Correct hits | 95% interval |")
    print("|---|---|---|---|---|")
    for way, matches in ways.items():
        cells = []
        for label in ("different", "same"):
            labelled = [pair for pair in pairs if pair.label == label]
            hits, total = sum(map(matches, labelled)), len(labelled)
            low, high = interval(hits, total)
            cells += [f"{hits} of {total} ({hits / total:.1%})", f"{low:.1%} to {high:.1%}"]
        print(f"| {way} | {' | '.join(cells)} |")


def main() -> None:
    threshold_half, test_half = split(load_pairs())
    threshold = choose_threshold(threshold_half)
    ways: dict[str, Way] = {
        "Rules alone": lambda pair: pair.rules,
        "Embeddings alone": lambda pair: pair.similarity >= threshold,
        "Both": lambda pair: pair.rules and pair.similarity >= threshold,
    }
    print(f"Threshold, chosen on the threshold half: {threshold:.3f}")
    report("Test half", test_half, ways)
    report("Threshold half, background only", threshold_half, ways)
    print("\nEvery wrong hit, and every pair that the rules match:\n")
    for name, half in (("test", test_half), ("threshold", threshold_half)):
        for pair in half:
            matched = [way for way, matches in ways.items() if matches(pair)]
            if pair.rules or (matched and pair.label == "different"):
                line = f"{name} | {pair.id} | {pair.label} | {pair.similarity:.4f}"
                print(f"{line} | {', '.join(matched)} | {pair.a} | {pair.b}")
    everything = [*threshold_half, *test_half]
    print(
        f"\nExtra check, not in DECISION.md: what the gateway's old threshold, {OLD_THRESHOLD}, did"
    )
    report(
        "All pairs",
        everything,
        {"Embeddings alone": lambda pair: pair.similarity >= OLD_THRESHOLD},
    )


if __name__ == "__main__":
    main()
