"""Keeps the published measurement of the removed semantic cache reproducible."""

from pathlib import Path

import pytest

from evals.semantic import measure


def test_the_saved_data_still_gives_the_published_results(
    capsys: pytest.CaptureFixture[str],
) -> None:
    measure.main()
    published = Path(measure.HERE, "results.txt").read_text(encoding="ascii")
    assert capsys.readouterr().out == published
