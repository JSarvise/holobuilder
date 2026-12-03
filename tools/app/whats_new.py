"""The CHANGELOG, read by a release: the notes of every version, and which version a copy is.

One file holds them: `CHANGELOG.md`. GitHub shows it, and the update banner's line is its newest
entry's `headline` (`build_app.py` signs it into version.json). It travels inside the app's package,
at the top of the app folder, as it is at the top of the public repository, so what is published is
checked against the notes it was built with.

An entry is `## X.Y.Z (YYYY-MM-DD)`, an optional line of text, and its points; `### New`,
`### Performance` and `### Fixes` group them.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))  # this checkout's hbuilder first
from hbuilder import paths  # noqa: E402

DEV = "dev"
CHANGELOG_NAME = "CHANGELOG.md"
# beside the code in a package or a public clone, where the export takes it from in this repository
CHANGELOG_PLACES = (CHANGELOG_NAME, f"tools/oss/public/{CHANGELOG_NAME}")
HEADLINE_MAX = 240

_HEADING = re.compile(r"^## +(?P<version>\d+(?:\.\d+)+) +\((?P<date>\d{4}-\d\d-\d\d)\) *$")


def changelog_path(repo: Path = paths.REPO) -> Path | None:
    return next((repo / rel for rel in CHANGELOG_PLACES if (repo / rel).is_file()), None)


def parse(text: str) -> list[dict]:
    """The CHANGELOG's entries, newest first as written: `{version, date, intro, groups}`, a group
    being `{title, items}` (an empty title for points under no `###`) and an item its Markdown text
    with the points nested under it: `{text, items: [str]}`."""
    entries: list[dict] = []
    entry: dict | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        heading = _HEADING.match(line)
        if heading:
            entry = {**heading.groupdict(), "intro": "", "groups": []}
            entries.append(entry)
            continue
        if line.startswith("## "):
            entry = None  # a heading that is no version: not shown, rather than half read
        if entry is None or not line:
            continue
        groups = entry["groups"]
        if line.startswith("### "):
            groups.append({"title": line[4:].strip(), "items": []})
            continue
        if line.startswith("- "):
            if not groups:
                groups.append({"title": "", "items": []})
            groups[-1]["items"].append({"text": line[2:].strip(), "items": []})
            continue
        last = groups[-1]["items"][-1] if groups and groups[-1]["items"] else None
        if last is None:
            entry["intro"] = f"{entry['intro']} {line.strip()}".strip()
        elif line.lstrip().startswith("- "):
            last["items"].append(line.lstrip()[2:].strip())
        elif last["items"]:
            last["items"][-1] += " " + line.strip()
        else:
            last["text"] += " " + line.strip()
    return entries


def plain(markdown: str) -> str:
    """Markdown as one line of text: links keep their words, marks go."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", markdown)
    return re.sub(r"\s+", " ", text.replace("**", "").replace("`", "")).strip()


def headline(entry: dict) -> str:
    """The entry in one line, for the update banner: its line of text, else its points' titles (the
    bold start of each), as many as fit."""
    if entry["intro"]:
        return plain(entry["intro"])
    titles = []
    for group in entry["groups"]:
        for item in group["items"]:
            bold = re.match(r"\*\*(.+?)\*\*", item["text"])
            titles.append(plain(bold.group(1) if bold else item["text"]).rstrip(".:"))
    if titles and len(titles[0]) > HEADLINE_MAX:  # one long point with no title: its start
        return titles[0][:HEADLINE_MAX].rsplit(" ", 1)[0].rstrip(",;:.") + "\u2026"
    line = ""
    for title in titles:
        longer = f"{line}. {title}" if line else title
        if line and len(longer) > HEADLINE_MAX:
            break
        line = longer
    return line + "." if line else ""


def version_key(version: str) -> tuple:
    try:
        return tuple(int(x) for x in version.split("."))
    except ValueError:
        return ()


def installed(repo: Path = paths.REPO) -> str:
    """The version this copy is: a package's own (`tools/app/VERSION`, which the build writes), a
    public clone's (`src/hbuilder/VERSION`, beside its CHANGELOG), or "dev" in the repository both
    are made from."""
    places = [repo / "tools" / "app" / "VERSION"]
    if (repo / CHANGELOG_NAME).is_file():
        places.append(repo / "src" / "hbuilder" / "VERSION")
    for path in places:
        try:
            version = path.read_text("utf-8").strip()
        except OSError:
            continue
        if version:
            return version
    return DEV
