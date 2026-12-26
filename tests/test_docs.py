"""docs/FEATURES.md is the list all versions follow, so it must fit the program."""
import re
from dataclasses import fields
from pathlib import Path

from immersionvpn import storage

ROOT = Path(__file__).parent.parent
TEXT = (ROOT / "docs" / "FEATURES.md").read_text("utf-8")
FEATURES, CODE = TEXT.split("## Where it is in the code")
MARKS = {"Yes", "Untested", "Planned", "Later", "System", "No"}


def rows(text):
    """The cells of each table row, without titles and lines."""
    found = [[cell.strip() for cell in line.strip("|").split("|")]
             for line in text.splitlines() if line.startswith("|")]
    return [row for row in found if row[0] not in ("Feature", "Files", "Mark", "---")]


def test_every_setting_belongs_to_a_feature():
    named = [name for row in rows(FEATURES) if len(row) == 7 for name in re.findall("`(.+?)`", row[1])]
    assert sorted(named) == sorted(field.name for field in fields(storage.Settings))


def test_every_feature_has_a_mark_for_every_system():
    listed = [row for row in rows(FEATURES.split("## The simple screen")[1])]
    assert len(listed) > 30
    for row in listed:
        assert len(row) == 7 and set(row[2:]) <= MARKS, row[0]
        assert row[2] in ("Yes", "Untested"), row[0]  # Nothing is listed that Windows does not have.
    names = [row[0] for row in listed]
    assert len(set(names)) == len(names)


def test_every_file_of_the_program_is_explained():
    named = re.findall(r"`(\w+\.py)`", CODE)
    files = {path.name for path in (ROOT / "immersionvpn").glob("*.py")} - {"__init__.py", "__main__.py"}
    assert sorted(named) == sorted(files)


def test_links_and_pictures_in_the_documents_exist():
    for page in (ROOT / "README.md", *(ROOT / "docs").glob("*.md")):
        text = page.read_text("utf-8")
        for link in re.findall(r"\]\(([^)#]+)\)", text) + re.findall(r'src="([^"]+)"', text):
            assert link.startswith("https://") or (page.parent / link).exists(), link
