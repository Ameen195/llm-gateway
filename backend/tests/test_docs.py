"""The README and docs: every link leads somewhere, and every measured number can be calculated."""

import importlib.util
import re
from pathlib import Path
from statistics import median
from types import ModuleType

import pytest

ROOT = Path(__file__).parent.parent.parent
PAGES = [
    ROOT / "README.md",
    *sorted((ROOT / "docs").glob("*.md")),
    *sorted((ROOT / "loadtest").glob("*.md")),
    *sorted((ROOT / "backend/evals").glob("**/*.md")),
]


def anchors(page: Path) -> set[str]:
    """What GitHub makes of the headings."""
    text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.DOTALL)
    headings = re.findall(r"^#+ (.+)$", text, flags=re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for title in headings}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.relative_to(ROOT).as_posix())
def test_every_link_leads_somewhere(page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)\s]+)\)|(?:src|srcset)=\"([^\"]+)\"", text)
    for link in (first or second for first, second in links):
        if re.match(r"https?://", link):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        assert target.exists(), link
        if anchor:
            assert anchor in anchors(target), link


def test_every_page_in_docs_is_linked_from_the_readme() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert [
        page.name
        for page in PAGES
        if f"docs/{page.name}" not in readme and page.parent.name == "docs"
    ] == []


@pytest.fixture(scope="module")
def summarize() -> ModuleType:
    spec = importlib.util.spec_from_file_location("summarize", ROOT / "loadtest/summarize.py")
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_results_page_says_what_the_raw_numbers_say(summarize: ModuleType) -> None:
    page = (ROOT / "loadtest/RESULTS.md").read_text(encoding="utf-8")
    assert summarize.page(ROOT / "loadtest/results") == page


def test_the_readme_shows_the_measured_numbers(summarize: ModuleType) -> None:
    runs = sorted((ROOT / "loadtest/results").glob("run-*"))
    assert len(runs) == 3
    overhead = [summarize.overhead(run) for run in runs]
    fallback = [summarize.fallback(run) for run in runs]

    def middle(found: list[dict[str, float]], name: str) -> float:
        return median(run[name] for run in found)

    rates = [summarize.highest(summarize.steps(run, "limit-plain")) for run in runs]
    saved = median(summarize.cache(run)["saved"] for run in runs)
    rows = [
        f"| {middle(overhead, 'chat p50'):.1f} ms (p50),"
        f" {middle(overhead, 'chat p95'):.1f} ms (p95) |",
        f"| {median(rates):.0f} ({min(rates):.0f} to {max(rates):.0f} in three runs) |",
        f"| {saved:.0f}% |",
        f"| {middle(fallback, 'fallback answered'):.0f}% with a fallback,"
        f" {middle(fallback, 'nofallback answered'):.0f}% without |",
    ]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert [row for row in rows if row not in readme] == []
