"""Agent-written code runs only in containers that hold no credential and reach no host .git (docs/DESIGN.md, "Where
agent-written code runs"). The agent cell works on a copy of the checkout, and the engine brings changes back through
one check. In cell mode prove runs in the check cell, and only the trusted tests run on the host, through the
protected [tests] trusted_command. The path guard also covers ignored files under protected paths. A configured
program comes from PATH, never from the current folder."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_engine_cell import Cell, engine
from test_engine_claude import OK, FakeProc
from test_lifecycle_prover import CONTRACTS, toy_repo
from test_lifecycle_runner import f, factory_checkout, git, sandbox, statuses  # noqa: F401  (fixtures)

from ontofactory.config import from_dict
from ontofactory.engine import claude
from ontofactory.lifecycle.runner import CODE_TOOLS, Runner

DOCKER = "C:\\Program Files\\Docker\\docker.exe"
TRUSTED_TEST = "tests/test_roles.py::test_roles"
TRUSTED = f'\nspec.trusted("T1", guards="roles", assumes="the session user\'s roles", test="{TRUSTED_TEST}")\n'
REPO_FILES = {"app.py": "print('base')\n", ".gitignore": ".env\n", "sandbox/.env.example": "SITE_NAME=a\n"}
# what an agent's shell in the cell writes under /work; only app.py and new.py may reach the checkout. GIT~1 comes
# first: in a copy with no .git it is a folder of its own, and on the checkout it is .git's 8.3 name
WRITES = {"app.py": "print('changed')\n", "new.py": "print('new')\n", "GIT~1/config": "[core]\n\tfsmonitor = pwned\n",
          ".GIT/hooks/post-checkout": "pwned\n", "sandbox/.env": "SITE_NAME=$(pwned)\n",
          "factory-runs/attempts.jsonl": "{}\n"}


def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for path, text in REPO_FILES.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", "commit", "-q",
        "-m", "base")
    return repo


def git_files(repo: Path) -> dict[str, str]:
    """sha256 of every file under .git but logs/ and the index, which a stat refresh may rewrite."""
    git_dir = repo / ".git"
    return {p.relative_to(git_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in git_dir.rglob("*") if p.is_file() and p.relative_to(git_dir).parts[0] not in ("logs", "index")}


class Container(FakeProc):
    """`docker run` of an agent call: at launch it writes WRITES, and a link to a folder outside, into the folder mounted
    at /work, as an agent's shell would, and records every bind mount and whether its folder held a .git."""

    def __init__(self, outside: Path):
        super().__init__(OK)
        self.outside, self.mounted, self.saw_git = outside, [], []

    def __call__(self, argv, **kwargs):
        binds = [arg for arg in argv if arg.startswith("type=bind,")]
        self.mounted = [dict(kv.split("=", 1) for kv in bind.split(",") if "=" in kv) for bind in binds]
        self.saw_git = [m["source"] for m in self.mounted if (Path(m["source"]) / ".git").exists()]
        work = Path(next(m["source"] for m in self.mounted if m["target"] == "/work"))
        for rel, text in WRITES.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
        link(self.outside, work / "linked")
        return super().__call__(argv, **kwargs)


def through(fake):
    """Popen that hands `docker run` to fake and runs every other program, git among them, for real."""
    real = subprocess.Popen
    return lambda argv, **kwargs: fake(argv, **kwargs) if argv[0] == DOCKER else real(argv, **kwargs)


def link(target: Path, at: Path) -> None:
    """A directory link at `at`: a junction on Windows, which needs no privilege, else a symbolic link."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        os.symlink(target, at, target_is_directory=True)


@pytest.mark.skipif(os.name != "nt", reason="PATHEXT and the current-folder lookup are Windows only")
def test_a_configured_program_comes_from_path_and_never_from_the_current_folder(tmp_path, monkeypatch):
    """Windows looks in the current folder before PATH (NeedCurrentDirectoryForExePath), and the factory may run in a
    folder an agent wrote, so a planted tool.bat there must not stand in for the tool on PATH."""
    from ontofactory.lifecycle.runner import resolve_program

    on_path, here = tmp_path / "bin", tmp_path / "here"
    on_path.mkdir()
    here.mkdir()
    (on_path / "tool.exe").write_bytes(b"")
    (here / "tool.bat").write_text("@echo an agent wrote this\n")
    (here / "only.bat").write_text("@echo an agent wrote this\n")
    monkeypatch.setenv("PATH", str(on_path))
    monkeypatch.setenv("PATHEXT", ".EXE;.BAT")
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.chdir(here)
    found = resolve_program(["tool", "-x"])
    assert os.path.normcase(found[0]) == os.path.normcase(str(on_path / "tool.exe")) and found[1:] == ["-x"]
    with pytest.raises(FileNotFoundError):
        resolve_program(["only"])  # on no PATH folder: the current folder is never the fallback


def test_the_agent_cell_works_on_a_copy_with_no_git_and_only_the_agents_own_changes_come_back(monkeypatch, tmp_path):
    Cell(monkeypatch, tmp_path)
    repo, outside = checkout(tmp_path), tmp_path / "outside"
    outside.mkdir()
    (outside / "key.pem").write_text("a key outside the checkout\n")
    before = git_files(repo)
    monkeypatch.setattr(claude.subprocess, "Popen", through(container := Container(outside)))
    result = engine().run("the prompt", repo, CODE_TOOLS)
    assert container.saw_git == []  # no folder the container got holds a .git
    assert git_files(repo) == before  # nothing reached .git, by a case variant or the 8.3 name either
    assert (repo / "app.py").read_text() == "print('changed')\n" and (repo / "new.py").read_text() == "print('new')\n"
    assert not (repo / "sandbox" / ".env").exists()  # a new file git ignores stays in the copy
    assert not (repo / "factory-runs").exists() and not (repo / "linked").exists()
    assert result.ok is False
    for refused in (".GIT/hooks/post-checkout", "GIT~1/config", "linked"):
        assert refused in result.error


def test_the_agent_container_ends_itself_at_the_time_limit_so_a_killed_runner_leaves_none_running(monkeypatch,
                                                                                                 tmp_path):
    Cell(monkeypatch, tmp_path)
    monkeypatch.setattr(claude.subprocess, "Popen", through(proc := FakeProc(OK)))
    engine().run("p", checkout(tmp_path), CODE_TOOLS, timeout=300)
    (argv, _), = proc.calls
    command = argv[argv.index(claude.CELL_IMAGE) + 1:]
    assert command[:3] == ["timeout", "-s", "KILL"] and int(command[3]) > 300 and command[4:6] == ["sh", "-c"]


def test_an_agent_cannot_plant_or_change_an_ignored_file_under_a_protected_path(f):
    """test-app.sh and deploy.sh read sandbox/.env, which .gitignore covers, so git status never lists it."""
    (f.repo / ".gitignore").write_text(".env\n*.local\n")
    (f.repo / "sandbox").mkdir()
    (f.repo / "sandbox" / ".env.example").write_text("SITE_NAME=a\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "a sandbox with an ignored .env")
    (f.repo / "sandbox" / ".env").write_text("SITE_NAME=a\n")  # what the scripts copy from .env.example
    f.config.project.protected_paths = ["sandbox/"]

    def plant(root, spec):
        (root / "sandbox" / ".env").write_text("SITE_NAME=$(touch pwned)\n")
        (root / "sandbox" / "extra.local").write_text("touch pwned\n")

    f.engine.actions["implement"] = plant
    item = f.through_decide()
    assert statuses(item)[-1] == ("implement", "failed")
    evidence = item.stage("implement").evidence
    assert "sandbox/.env" in evidence and "sandbox/extra.local" in evidence
    assert (f.repo / "sandbox" / ".env").read_text() == "SITE_NAME=a\n"
    assert not (f.repo / "sandbox" / "extra.local").exists()


def test_in_cell_mode_prove_runs_in_the_check_cell_and_only_the_trusted_tests_run_on_the_host(tmp_path, monkeypatch):
    repo = checkout(tmp_path)
    spec = toy_repo(repo, ">")
    (spec / "contracts.py").write_text(CONTRACTS + TRUSTED)
    py = Path(sys.executable).as_posix()
    config = from_dict({"project": {"name": "toy"}, "engine": {"cell": True},
                        "tests": {"trusted_command": f'"{py}" one_test.py {{test}}'}})
    runner = Runner(repo, config, engine=SimpleNamespace(), github=SimpleNamespace(calls=[]),
                    ontology_fn=lambda work_item: None)
    monkeypatch.setattr(claude, "docker_cli", lambda: DOCKER)
    calls, copies, real = [], [], subprocess.run

    def run(argv, **kwargs):
        argv = list(argv)
        if Path(argv[0]).stem.lower() == "git":  # the copy lists the checkout's files with git
            return real(argv, **kwargs)
        calls.append(argv)
        proof = {"receipt": {"proved": 1}, "receipt_md": "## Receipt\n", "mutation_score": 1.0}
        if argv[:2] == [DOCKER, "run"]:
            binds = [dict(kv.split("=", 1) for kv in a.split(",") if "=" in kv) for a in argv if a.startswith("type=")]
            copies.extend((b["source"], (Path(b["source"]) / ".git").exists()) for b in binds if b["target"] == "/work")
            options = json.loads(argv[-1])
            out = [TRUSTED_TEST] if options.get("list_trusted") else proof
        elif any("prove_main" in a for a in argv):  # prove on the host, as before cell mode
            out = proof
        else:  # the trusted test, through [tests] trusted_command
            return SimpleNamespace(returncode=0, stdout="1 passed in 0.01s\n", stderr="")
        return SimpleNamespace(returncode=0, stdout=json.dumps(out) + "\n", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    proof = runner.prover.prove(spec)
    docker = [c for c in calls if c[:2] == [DOCKER, "run"]]
    host = [c for c in calls if c[:2] != [DOCKER, "run"]]
    assert len(docker) == 2 and proof.receipt == {"proved": 1}
    for argv in docker:
        pairs = list(zip(argv, argv[1:]))
        assert ("--network", "none") in pairs and "--read-only" in argv and claude.CHECK_IMAGE in argv
        assert all(b.endswith(",readonly") for a, b in pairs if a == "--mount" and b.startswith("type=bind,"))
        assert not [b for a, b in pairs if a == "--env" and not b.startswith(("HOME=", "PYTHONDONTWRITEBYTECODE="))]
    assert copies and not any(has_git for _, has_git in copies)
    assert all(os.path.normcase(source) != os.path.normcase(str(repo)) for source, _ in copies)
    assert host == [[py, "one_test.py", TRUSTED_TEST]]
    assert json.loads(docker[1][-1])["trusted_results"] == {TRUSTED_TEST: ["passed", "1 passed in 0.01s"]}


def test_prove_lists_the_trusted_tests_and_takes_the_hosts_results_for_them(tmp_path, monkeypatch, capsys):
    from ontofactory.lifecycle.runner import prove_main, prove_spec

    repo = tmp_path / "repo"
    repo.mkdir()
    spec = toy_repo(repo, ">")
    (spec / "contracts.py").write_text(CONTRACTS + TRUSTED)
    monkeypatch.setattr(sys, "argv", ["prove", str(spec), str(repo), json.dumps({"list_trusted": True})])
    prove_main()
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == [TRUSTED_TEST]
    proof = prove_spec(spec, repo, trusted_results={TRUSTED_TEST: ["failed", "1 failed in 0.01s"]})
    assert proof.failed_tests == [f"T1 {TRUSTED_TEST}: failed 1 failed in 0.01s"]
    assert prove_spec(spec, repo, trusted_results={}).failed_tests[0].startswith(f"T1 {TRUSTED_TEST}: not run")
