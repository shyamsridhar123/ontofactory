"""Held-out tests (#60) that a person keeps out of the factory's commits: in a repository of their own, cloned under a
held-out path, or as a local edit to a tracked file there (PR #112 review). The engine brings no change under a
held-out path back from the agent cell's copy; implement and fix may not change a nested repository's files under a
held-out path, with [tests] heldout_command or without it; what the held-out command writes inside such a repository
is put back and verify passes; and verify keeps a person's local edit to a tracked held-out test when it checks out
the base."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_engine_cell import Cell, through
from test_engine_claude import MODEL, OK, FakeProc
from test_heldout_tests import HIDDEN, held_out, run_in
from test_lifecycle_runner import f, factory_checkout, git, posix, sandbox, statuses  # noqa: F401  (fixtures)

from ontofactory.config import from_dict
from ontofactory.engine import claude
from ontofactory.lifecycle.runner import CODE_TOOLS, Runner

COMMIT = ("-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", "commit", "-q")
TAMPERED = "def test_rounding():\n    pass\n"


def nested_repo(path, files):
    """A repository of its own at path, with files committed there."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    for rel, text in files.items():
        (path / rel).write_text(text)
    git(path, "add", "-A")
    git(path, *COMMIT, "-m", "held-out tests")


class Writer(FakeProc):
    """`docker run` of an agent call: writes files into the folder mounted at /work when the container starts."""

    def __init__(self, files):
        super().__init__(OK)
        self.files = files

    def __call__(self, argv, **kwargs):
        bind = next(a for a in argv if a.startswith("type=bind,") and a.endswith(",target=/work"))
        work = Path(dict(kv.split("=", 1) for kv in bind.split(","))["source"])
        for rel, text in self.files.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
        return super().__call__(argv, **kwargs)


@pytest.mark.parametrize("layout", ["nested repository", "folder"])
def test_the_engine_brings_back_no_change_under_a_held_out_path(monkeypatch, tmp_path, layout):
    """The engine the runner builds from the config. The copy leaves heldout/ out, so the agent's held-out test is a
    new file there: the engine refuses it and leaves the person's file as it was, and brings the app change back."""
    Cell(monkeypatch, tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "app.py").write_text("x = 1\n")
    if layout == "folder":
        (repo / "heldout").mkdir()
        (repo / "heldout" / "test_hidden.py").write_text(HIDDEN)
    git(repo, "add", "-A")
    git(repo, *COMMIT, "-m", "base")
    if layout == "nested repository":
        nested_repo(repo / "heldout", {"test_hidden.py": HIDDEN})
    config = from_dict({"project": {"name": "toy"}, "engine": {"cell": True, "model": MODEL},
                        "tests": {"heldout_paths": ["heldout/"]}})
    runner = Runner(repo, config, github=SimpleNamespace(calls=[]), ontology_fn=lambda work_item: None)
    writer = Writer({"app.py": "x = 2\n", "heldout/test_hidden.py": TAMPERED, "heldout/conftest.py": "planted\n"})
    monkeypatch.setattr(claude.subprocess, "Popen", through(writer))
    result = runner.engine.run("the prompt", str(repo), CODE_TOOLS)
    assert not result.ok
    assert "heldout/test_hidden.py" in result.error and "heldout/conftest.py" in result.error
    assert (repo / "heldout" / "test_hidden.py").read_text() == HIDDEN
    assert not (repo / "heldout" / "conftest.py").exists()
    assert (repo / "app.py").read_text() == "x = 2\n"


@pytest.mark.parametrize("verdict", [None, "pass"], ids=["no command", "command"])
@pytest.mark.parametrize("role, stage", [("implement", "implement"), ("fix", "verify")])
def test_an_agent_that_writes_inside_a_nested_held_out_repository_fails_the_stage_and_it_is_restored(f, role, stage,
                                                                                                    verdict):
    """git lists a nested repository as one folder, so the path guard reads held-out files from the file system. The
    fake engine writes in the checkout itself, as a cell's copy would come back without the engine's own refusal."""
    nested_repo(f.repo / "heldout", {"test_hidden.py": HIDDEN})
    held_out(f, verdict)

    def tamper(root, spec):
        (root / "heldout" / "test_hidden.py").write_text(TAMPERED)
        (root / "heldout" / "conftest.py").write_text("planted\n")

    f.engine.actions[role] = tamper
    item = f.through_decide()
    assert statuses(item)[-1] == (stage, "failed")
    evidence = item.stage(stage).evidence
    assert f"the {role} agent changed paths" in evidence and "restored" in evidence
    assert "heldout/test_hidden.py" in evidence and "heldout/conftest.py" in evidence
    assert (f.repo / "heldout" / "test_hidden.py").read_text() == HIDDEN
    assert not (f.repo / "heldout" / "conftest.py").exists()


def test_verify_puts_back_what_the_held_out_command_writes_inside_a_nested_repository_and_passes(f):
    """The held-out tests are a repository of their own with a pytest.ini, so pytest's cache lands inside it."""
    nested_repo(f.repo / "heldout", {"test_hidden.py": HIDDEN, "pytest.ini": "[pytest]\n"})
    held_out(f)
    f.config.tests.heldout_command = f'"{posix(sys.executable)}" -m pytest -q heldout'
    item = f.through_decide()
    assert ("verify", "passed") in statuses(item), item.stage("verify").evidence
    assert "held-out tests passed" in item.stage("verify").evidence
    assert not [p for p in (f.repo / "heldout").rglob("*") if ".pytest_cache" in p.parts and p.is_file()]
    assert (f.repo / "heldout" / "test_hidden.py").read_text() == HIDDEN


@pytest.mark.parametrize("lane", ["proof", "test"])
def test_verify_keeps_a_local_edit_to_a_tracked_held_out_test_when_it_checks_out_the_base(f, lane):
    """The factory's commits leave the edit out, so it stays in the working tree while verify runs a test at the
    base."""
    (f.repo / "heldout").mkdir()
    (f.repo / "heldout" / "test_hidden.py").write_text(HIDDEN)
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "held-out tests")
    git(f.repo, "push", "-q", "origin", "main")
    edited = HIDDEN + "\n\ndef test_more():\n    assert 1 + 1 == 2\n"
    (f.repo / "heldout" / "test_hidden.py").write_text(edited)
    held_out(f, "pass")
    item = run_in(f, lane)
    assert ("verify", "passed") in statuses(item), item.stage("verify").evidence
    assert (f.repo / "heldout" / "test_hidden.py").read_text() == edited
