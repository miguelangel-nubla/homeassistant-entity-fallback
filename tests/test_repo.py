"""The repository agrees with itself where a fact is written more than once."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import tomllib
from pathlib import Path

import pytest
from homeassistant.const import __version__ as HA_VERSION

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "custom_components" / "entity_fallback" / "manifest.json"


def _load_release():
    spec = importlib.util.spec_from_file_location(
        "release", ROOT / ".github" / "scripts" / "release.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = _load_release()


def _pins() -> dict[str, str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    return dict(d.split("==") for d in project["project"]["dependencies"])


# --- Versions --------------------------------------------------------------


def test_the_manifest_version_is_the_newest_in_the_changelog() -> None:
    version = json.loads(MANIFEST.read_text())["version"]
    headings = list(release.sections((ROOT / "CHANGELOG.md").read_text()))
    released = [h for h in headings if h != release.UNRELEASED]

    assert released[0] == version
    # Only what is not released yet may come before it.
    assert headings.index(version) <= 1


def test_the_minimum_home_assistant_is_the_same_everywhere() -> None:
    """hacs.json holds it; the pages that tell people repeat it."""
    minimum = release.minimum_home_assistant(ROOT)

    for page in ("README.md", "docs/installation.md"):
        stated = re.findall(
            r"Requires Home Assistant (\d+\.\d+) or newer", (ROOT / page).read_text()
        )
        assert stated == [minimum], page


def test_the_tests_run_on_a_supported_home_assistant() -> None:
    pins = _pins()
    minimum = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]

    # It brings the homeassistant of its own version. A second pin would have to
    # change in the same step, which Dependabot cannot do.
    assert "homeassistant" not in pins
    assert release._key(pins["pytest-homeassistant"]) >= release._key(minimum)


def test_component_requirements_are_those_of_the_pinned_home_assistant() -> None:
    """Home Assistant does not install what its components need; pyproject.toml
    lists it. After a Home Assistant bump this names what to change there."""
    pins = _pins()
    if pins["pytest-homeassistant"] != HA_VERSION:
        pytest.skip(f"running on Home Assistant {HA_VERSION}, not the pinned one")
    import homeassistant.components as components

    folder = Path(components.__path__[0])
    wanted: dict[str, str] = {}
    for component in ("tts", "ffmpeg", "conversation"):
        manifest = json.loads((folder / component / "manifest.json").read_text())
        wanted.update(r.split("==") for r in manifest["requirements"])

    assert {name: pins.get(name) for name in wanted} == wanted


# --- The release script ----------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the files a release touches, with something unreleased."""
    for name in (release.MANIFEST, release.CHANGELOG, release.HACS):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    manifest = json.loads((tmp_path / release.MANIFEST).read_text())
    manifest["version"] = "1.2.3"
    (tmp_path / release.MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
    (tmp_path / release.CHANGELOG).write_text(
        "# Changelog\n\n## Unreleased\n\n- Something new.\n\n## 1.2.3\n\n- Older.\n"
    )
    return tmp_path


def test_release_writes_the_version_and_its_notes(repo: Path) -> None:
    release.prepare(repo, "1.3.0")

    assert json.loads((repo / release.MANIFEST).read_text())["version"] == "1.3.0"
    changelog = (repo / release.CHANGELOG).read_text()
    assert changelog.startswith(
        "# Changelog\n\n## 1.3.0\n\n- Something new.\n\n## 1.2.3"
    )
    minimum = release.minimum_home_assistant(repo)
    assert release.notes(repo, "1.3.0") == (
        f"- Something new.\n\nRequires Home Assistant {minimum} or newer.\n"
    )
    # The manifest is still what hassfest accepts: same keys, same layout.
    before = json.loads(MANIFEST.read_text())
    after = json.loads((repo / release.MANIFEST).read_text())
    assert list(after) == list(before)


@pytest.mark.parametrize(
    ("version", "reason"),
    [
        ("1.2.3", "not newer"),
        ("1.2.0", "not newer"),
        ("v1.3.0", "not a version"),
        ("1.3", "not a version"),
    ],
)
def test_release_refuses_a_version_that_makes_no_sense(
    repo: Path, version: str, reason: str
) -> None:
    with pytest.raises(release.ReleaseError, match=reason):
        release.prepare(repo, version)


def test_release_refuses_when_nothing_is_unreleased(repo: Path) -> None:
    (repo / release.CHANGELOG).write_text("# Changelog\n\n## 1.2.3\n\n- Older.\n")
    with pytest.raises(release.ReleaseError, match="nothing"):
        release.prepare(repo, "1.3.0")

    (repo / release.CHANGELOG).write_text(
        "# Changelog\n\n## Unreleased\n\n## 1.2.3\n\n- Older.\n"
    )
    with pytest.raises(release.ReleaseError, match="nothing"):
        release.prepare(repo, "1.3.0")


def test_notes_of_the_current_release_match_the_changelog() -> None:
    version = json.loads(MANIFEST.read_text())["version"]

    assert release.notes(ROOT, version).startswith("- ")


def test_notes_link_to_the_files_of_the_release(repo: Path) -> None:
    """A link that works in the changelog would be broken on the release page."""
    (repo / release.CHANGELOG).write_text(
        "# Changelog\n\n## 1.2.3\n\n"
        "- See [the page](docs/speak.md#fields), [the site](https://example.com/a)"
        " and [below](#more).\n"
    )
    repository = json.loads(MANIFEST.read_text())["documentation"]

    assert release.notes(repo, "1.2.3").startswith(
        f"- See [the page]({repository}/blob/v1.2.3/docs/speak.md#fields),"
        " [the site](https://example.com/a) and [below](#more).\n"
    )
