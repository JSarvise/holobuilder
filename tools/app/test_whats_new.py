"""The CHANGELOG as a release reads it: every entry whole, its headline in the update banner, and which
version a copy is."""

from __future__ import annotations

import zipfile

import build_app
import pytest
import whats_new as wn

from hbuilder import paths

LOG = """# Changelog

Every app version, newest first.

## 0.3.0 (2026-12-05)
A **renewed** optimizer ([more](docs/guide.md)).

### New
- **One thing.** It does `this`,
  on two lines.
  - a detail
- A plain point.

### Fixes
- **Another:** fixed.

## 0.2.23 (2026-11-26)
- **The old way.** As it was.
- **A second one.** Too.
"""


def copy(tmp_path, version: str | None = "0.3.0"):
    """A packaged copy's folder."""
    repo = tmp_path / "app"
    (repo / "tools" / "app").mkdir(parents=True)
    (repo / "CHANGELOG.md").write_text(LOG, "utf8")
    if version:
        (repo / "tools" / "app" / "VERSION").write_text(version, "utf8")
    return repo


def test_grouped_and_old_entries_are_read_as_written():
    new, old = wn.parse(LOG)
    assert (new["version"], new["date"]) == ("0.3.0", "2026-12-05")
    assert new["intro"] == "A **renewed** optimizer ([more](docs/guide.md))."
    assert [g["title"] for g in new["groups"]] == ["New", "Fixes"]
    assert new["groups"][0]["items"] == [
        {"text": "**One thing.** It does `this`, on two lines.", "items": ["a detail"]},
        {"text": "A plain point.", "items": []},
    ]
    assert [g["title"] for g in old["groups"]] == [""]
    assert [i["text"] for i in old["groups"][0]["items"]] == [
        "**The old way.** As it was.",
        "**A second one.** Too.",
    ]


def test_every_entry_of_the_real_changelog_is_read_whole():
    """No version's heading, point or line is lost, however old the entry."""
    text = wn.changelog_path().read_text("utf-8")
    found = wn.parse(text)
    body = text[text.index("\n## ") :].splitlines()
    assert len(found) == sum(line.startswith("## ") for line in body)
    read = []
    for entry in found:
        read += [entry["intro"]] if entry["intro"] else []
        for group in entry["groups"]:
            for item in group["items"]:
                read += [item["text"], *item["items"]]
    written = [line.strip() for line in body if line.strip() and not line.startswith("#")]
    assert " ".join(read).split() == " ".join(w.removeprefix("- ") for w in written).split()
    assert all(0 < len(wn.headline(e)) <= wn.HEADLINE_MAX + 1 for e in found if not e["intro"])
    assert found == sorted(found, key=lambda e: wn.version_key(e["version"]), reverse=True)


def test_the_headline_is_the_entrys_line_or_its_points_titles():
    new, old = wn.parse(LOG)
    assert wn.headline(new) == "A renewed optimizer (more)."
    assert wn.headline(old) == "The old way. A second one."
    assert wn.headline({**old, "groups": []}) == ""


def test_the_update_banner_says_what_the_changelog_says(tmp_path):
    """`build_app.publish` signs the headline of the entry inside the package, which
    GitHub shows too; a package without it is not published."""
    package = tmp_path / "holobuilder-0.3.0.zip"
    with zipfile.ZipFile(package, "w") as zf:
        zf.writestr("app/CHANGELOG.md", LOG)
    assert build_app.changelog("0.3.0", package) == wn.headline(wn.parse(LOG)[0])
    for missing in ("0.2.23", "0.3.1"):  # not on top; not there
        with pytest.raises(SystemExit, match="no entry"):
            build_app.changelog(missing, package)


def test_a_package_is_its_own_version_and_a_development_checkout_is_dev(tmp_path):
    repo = copy(tmp_path)
    assert wn.installed(repo) == "0.3.0"
    (repo / "tools" / "app" / "VERSION").unlink()
    (repo / "CHANGELOG.md").unlink()
    assert wn.installed(repo) == "dev"


def test_a_public_clone_is_the_version_its_source_says(tmp_path):
    repo = copy(tmp_path, version=None)
    (repo / "src" / "hbuilder").mkdir(parents=True)
    (repo / "src" / "hbuilder" / "VERSION").write_text("0.3.0", "utf8")
    assert wn.installed(repo) == "0.3.0"


def test_this_checkout_is_dev_unless_it_is_a_public_clone():
    public = (paths.REPO / wn.CHANGELOG_NAME).is_file()
    assert wn.installed() == (build_app.source_version() if public else "dev")
    assert build_app.changelog_file() == wn.changelog_path()
