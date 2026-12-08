"""The visitor chooses no model, and neither the interface nor the documentation says otherwise (ADR-109).

What it guarantees, and why: the server routes every slot of a live run, so a page or a document that still speaks of
a picker of the model, or of the model the visitor selected, describes a product that no longer exists. The rendered
settings of the live run are checked by the tests of the interface; this test reads the text a visitor or a reader
meets in the interface code and in the documentation, where a rendering cannot look.

The design package in `docs/design/` is excluded: it is imported as it was written and it is not the description of
the product (AGENTS.md).
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = (ROOT / "app", ROOT / "docs")
EXCLUDED = (ROOT / "docs" / "design",)
SUFFIXES = {".py", ".md"}

# The words of the removed picker and of the model a visitor chose. The match is case sensitive: "a provider model"
# in the older decisions names a model of a provider, and it is not the label of a picker.
FORBIDDEN = ("Provider model", "selected OpenAI model", "selected model")


def _texts() -> list[Path]:
    """Every file of the interface and of the documentation that a visitor or a reader meets."""
    return sorted(
        path
        for folder in FOLDERS
        for path in folder.rglob("*")
        if path.is_file()
        and path.suffix in SUFFIXES
        and not any(path.is_relative_to(excluded) for excluded in EXCLUDED)
    )


def test_the_scan_reads_the_interface_and_the_documentation() -> None:
    """The scan is not empty, so a test that finds nothing found nothing in the files that matter."""
    names = {path.relative_to(ROOT).as_posix() for path in _texts()}

    assert "app/interactive_views.py" in names
    assert "docs/frontend.md" in names
    assert "docs/routing.md" in names


@pytest.mark.parametrize("phrase", FORBIDDEN)
def test_no_interface_or_document_offers_the_visitor_a_model(phrase: str) -> None:
    """ADR-109: no file of the interface or of the documentation speaks of a model the visitor picks."""
    found = [
        path.relative_to(ROOT).as_posix()
        for path in _texts()
        if phrase in path.read_text(encoding="utf-8")
    ]

    assert found == [], f"{phrase!r} is still in {found}"


def test_the_interface_never_sends_or_keeps_a_model_of_the_visitor() -> None:
    """ADR-109: the interface builds the body of a run without a model field and keeps only the limits.

    The older decisions quote the field in the records of their time, so the scan of the field reads the interface
    and not the documentation.
    """
    found = [
        path.relative_to(ROOT).as_posix()
        for path in _texts()
        if path.is_relative_to(ROOT / "app") and "model_profile_id" in path.read_text(encoding="utf-8")
    ]

    assert found == []
