"""The docs of the local Gitea server: docs/configuration.md documents [crew] repository in the configuration table and
the gitea/ folder in the table of operator files, with the log of the card program in it, and docs/commands.md has a
section for the command crew."""

from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs" / "configuration.md"
COMMANDS = DOC.with_name("commands.md")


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


def test_the_gitea_row_of_the_operator_files_names_the_log_of_the_card_program():
    """The row for gitea/ in the table of operator files names crew.log. The card program writes that file into the
    folder, so the row that says what the folder holds must name it."""
    files = DOC.read_text(encoding="utf-8").split("\n## Operator files\n", 1)[1].split("\n## ", 1)[0]
    row = next((line for line in files.splitlines() if line.startswith("| `gitea/` |")), "")
    assert "`crew.log`" in row, "the gitea/ row of docs/configuration.md does not name crew.log"


def test_docs_commands_has_a_section_for_crew_after_the_section_for_shift():
    """A section `## crew` in docs/commands.md, after `## shift`, the section of the command that starts the card
    program. The section `## crew` says something: its text gives the command. A line of a code block is no heading,
    so a line `## crew` in one makes no section."""
    sections, fenced = {}, False
    for line in COMMANDS.read_text(encoding="utf-8").splitlines():
        fenced ^= line.startswith("```")
        if line.startswith("## ") and not fenced:
            sections[line[3:]] = text = []
        elif sections:
            text.append(line)
    names = list(sections)
    assert "crew" in names, "docs/commands.md has no section ## crew"
    assert names.index("shift") < names.index("crew"), "the section ## crew does not come after ## shift"
    assert "ontofactory crew --repo" in "\n".join(sections["crew"]), "the section ## crew does not give the command"
