"""Held-out tests in cell mode (#60): a person keeps a set of tests out of every agent call, and verify runs them once
after its fix loop passes, so a branch that fits only the tests the agents could read fails there. The agent cell's
copy of the checkout holds no file under [tests] heldout_paths, implement and fix may not change those paths, verify
runs [tests] heldout_command once after the fix loop passed and logs its counts, a held-out failure fails verify for a
person with no fix attempt and no prompt holding its output, config loading refuses both settings without
[engine] cell, and docs/configuration.md documents them."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_engine_cell import Cell, through
from test_engine_claude import MODEL, OK, FakeProc
from test_lifecycle_runner import (  # noqa: F401  (fixtures)
    BAD, committed, f, factory_checkout, git, log_lines, posix, prompts, sandbox, statuses,
)

from ontofactory.config import ConfigError, from_dict, load_config
from ontofactory.engine import claude
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.replay import Inputs, differences, recompute
from ontofactory.lifecycle.runner import CODE_TOOLS, PROMPTS_DIR, Runner

DOC = Path(__file__).resolve().parents[1] / "docs" / "configuration.md"
TEST_LANE = {"lane": "test", "work_type": "chore", "load_graph": False, "abstained": False}
MARKER = "HELD-OUT-OUTPUT-7f3a9c"  # only the held-out tests print it: no prompt may hold it
HIDDEN = "def test_rounding():\n    assert round(2.675, 2) == 2.67\n"  # a held-out test, committed
PRIVATE = "CASES = [(1001, True), (1000, False)]\n"  # held out too, and .gitignore covers it
HELD_OUT_TESTS = (  # [tests] heldout_command: notes whether app/discount.py was fixed when it ran, then reports
    "import pathlib, sys\n"
    "runs, verdict = pathlib.Path(sys.argv[1]), sys.argv[2]\n"
    "code = pathlib.Path('app/discount.py').read_text()\n"
    "with runs.open('a') as out:\n"
    "    out.write(('red' if '>=' in code else 'fixed') + '\\n')\n"
    "if verdict == 'pass':\n"
    "    print('5 passed in 0.05s')\n"
    "else:\n"
    f"    print('FAILED heldout/test_hidden.py::test_rounding - AssertionError: {MARKER}')\n"
    "    print('3 passed, 2 failed in 0.05s')\n"
    "    sys.exit(1)\n")


def held_out(f, verdict=None):
    """Cell mode on and heldout/ held out; given a verdict, [tests] heldout_command runs HELD_OUT_TESTS, which passes
    or fails with it. Returns the file each run of it appends to."""
    f.config.engine.cell = True
    f.config.tests.heldout_paths = ["heldout/"]
    runs, script = f.tmp / "held-out-runs.txt", f.tmp / "scripts" / "held_out.py"
    if verdict:
        script.write_text(HELD_OUT_TESTS)
        f.config.tests.heldout_command = f'"{posix(sys.executable)}" "{posix(script)}" "{posix(runs)}" {verdict}'
    return runs


def held_out_lines(f):
    return [r for r, _ in log_lines(f) if r["kind"] == "decision" and r["rule"] == "held-out"]


def run_in(f, lane):
    """The item through verify and on in a lane. The sandbox's implement leaves the suite red, so one fix runs."""
    if lane == "test":
        f.route = TEST_LANE
        return f.runner().run("LFS-1", issue=1)
    return f.through_decide()


class Lister(FakeProc):
    """`docker run` of an agent call: lists the files of the folder mounted at /work when the container starts."""

    def __init__(self):
        super().__init__(OK)
        self.files = None

    def __call__(self, argv, **kwargs):
        bind = next(a for a in argv if a.startswith("type=bind,") and a.endswith(",target=/work"))
        work = Path(dict(kv.split("=", 1) for kv in bind.split(","))["source"])
        self.files = sorted(p.relative_to(work).as_posix() for p in work.rglob("*") if p.is_file())
        return super().__call__(argv, **kwargs)


def test_the_agent_cells_copy_holds_no_file_under_a_held_out_path(monkeypatch, tmp_path):
    """The engine the runner builds from the config. A held-out file stays out of the copy whether git tracks it or
    not, and a file whose name only starts like a held-out folder goes in."""
    Cell(monkeypatch, tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for rel, text in {"app.py": "print('base')\n", "tests/test_app.py": "def test_app():\n    pass\n",
                      "tests/test_secret.py": HIDDEN, "heldout/test_hidden.py": HIDDEN,
                      "heldout_notes.md": "notes\n"}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", "commit", "-q",
        "-m", "base")
    (repo / "heldout" / "data").mkdir()
    (repo / "heldout" / "data" / "cases.json").write_text("[]\n")  # untracked, and no .gitignore covers it
    config = from_dict({"project": {"name": "toy"}, "engine": {"cell": True, "model": MODEL},
                        "tests": {"heldout_paths": ["heldout/", "tests/test_secret.py"],
                                  "heldout_command": "python -m pytest -q heldout tests/test_secret.py"}})
    runner = Runner(repo, config, github=SimpleNamespace(calls=[]), ontology_fn=lambda work_item: None)
    monkeypatch.setattr(claude.subprocess, "Popen", through(lister := Lister()))
    result = runner.engine.run("the prompt", str(repo), CODE_TOOLS)
    assert result.ok, result.error
    assert lister.files == ["app.py", "heldout_notes.md", "tests/test_app.py"]


@pytest.mark.parametrize("role, stage", [("implement", "implement"), ("fix", "verify")])
def test_an_implement_or_fix_agent_that_writes_under_a_held_out_path_fails_the_stage_and_it_is_restored(f, role,
                                                                                                        stage):
    """A committed held-out test, a held-out file .gitignore covers, and a new file in the held-out folder."""
    (f.repo / ".gitignore").write_text("heldout/private_*.py\n")
    (f.repo / "heldout").mkdir()
    (f.repo / "heldout" / "test_hidden.py").write_text(HIDDEN)
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-q", "-m", "held-out tests")
    (f.repo / "heldout" / "private_cases.py").write_text(PRIVATE)
    held_out(f)

    def tamper(root, spec):
        (root / "heldout" / "test_hidden.py").write_text("def test_rounding():\n    pass\n")
        (root / "heldout" / "private_cases.py").write_text("CASES = []\n")
        (root / "heldout" / "test_planted.py").write_text("def test_planted():\n    pass\n")

    f.engine.actions[role] = tamper
    item = f.through_decide()
    assert statuses(item)[-1] == (stage, "failed")
    evidence = item.stage(stage).evidence
    assert "restored" in evidence and f"the {role} agent changed paths" in evidence
    for rel in ("heldout/test_hidden.py", "heldout/private_cases.py", "heldout/test_planted.py"):
        assert rel in evidence
    assert (f.repo / "heldout" / "test_hidden.py").read_text() == HIDDEN
    assert (f.repo / "heldout" / "private_cases.py").read_text() == PRIVATE
    assert not (f.repo / "heldout" / "test_planted.py").exists()
    assert not [p for p in committed(f) if p.startswith("heldout/")] and f.github.named("pr_create") == []


@pytest.mark.parametrize("lane", ["proof", "test"])
def test_verify_runs_the_held_out_tests_once_after_the_fix_loop_passes_and_logs_their_counts(f, tmp_path, lane):
    """One fix turns the suite green: the held-out tests run once, on the fixed code, and one held-out decision line
    after the last fix line records their counts. Replay recomputes its verdict from what the line records."""
    runs = held_out(f, "pass")
    item = run_in(f, lane)
    assert item.stage("verify").status == "passed", item.stage("verify").evidence
    assert runs.read_text().split() == ["fixed"]
    (line,) = held_out_lines(f)
    assert (line["verdict"], line["acted"], line["counts"]) == ("pass", True, {"passed": 5})
    fixes = [r["seq"] for r, _ in log_lines(f) if r["kind"] == "agent" and r["role"] == "fix"]
    assert fixes and line["seq"] > max(fixes)
    got = recompute(line, Inputs(f.repo, tmp_path / "replay"))
    assert isinstance(got, dict) and differences(got, line) == [], got


def test_a_fix_loop_that_gives_up_runs_no_held_out_tests(f):
    runs = held_out(f, "pass")
    f.prover.proofs = [BAD]
    f.engine.replies["fix"] = "changed the target\nRESULT: fixed"  # and each next verify run still fails
    item = f.through_decide()
    assert statuses(item)[-1] == ("verify", "failed")
    assert len(prompts(f, "fix")) == 2 and not runs.exists() and held_out_lines(f) == []


@pytest.mark.parametrize("lane", ["proof", "test"])
def test_a_held_out_failure_fails_verify_with_no_fix_attempt_and_no_prompt_holds_its_output(f, monkeypatch, lane):
    """Every agent prompt is rendered from the real templates too, with the values that call got. The suite passes
    after one fix, so a second fix attempt is left when the held-out tests fail: none runs."""
    rendered, fill = [], runner_mod.render_template

    def real_template_too(name, values, required=("ontology_brief",), prompts_dir=PROMPTS_DIR):
        rendered.append(fill(name, values, required, PROMPTS_DIR)[0])
        return fill(name, values, required, prompts_dir)

    monkeypatch.setattr(runner_mod, "render_template", real_template_too)
    runs = held_out(f, "fail")
    item = run_in(f, lane)
    assert statuses(item)[-1] == ("verify", "failed")
    evidence = item.stage("verify").evidence
    assert MARKER in evidence and "3 passed, 2 failed" in evidence
    assert runs.read_text().split() == ["fixed"]
    assert len(prompts(f, "fix")) == 1 and item.metrics["fix_attempts"] == 1
    assert "verified_sha" not in item.metrics and f.github.named("pr_create") == []
    (line,) = held_out_lines(f)
    assert (line["verdict"], line["acted"], line["counts"]) == ("fail", True, {"passed": 3, "failed": 2})
    seen = [c.prompt for c in f.engine.calls] + rendered
    assert rendered and not [p for p in seen if MARKER in p]


@pytest.mark.parametrize("engine", ["", "[engine]\ncell = false\n\n"])
@pytest.mark.parametrize("setting", ['heldout_paths = ["heldout/"]', 'heldout_command = "python -m pytest -q heldout"'])
def test_config_loading_refuses_held_out_tests_without_the_agent_cell(tmp_path, engine, setting):
    (tmp_path / ".ontofactory").mkdir()
    (tmp_path / ".ontofactory" / "config.toml").write_text(f"{engine}[tests]\n{setting}\n")
    with pytest.raises(ConfigError) as refused:
        load_config(tmp_path)
    assert setting.split()[0] in str(refused.value) and "[engine] cell" in str(refused.value)


def test_with_the_agent_cell_both_held_out_settings_load(tmp_path):
    (tmp_path / ".ontofactory").mkdir()
    (tmp_path / ".ontofactory" / "config.toml").write_text(
        '[engine]\ncell = true\n\n[tests]\nheldout_paths = ["heldout/"]\n'
        'heldout_command = "python -m pytest -q heldout"\n')
    config = load_config(tmp_path)
    assert (config.tests.heldout_paths, config.tests.heldout_command) == (["heldout/"], "python -m pytest -q heldout")


def test_docs_configuration_documents_both_settings_under_tests():
    """A row for each setting in the [tests] part of the configuration table, whose meaning says something, and
    their rows name the agent cell they need."""
    section, rows = None, {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) >= 4:
            section = cells[0] or section
            rows[cells[1]] = (section, cells[3])
    for key in ("heldout_paths", "heldout_command"):
        section, meaning = rows.get(f"`{key}`", (None, ""))
        assert section == "`[tests]`" and meaning, f"docs/configuration.md has no [tests] row for {key}"
    assert "cell" in rows["`heldout_paths`"][1] + rows["`heldout_command`"][1]
