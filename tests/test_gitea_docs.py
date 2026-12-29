"""The docs of the local Gitea server: docs/configuration.md documents [crew] repository in the configuration table and
the gitea/ folder in the table of operator files."""

from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs" / "configuration.md"


def test_docs_configuration_documents_crew_repository():
    """A row for repository in the [crew] part of the configuration table, whose meaning says something and names the
    agent cell that the key needs."""
    section, rows = None, {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 4:
            section = cells[0] or section
            rows[cells[1]] = (section, cells[3])
    section, meaning = rows.get("`repository`", (None, ""))
    assert section == "`[crew]`" and meaning, "docs/configuration.md has no [crew] row for repository"
    assert "cell" in meaning


def test_docs_name_the_gitea_folder_of_the_operator():
    """A row for gitea/ in the table of operator files, which says what the folder holds."""
    files = DOC.read_text(encoding="utf-8").split("\n## Operator files\n", 1)[1].split("\n## ", 1)[0]
    holds = {}
    for line in files.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 2:
            holds[cells[0]] = cells[1]
    assert holds.get("`gitea/`"), "docs/configuration.md has no row for gitea/ under Operator files"
