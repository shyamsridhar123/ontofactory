"""Held-out tests (#60) past the acceptance tests in test_heldout_tests.py: the default repository tests ignore
[tests] heldout_paths, so a held-out failure reaches no fix prompt; no prompt names a held-out path; the agent cell's
copy and the prove cell's copy leave the held-out paths out, matched as literal paths, without case on Windows only;
verify fails for a person when code it ran changed a held-out file before the held-out tests ran; config loading
refuses a held-out path that the path guard could not match; and replay judges a held-out line from the exit code and
counts it records."""

import os
import sys

import pytest
from test_engine_cell import checkout
from test_heldout_tests import PRIVATE, held_out, held_out_lines
from test_lifecycle_prover import toy_repo
from test_lifecycle_runner import f, factory_checkout, git, posix, sandbox, statuses  # noqa: F401  (fixtures)
from test_replay import BASE, replay, write

from ontofactory.config import ConfigError, from_dict
from ontofactory.engine import claude
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.runner import PROMPTS_DIR, PddProver

TAMPER = (  # [tests] command: agent-written code that rewrites an ignored held-out file, then the sandbox's suite
    "import pathlib, runpy, sys\n"
    "pathlib.Path('heldout/private_cases.py').write_text('CASES = []\\n')\n"
    "runpy.run_path(sys.argv[1], run_name='__main__')\n")


def test_the_default_suite_ignores_held_out_paths(f):
    """With [tests] command empty, verify runs this interpreter's pytest from the repository root, which would collect
    a held-out folder, and a failure there would reach the fix agent as a failing test."""
    f.config.engine.cell, f.config.tests.command, f.config.tests.heldout_paths = True, "", ["heldout/"]
    for rel, text in {"tests/test_ok.py": "def test_ok():\n    pass\n",
                      "heldout/test_hidden.py": "def test_hidden():\n    assert False, 'HELD-OUT-7f3a9c'\n"}.items():
        (f.repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (f.repo / rel).write_text(text)
    passed, summary, shown, detail, _ = f.runner()._repo_tests()
    assert passed and "1 passed" in summary and "HELD-OUT" not in summary + detail, summary


def test_no_prompt_names_a_held_out_path(f, monkeypatch):
    """The path guard's note and the test command note leave the held-out paths out, so no agent learns where the
    tests it cannot see live; the guard still refuses them. Every prompt is rendered from the real templates too."""
    rendered, fill = [], runner_mod.render_template

    def real_template_too(name, values, required=("ontology_brief",), prompts_dir=PROMPTS_DIR):
        rendered.append(fill(name, values, required, PROMPTS_DIR)[0])
        return fill(name, values, required, prompts_dir)

    monkeypatch.setattr(runner_mod, "render_template", real_template_too)
    held_out(f, "pass")
    f.config.tests.command = ""  # the default suite, run with --ignore=heldout/
    item = f.through_decide()
    seen = [c.prompt for c in f.engine.calls] + rendered
    assert rendered and [c.name for c in f.engine.calls if c.name == "fix"]
    assert not [p for p in seen if "heldout" in p.lower()]
    assert "heldout/" in f.runner()._code_rules(item)["forbidden"]


def test_verify_fails_for_a_person_when_code_it_ran_changed_a_held_out_file(f):
    """Code that verify runs on the host can reach the held-out files. Here the repository tests rewrite an ignored
    held-out data file: verify fails before the held-out tests run, and names the file."""
    (f.repo / ".gitignore").write_text("heldout/private_*.py\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "ignore the private cases")
    (f.repo / "heldout").mkdir()
    (f.repo / "heldout" / "private_cases.py").write_text(PRIVATE)
    runs = held_out(f, "pass")
    (tamper := f.tmp / "scripts" / "tamper.py").write_text(TAMPER)
    f.config.tests.command = f'"{posix(sys.executable)}" "{posix(tamper)}" "{posix(f.tmp / "scripts" / "suite.py")}"'
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    evidence = item.stage("verify").evidence
    assert "heldout/private_cases.py" in evidence and "changed" in evidence, evidence
    assert not runs.exists() and held_out_lines(f) == [] and "verified_sha" not in item.metrics


def test_the_cells_copy_matches_held_out_paths_as_literal_paths(tmp_path):
    """A bracket in a held-out path is no pattern: tests/test_[a].py leaves out that file and not tests/test_a.py. On
    Windows a held-out path matches without case, as the path guard compares paths there."""
    repo, work = checkout(tmp_path), tmp_path / "work"
    for rel in ("tests/test_[a].py", "tests/test_a.py", "heldout/test_hidden.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("def test():\n    pass\n")
    work.mkdir()
    copied = claude.copy_checkout(repo, work, ["tests/test_[a].py", "HeldOut/"])
    assert sorted(copied) == ["app.py", *([] if os.name == "nt" else ["heldout/test_hidden.py"]), "tests/test_a.py"]


def test_the_prove_cells_copy_leaves_held_out_paths_out(tmp_path, monkeypatch):
    """contracts.py and the code it checks are agent-written and run in the prove cell, and what they print can reach
    the fix prompt, so the prove cell gets no held-out file either."""
    spec = toy_repo(tmp_path, ">")
    (tmp_path / "heldout").mkdir()
    (tmp_path / "heldout" / "test_hidden.py").write_text("def test_hidden():\n    pass\n")
    git(tmp_path, "init", "-q")
    seen = []

    def cell(self, docker, work, spec_rel, options):
        seen.append(sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file()))
        return {"receipt": {}, "receipt_md": ""}

    monkeypatch.setattr(claude, "docker_cli", lambda: "docker")
    monkeypatch.setattr(PddProver, "_in_cell", cell)
    PddProver(tmp_path, cell=True, heldout_paths=["heldout/"]).prove(spec)
    assert len(seen) == 1 and "toy/discount.py" in seen[0] and not [p for p in seen[0] if p.startswith("heldout/")]


@pytest.mark.parametrize("path", ["./heldout/", "heldout\\", "/srv/heldout/", "C:/heldout/", "", ".", "heldout//x.py",
                                  "heldout/../secret.py", "tests/test_*.py", "tests/test_[a].py"])
def test_config_loading_refuses_a_held_out_path_the_path_guard_cannot_match(path):
    """The path guard compares paths from the repository root as written, so ./heldout/ would hide the files from the
    agent cell, which git normalizes, and leave them unguarded; an empty path or . would empty the whole copy."""
    with pytest.raises(ConfigError, match="heldout_paths"):
        from_dict({"engine": {"cell": True}, "tests": {"heldout_paths": [path]}})


def test_replay_judges_a_held_out_line_from_its_exit_code_and_counts(tmp_path, capsys):
    """Replay runs no held-out test. A run that exited 0 with no test passed fails, as verify judges the repository
    tests, and so does one that never started. A line whose fields have other types than the runner writes is a
    mismatch, never a crash or a pass."""
    def held_out_line(verdict, exit_code, counts):
        return {"kind": "decision", "rule": "held-out", "verdict": verdict, "acted": True, "rule_version": 1,
                "commit": BASE, "exit_code": exit_code, "counts": counts}

    log = write(tmp_path / "attempts.jsonl", held_out_line("pass", 0, {"passed": 5}),
                held_out_line("fail", 1, {"passed": 3, "failed": 2}), held_out_line("fail", None, None),
                held_out_line("pass", 1, {"passed": 3, "failed": 2}),  # a forged verdict
                held_out_line("pass", 0, {}),  # exited 0, but no test ran
                held_out_line("pass", False, {"passed": 5}), held_out_line("pass", 0, ["passed"]),
                held_out_line("pass", 0, {"passed": "5"}))
    assert replay(tmp_path, log) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[:5] == ["1 match", "2 match", "3 match", "4 MISMATCH verdict fail (recorded pass)",
                       "5 MISMATCH verdict fail (recorded pass)"]
    assert [line.split()[:3] for line in out[5:]] == [[str(n), "MISMATCH", "held-out:"] for n in (6, 7, 8)]
