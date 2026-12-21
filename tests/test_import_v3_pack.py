"""The guard of the import is never weaker than the guard of the repository.

Why this file exists: the import script writes the design package into `docs/design/`, and the repository guard scans
that folder afterwards. When the import guard misses a rule the repository guard has, the import lands material the
gate then refuses, and the failure appears one step too late. Here the import reuses the repository patterns
themselves, and these tests pin that: every category the repository refuses, the import refuses first.

The forbidden material is assembled from fragments, the same trick the repository guard uses, so this file does not
match its own rules.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from import_v3_pack import _guard_report  # noqa: E402


def _hits(name: str, text: str) -> list[str]:
    """The guard report of a one file package with the given content."""
    return _guard_report({name: text.encode("utf-8")})


def test_the_import_refuses_what_the_repository_guard_refuses():
    """Course words, the course acronym, machine paths, secrets and Portuguese never land in docs/design/."""
    cases = [
        "kept a " + "note" + "book of the " + "al" + "uno",
        "the M" + "BA material",
        "recorded at /" + "Users" + "/someone/file.md",
        "the key sk-" + "fakefakefakefakefake1234 leaked",
        "O reem" + "bolso veio menor.",
        "prazo d" + "e 30 dias",
    ]
    for line in cases:
        assert _hits("docs/x.md", line + "\n"), line


def test_the_import_keeps_its_own_extra_rules():
    """The rules specific to the import stay: the ids and the name of the local plan, and its course wording."""
    cases = [
        "see task T" + "101",
        "recorded by Er" + "ik",
        "the g" + "mail thread",
        "one au" + "la of the course",
    ]
    for line in cases:
        assert _hits("docs/x.md", line + "\n"), line


def test_clean_english_passes_the_import_guard():
    """What the repository accepts, the import accepts: the guard does not block honest English."""
    assert not _hits("docs/x.md", "The refund came in lower than the payment, see the policy for details.\n")


def test_the_file_name_counts_like_a_line():
    """The repository guard scans file names too, and so does the import: a forbidden name never lands."""
    assert _hits("docs/the-" + "note" + "book.md", "clean english\n")


def test_binary_filenames_and_lowercase_project_slugs_are_scanned():
    assert _guard_report({"docs/enun" + "ciado.pdf": b"%PDF-1.7\n%\xff"})
    assert _hits("docs/x.md", "project = ledgerlens-" + "m" + "ba")


def test_the_id_exemption_is_only_for_the_prd():
    """The local plan ids are refused everywhere except in the PRD file that defines its own id space."""
    prd = "docs/02-PRD-AND-DEFINITION-OF-DONE.md"
    other = "docs/03-OTHER.md"
    line = "the task T" + "101 of the plan"
    assert not _hits(prd, line + "\n")
    assert _hits(other, line + "\n")


def test_design_import_preserves_the_external_agents_package():
    """Collecting the import guard must not shadow the orchestration SDK with test helpers."""
    import importlib.util

    assert str(ROOT / "tests") not in sys.path[:1]
    module = importlib.util.find_spec("agents")
    assert module is None or not Path(module.origin).is_relative_to(ROOT / "tests")


def test_import_excludes_local_spec_files_and_preserves_existing_copies(tmp_path, monkeypatch):
    import import_v3_pack as importer

    source = tmp_path / "source"
    target = tmp_path / "target"
    provenance = target / "ORIGEM.md"
    monkeypatch.setattr(importer, "TARGET", target)
    monkeypatch.setattr(importer, "PROVENANCE", provenance)
    excluded = ("specs/notes.md", "advanced-specs/notes.md", "nested/.specify/notes.md")
    for relative in excluded:
        for folder, content in ((source, b"source"), (target, b"local")):
            path = folder / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    (source / "README.md").write_bytes(b"Public design")
    (target / "old.md").write_bytes(b"Obsolete")

    expected = importer._expected_tree(source)
    assert expected == {"README.md": b"Public design"}
    source_digest = importer._tree_digest(importer._source_files(source), source)
    (source / excluded[0]).write_bytes(b"changed")
    assert importer._tree_digest(importer._source_files(source), source) != source_digest
    assert importer._expected_tree(source) == expected

    importer._write_tree(expected, source_digest, importer._converted_digest(expected), source)
    assert importer._current_tree() == expected
    assert not (target / "old.md").exists()
    for relative in excluded:
        assert (target / relative).read_bytes() == b"local"


def test_import_manifest_lists_only_public_files_with_converted_integrity(tmp_path):
    import hashlib
    import json

    import import_v3_pack as importer

    (tmp_path / "verification").mkdir()
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "notes.md").write_text("Local", encoding="utf-8")
    public = b"Public \xe2\x80\x93 design"
    (tmp_path / "README.md").write_bytes(public)
    manifest = {
        "files": [
            {"path": "README.md", "bytes": len(public), "sha256": hashlib.sha256(public).hexdigest()},
            {"path": "specs/notes.md", "bytes": 5, "sha256": hashlib.sha256(b"Local").hexdigest()},
        ]
    }
    manifest_path = "verification/FILE-MANIFEST.json"
    (tmp_path / manifest_path).write_text(json.dumps(manifest), encoding="utf-8")
    expected = importer._expected_tree(tmp_path)
    assert json.loads(expected[manifest_path])["files"] == [
        {
            "path": "README.md",
            "bytes": len(expected["README.md"]),
            "sha256": hashlib.sha256(expected["README.md"]).hexdigest(),
        }
    ]


def test_tree_replacement_keeps_local_spec_references(tmp_path, monkeypatch):
    import import_v3_pack as importer

    target = tmp_path / "target"
    monkeypatch.setattr(importer, "TARGET", target)
    monkeypatch.setattr(importer, "PROVENANCE", target / "ORIGEM.md")
    local = target / "specs" / "notes.md"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"local reference")
    importer._write_tree({"README.md": b"Public"}, "digest", "converted", tmp_path)
    assert local.read_bytes() == b"local reference"
