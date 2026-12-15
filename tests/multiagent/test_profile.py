"""Exercise the portable profile through its public loader and artifact boundary."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest


def _copy_package(tmp_path: Path) -> Path:
    from ledgerlens.multiagent.profile import DEFAULT_PROFILE_MANIFEST

    directory = tmp_path / "copied-profile"
    shutil.copytree(DEFAULT_PROFILE_MANIFEST.parent, directory)
    return directory / DEFAULT_PROFILE_MANIFEST.name


def test_profile_loads_independently_of_checkout(tmp_path, monkeypatch):
    from ledgerlens.multiagent.profile import load_profile

    manifest = _copy_package(tmp_path)
    monkeypatch.chdir(tmp_path)
    original = load_profile()
    copy = load_profile(manifest)
    assert copy.identity == original.identity
    assert copy.language == "pt-BR"
    assert copy.cases["EC-01"].question == copy.cases["EC-11"].question
    assert copy.cases["EC-01"].account_id == "C-0412"
    assert copy.cases["EC-05"].account_id == "C-0205"
    resources = json.loads((manifest.parent / "resources.json").read_text())
    assert all(set(case) == {"account_id", "case_id", "missing_fx", "question"} for case in resources["cases"])
    assert not set(resources) & {"expected_facts", "lines", "steps", "expected_tools"}


@pytest.mark.parametrize("escape", ["relative", "absolute", "symlink"])
def test_profile_confines_resources(tmp_path, escape):
    from ledgerlens.multiagent.profile import ProfileError, load_profile

    manifest = _copy_package(tmp_path)
    data = json.loads(manifest.read_text())
    resource = manifest.parent / data["resource"]
    outside = tmp_path / "outside.json"
    resource.rename(outside)
    if escape == "symlink":
        resource.symlink_to(outside)
    else:
        data["resource"] = "../outside.json" if escape == "relative" else str(outside)
        manifest.write_text(json.dumps(data))
    with pytest.raises(ProfileError, match="contained"):
        load_profile(manifest)


@pytest.mark.parametrize("alteration", ["resource", "embedding", "dimension", "corpus", "index", "fixtures"])
def test_profile_refuses_changed_hashes_and_embedding_dimensions(tmp_path, alteration):
    from ledgerlens.multiagent.profile import ProfileError, load_profile

    manifest = _copy_package(tmp_path)
    data = json.loads(manifest.read_text())
    resource = manifest.parent / data["resource"]
    if alteration == "resource":
        resource.write_bytes(resource.read_bytes() + b"\n")
    elif alteration == "embedding":
        data["embedding"]["id"] = "different-embedding"
    elif alteration == "dimension":
        data["embedding"]["dimension"] += 1
    else:
        payload = json.loads(resource.read_text())
        if alteration == "corpus":
            payload["policies"][0]["text"] += " Texto modificado."
        elif alteration == "fixtures":
            payload["cases"][0]["question"] += " Pergunta modificada."
        else:
            data["index_sha256"] = "0" * 64
        resource.write_text(json.dumps(payload))
        data["resource_sha256"] = hashlib.sha256(resource.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data))
    with pytest.raises(ProfileError, match="hash|embedding"):
        load_profile(manifest)
