#!/usr/bin/env python3
"""Catch broken local links when documentation files move.

Check both root READMEs, AGENTS.md and Markdown pages under docs/, data/eval/
and verification/. Skip the imported package under docs/design/, external
links and section fragments. Each error names the page and the missing target.

Run `uv run python scripts/check_doc_links.py`. The exit code is 0 when every
target exists and 1 when the check finds an error.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

__all__ = ["check", "main", "links_of"]

# A shared virtual environment can import ledgerlens from a different checkout.
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# The link of Markdown: the text between brackets and the address between parentheses. The address of a link of
# an image is the same shape, and an image is a link to a file as well.
LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")

ROOTS = ("README.md", "README.pt-BR.md", "AGENTS.md", "docs", "data/eval", "verification")


def links_of(text: str) -> list[str]:
    """The addresses of the links of a page, without the fragments and without the addresses of the web.

    Why the addresses of the web are left alone: a link to a site outside the repository is not a file of the
    repository, and the repository cannot say that the file is there.
    """
    found: list[str] = []
    for address in LINK.findall(text):
        target = address.strip().split(" ", 1)[0]
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        found.append(target.split("#", 1)[0])
    return found


def check(root: Path | str) -> list[str]:
    """The broken links of the documentation, one sentence per broken link. Empty when every link resolves.

    Why the sentences and not only a count: the reader of the failure is a person writing a page, and a page
    with a broken link is fixed by knowing which link is broken and where it is.
    """
    base = Path(root)
    problems: list[str] = []
    for page in _pages(base):
        try:
            text = page.read_text(encoding="utf-8")
        except OSError as exc:  # pragma: no cover - a file that cannot be read is reported, not raised
            problems.append(f"the page {page} cannot be read: {exc}")
            continue
        for target in links_of(text):
            if not target:
                continue
            resolved = (page.parent / target).resolve()
            if not resolved.exists():
                problems.append(f"the page {page.relative_to(base)} points to '{target}', which is not on the disk")
    return problems


def _pages(base: Path) -> list[Path]:
    """Every page of the repository that the check reads, without the imported design package."""
    pages: list[Path] = []
    for name in ROOTS:
        path = base / name
        if path.is_file():
            pages.append(path)
        elif path.is_dir():
            pages.extend(page for page in sorted(path.rglob("*.md")) if not _is_imported(base, page))
    return pages


def _is_imported(base: Path, page: Path) -> bool:
    """Whether a page belongs to the imported design package, which the repository does not own.

    Why the package is left alone: the pages of the package are imported as they are, and a broken link inside
    them is a link of the package and not a promise of this repository.
    """
    try:
        relative = page.resolve().relative_to(base.resolve())
    except ValueError:  # pragma: no cover - a page outside the root is not imported
        return False
    return relative.parts[:2] == ("docs", "design")


def main(argv: Sequence[str] | None = None) -> int:
    """The entry point of the check. The exit code is the answer."""
    parser = argparse.ArgumentParser(description="Checks the links of the documentation against the files on the disk.")
    parser.add_argument("--root", default=str(PROJECT_ROOT), help="the root of the repository")
    args = parser.parse_args(argv)

    problems = check(args.root)
    if problems:
        for problem in problems:
            print(f"check_doc_links: {problem}", file=sys.stderr)
        print(f"check_doc_links: {len(problems)} broken link(s) found", file=sys.stderr)
        return 1
    print("every link of the documentation points to a file of the repository")
    return 0


if __name__ == "__main__":
    sys.exit(main())
