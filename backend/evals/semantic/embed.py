"""Makes the embeddings for the labelled question pairs, once, and saves them in embeddings.jsonl.

Run from `backend`: uv run --env-file ../.env python -m evals.semantic.embed
It sends the 300 questions to Google in 3 calls and never retries. If a call fails, it keeps what it
has, and the next run asks only for the rest.
"""

import base64
import csv
import json
import os
import struct
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).parent
SAVED = HERE / "embeddings.jsonl"
BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
MODEL = "gemini-embedding-2"
DIMENSIONS = 768
PER_CALL = 100
# The free tier limits requests per minute, and may count every question in a call as one.
SECONDS_BETWEEN_CALLS = 65


def all_questions() -> list[str]:
    with (HERE / "pairs_to_label.csv").open(encoding="ascii", newline="") as file:
        pairs = list(csv.DictReader(file))
    both = (question for pair in pairs for question in (pair["question_a"], pair["question_b"]))
    return list(dict.fromkeys(both))


def load_embeddings() -> dict[str, tuple[float, ...]]:
    if not SAVED.exists():
        return {}
    vectors = {}
    for line in SAVED.read_text(encoding="ascii").splitlines():
        row = json.loads(line)
        packed = base64.b64decode(row["float32"])
        vectors[row["question"]] = struct.unpack(f"<{DIMENSIONS}f", packed)
    return vectors


def embed(client: httpx.Client, questions: list[str]) -> list[list[float]]:
    """Every question is sent exactly as the semantic cache sent it."""
    requests = [
        {
            "model": f"models/{MODEL}",
            "content": {"parts": [{"text": f"task: sentence similarity | query: {question}"}]},
            "outputDimensionality": DIMENSIONS,
        }
        for question in questions
    ]
    response = client.post(f"/models/{MODEL}:batchEmbedContents", json={"requests": requests})
    if not response.is_success:
        sys.exit(f"HTTP {response.status_code}: {response.text[:1500]}")
    reply = response.json()
    print("usage:", reply.get("usageMetadata"))
    vectors = [entry["values"] for entry in reply["embeddings"]]
    sizes = {len(vector) for vector in vectors}
    if len(vectors) != len(questions) or sizes != {DIMENSIONS}:
        sys.exit(f"Expected {len(questions)} x {DIMENSIONS}, got {len(vectors)} x {sizes}")
    return vectors


def main() -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        sys.exit("GEMINI_API_KEY is not set")
    done = load_embeddings()
    missing = [question for question in all_questions() if question not in done]
    batches = [missing[i : i + PER_CALL] for i in range(0, len(missing), PER_CALL)]
    headers = {"x-goog-api-key": api_key}
    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=60) as client:
        for number, batch in enumerate(batches, 1):
            if number > 1:
                time.sleep(SECONDS_BETWEEN_CALLS)
            print(f"call {number} of {len(batches)}: {len(batch)} questions", flush=True)
            vectors = embed(client, batch)
            with SAVED.open("a", encoding="ascii", newline="\n") as file:
                for question, vector in zip(batch, vectors, strict=True):
                    packed = base64.b64encode(struct.pack(f"<{DIMENSIONS}f", *vector)).decode()
                    row = {"question": question, "model": MODEL, "float32": packed}
                    file.write(json.dumps(row) + "\n")
    print(f"{len(load_embeddings())} questions have an embedding")


if __name__ == "__main__":
    main()
