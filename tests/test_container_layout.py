"""Check that Docker can install the case profile and keeps local material out of its build context."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "Dockerfile"
PROFILE_COPY_PATHS = ("profiles/", "./profiles/")
PROJECT_INSTALL = "RUN uv sync --frozen --extra"
LOCAL_DIRECTORIES = {".local", ".handoff"}
BUILD_INPUTS = (DOCKERFILE, ROOT / ".dockerignore", ROOT / ".git")

# The runtime image includes the Python tests but omits the source build recipe.
pytestmark = pytest.mark.skipif(
    not any(path.exists() for path in BUILD_INPUTS), reason="The installed image omits the source build recipe."
)


def test_container_copies_profiles_before_installing_project() -> None:
    """Hatch needs the profile files when installing the project."""
    instructions = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    install_index = next(index for index, line in enumerate(instructions) if line.startswith(PROJECT_INSTALL))

    assert any(
        line.startswith("COPY ") and tuple(line.split()[-2:]) == PROFILE_COPY_PATHS
        for line in instructions[:install_index]
    ), "Copy profiles/ before installing the project."


def test_container_context_excludes_local_files() -> None:
    """A build from a working checkout must exclude its private directories."""
    ignore_rules = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()

    assert LOCAL_DIRECTORIES <= set(ignore_rules)
