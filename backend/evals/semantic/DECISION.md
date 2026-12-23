# How the semantic cache will be judged

Written and committed before measuring anything. The labels were not finished and no embeddings had
been made.

## The decision rule

> **Decision rule for the semantic cache** (written on 2026-12-23, before measuring):
>
> The question rules are frozen at commit `e43cadf`. Measure three ways on the labelled pairs: rules alone, embeddings alone, and both together. Then, on the test half:
>
> - If rules alone have no more wrong hits than both together, drop embeddings from the live path. Also remove the call to Google and the separate opt-in
> - If embeddings prevent wrong hits that the rules miss, keep both
> - Report all three results in the README either way, including a low hit rate
> - If embeddings are dropped, stop calling the feature "semantic". Give it an honest name, such as "reworded questions"
> - Do not change the rules because of the test half. If they must change, that half is no longer unseen and new pairs are needed

The full hash of the frozen rules commit is `e43cadf452865507e0fba03887294e002f61d558`. The rules are in
`backend/app/services/question.py`.

## How the pairs were made

- Claude, the AI assistant that also wrote the rules, wrote 200 pairs of questions and its own labels.
- The repository owner labels every pair `same` or `different` without seeing Claude's labels. `same`
  means that one good answer would fully and correctly answer both questions.
- The rules were changed after the pairs were written, because the owner found eight other pairs that
  matched wrongly. Those eight are regression tests and are not among the 200.
- That change was made without opening the 200 pairs or running the rules on them.
- **Known weakness:** the same Claude session wrote the pairs and later changed the rules, so it cannot
  claim never to have seen them. The owner's labels are the independent part.

The owner's labels are the truth for all scores. Before measuring, the owner is shown where Claude's
labels differ, and may correct a slip. Nothing changes after that. The README will say how many labels
differed and how many were corrected.

## The two halves

Pairs that share a question form a group, and a group is never divided. Otherwise the test half would
contain questions already used to choose the threshold. There are 100 groups, numbered 1 to 100.

Sort the groups by the SHA-256 of `<full hash of the rules commit>:<group number>`. The first 50 are the
**threshold half**, the other 50 the **test half**. The commit existed before this method was chosen, so
the halves could not be picked by hand.

Threshold half, 98 pairs in groups:

```
2, 4, 6, 8, 11, 12, 13, 18, 20, 25, 29, 30, 31, 32, 34, 35, 38, 40, 42, 43, 44, 46, 47, 48, 49,
51, 57, 60, 63, 64, 65, 66, 67, 68, 70, 74, 76, 77, 79, 81, 83, 84, 86, 87, 89, 93, 94, 95, 96, 99
```

Test half, 102 pairs in groups:

```
1, 3, 5, 7, 9, 10, 14, 15, 16, 17, 19, 21, 22, 23, 24, 26, 27, 28, 33, 36, 37, 39, 41, 45, 50, 52,
53, 54, 55, 56, 58, 59, 61, 62, 69, 71, 72, 73, 75, 78, 80, 82, 85, 88, 90, 91, 92, 97, 98, 100
```

These fingerprints make later changes visible. The files will be published with the results.

- Questions, SHA-256 of one line per pair, `id<TAB>question_a<TAB>question_b<LF>`:
  `3874c2afd8435318ec0d3870af959288326d350e62eecb1798a45bcb4b16d5e1`
- Claude's labels and the group of each pair, SHA-256 of `claude_labels.csv`:
  `c9c065b35b1ceec6692d958b9fa5d4cb2bd1f7b9798c0d88aac18f13fcb78053`

## What is measured

Three ways of deciding whether a pair matches:

1. **Rules alone:** both questions can be compared, and their wording is the same.
2. **Embeddings alone:** the cosine similarity reaches the threshold. No rules at all.
3. **Both:** the rules match and the similarity reaches the same threshold.

Embeddings are from `gemini-embedding-2` with 768 dimensions, for the text
`task: sentence similarity | query: <question>`.

The threshold is chosen once, on the threshold half, with embeddings alone: the highest similarity of
any pair labelled `different`, rounded down to three decimals, plus 0.001. That is the lowest threshold
with three decimals that has no wrong hits there. It is then used for the test half without changes.

## What is reported

The main numbers, for each of the three ways, on the **test half**:

- **Wrong hits:** pairs labelled `different` that match, out of all pairs labelled `different`.
- **Correct hits:** pairs labelled `same` that match, out of all pairs labelled `same`.

Both are given as counts and percentages, with a 95% Clopper-Pearson interval. Zero wrong hits in a small
sample does not prove that there are none, and the interval shows how many there could be. The results of
the threshold half are reported too, but only as background: they are not evidence.

Pairs that the owner marks `?` are left out of all scores in both halves. The number left out is reported
for each half.
