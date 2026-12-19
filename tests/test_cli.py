"""The ontofactory command line, run in-process against fixture repositories.

Component calls are real: ontology build over the fixture Frappe app, the local router, the pdd
engine on a toy spec. plan and run use a real Runner and a real git repository with the engine,
GitHub, router and ontology swapped for fakes, so no agent, gh or network call happens.
"""

import argparse
import importlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import ontofactory.lifecycle.runner as runner_mod
from ontofactory.ast_index import CodeGraph
from ontofactory.cli import main, parser
from ontofactory.engine.claude import parse_stream
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle.model import Item, Stage, load, save_items
from ontofactory.router.contract import Answer, RoutingDecision

APP = Path(__file__).parent / "fixtures" / "frappe_app"
STREAM = (Path(__file__).parent / "fixtures" / "engine" / "claude_stream_ok.jsonl").read_bytes()  # R1, a counted call
COMMANDS = ("index", "ontology", "catalog", "infer", "route", "plan", "prove", "receipt", "brief", "run", "metrics",
            "check")
APPROVER = "sandbox-operator (simulated Larkspur approver)"


def cli(capsys, *argv):
    code = main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def write_config(repo: Path, text: str) -> Path:
    (repo / ".ontofactory").mkdir(parents=True, exist_ok=True)
    (repo / ".ontofactory" / "config.toml").write_text(text, encoding="utf-8")
    return repo


@pytest.fixture
def app_repo(tmp_path, monkeypatch):
    """The fixture Frappe app as a repo; [tools] graphify points nowhere, so the code graph uses pyast."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "cache"))  # the router model cache stays in tmp
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    repo = tmp_path / "repo"
    shutil.copytree(APP, repo / "frappe_app")
    missing = (tmp_path / "missing" / "graphify.exe").as_posix()
    return write_config(repo, f"""
[ontology]
doctype_sources = ["frappe_app"]
code_paths = ["frappe_app"]
graph_paths = ["frappe_app"]

[pdd]
specs_dir = "frappe_app/specs"

[router]
backend = "local"

[tools]
graphify = "{missing}"
""")


# ---------------------------------------------------------------- parser
def test_help_lists_every_command(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    out = capsys.readouterr().out
    assert stop.value.code == 0
    for name in COMMANDS:
        assert f"\n    {name} " in out


def test_the_readme_documents_every_command():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.split("\n## Commands\n", 1)[1].split("\n## ", 1)[0]
    sub = next(a for a in parser()._actions if isinstance(a, argparse._SubParsersAction))
    missing = [name for name in sub.choices if not re.search(rf"^`{name}[` ]", section, re.M)]
    assert missing == []


@pytest.mark.parametrize("argv", [
    ["index"], ["ontology", "stats"], ["route", "x"], ["plan", "LFS-1"], ["prove", "LFS-1"],
    ["receipt", "LFS-1"], ["brief", "x"], ["run", "LFS-1"], ["metrics"],
    ["catalog", "dump", "--name", "n", "--dsn", "sqlite:x"], ["infer", "normalize", "--name", "n"],
])
def test_every_command_takes_repo(argv):
    args = parser().parse_args([*argv, "--repo", "some/repo"])
    assert args.command == argv[0] and args.repo == "some/repo" and callable(args.func)


def test_a_bad_config_is_a_usage_error(tmp_path, capsys):
    write_config(tmp_path, "[tool]\ngraphify = 'x'\n")
    code, _, err = cli(capsys, "metrics", "--repo", tmp_path)
    assert code == 2 and "unknown section [tool]" in err


@pytest.mark.parametrize("damage, error", [(lambda raw: raw + b"{", "does not end with a newline"),
                                           (lambda raw: raw.replace(b'"seq":1,', b'"seq":2,'), "hash chain is broken")],
                         ids=["cut-off-line", "wrong-seq"])
def test_metrics_counts_merged_items_as_unknown_when_it_cannot_read_the_factory_log(tmp_path, capsys, damage, error):
    """A factory log that attempts.read refuses changes no other figure in the summary. Every merged item counts as
    unknown, and factory_log_error gives the reason."""
    record = tmp_path / runner_mod.RECORD_FILE
    save_items(record, [Item(id="LFS-1", pr_url="https://github.com/o/r/pull/3", stages=[Stage("merge", "passed")],
                             metrics={"agent_cost_usd": 1.25})])
    log = record.parent / runner_mod.LOG_FILE
    attempts.append(log, dict(ts="2026-11-26T09:00:00+00:00", item="LFS-1", sha="b" * 40, ontofactory_commit="1" * 40,
                              kind="human", action="approval", approver_kind="simulated", active_minutes=0,
                              by=APPROVER))
    code, out, err = cli(capsys, "metrics", "--repo", tmp_path)
    assert code == 0, err
    intact = json.loads(out)["summary"]
    assert (intact["merged_by_approver"]["simulated"], intact["factory_log_error"]) == (1, None)

    log.write_bytes(damage(log.read_bytes()))
    code, out, err = cli(capsys, "metrics", "--repo", tmp_path)
    assert code == 0, err
    broken = json.loads(out)["summary"]
    assert broken.pop("merged_by_approver") == {"person": 0, "simulated": 0, "agent": 0, "unknown": 1}
    assert error in broken.pop("factory_log_error")
    assert broken == {k: v for k, v in intact.items() if k not in ("merged_by_approver", "factory_log_error")}


def test_metrics_keeps_its_summary_when_the_factory_log_is_broken(tmp_path, capsys):
    """#57: the fingerprints come from the factory log. A log whose hash chain is broken leaves only an error under
    fingerprints, and metrics still prints the summary of the record."""
    write_config(tmp_path, '[project]\ngithub = "o/r"\n')
    (tmp_path / "factory-runs").mkdir()
    (tmp_path / "factory-runs" / "attempts.jsonl").write_text('{"seq": 2}\n', encoding="utf-8")
    code, out, _ = cli(capsys, "metrics", "--repo", tmp_path)
    report = json.loads(out)
    assert code == 0 and report["summary"]["items"] == 0
    assert list(report["fingerprints"]) == ["error"] and "hash chain is broken" in report["fingerprints"]["error"]


# ---------------------------------------------------------------- code graph and ontology
def test_index_uses_the_configured_graphify_path_then_falls_back_to_pyast(app_repo, capsys):
    code, out, _ = cli(capsys, "index", "--repo", app_repo)
    assert code == 0
    assert out.startswith("code graph: pyast ")
    assert "note: graphify not used:" in out and "missing" in out
    graph = CodeGraph.load(app_repo / ".ontofactory" / "cache" / "code-graph.json")
    assert graph.backend == "pyast"
    assert {"src": "frappe_app.handlers.check_discount", "rel": "calls",
            "dst": "frappe_app.handlers.required_approval", "confidence_label": "EXTRACTED"} in graph.edges


def test_index_without_graph_paths_says_what_to_set(tmp_path, capsys):
    code, _, err = cli(capsys, "index", "--repo", tmp_path)
    assert code == 2 and "[ontology] graph_paths is empty" in err


def test_ontology_build_then_stats_and_validate_read_the_saved_file(app_repo, capsys):
    code, _, err = cli(capsys, "ontology", "stats", "--repo", app_repo)
    assert code == 2 and "ontofactory ontology build" in err

    code, out, _ = cli(capsys, "ontology", "build", "--repo", app_repo)
    built = json.loads(out)
    assert code == 0 and built["problems"] == 0
    assert built["code_graph"].startswith("pyast ")
    assert built["classes"]["Entity"] >= 2 and built["relations"]["calls"] >= 1
    assert (app_repo / ".ontofactory" / "ontology.json").is_file()

    code, out, _ = cli(capsys, "ontology", "stats", "--repo", app_repo)
    stats = json.loads(out)
    assert code == 0 and (stats["nodes"], stats["edges"]) == (built["nodes"], built["edges"])

    code, out, _ = cli(capsys, "ontology", "validate", "--repo", app_repo)
    assert code == 0 and out.strip() == f"0 problem(s) in {built['nodes']} nodes and {built['edges']} edges"


def test_validate_fails_on_a_saved_ontology_with_a_bad_triple(app_repo, capsys):
    path = app_repo / ".ontofactory" / "ontology.json"
    path.write_text(json.dumps({"version": 1, "nodes": [
        {"id": "Role:Sales User", "cls": "Role"}, {"id": "Field:Sales Order.customer", "cls": "Field",
                                                   "props": {"doctype": "Sales Order", "fieldname": "customer"}}],
        "edges": [{"src": "Role:Sales User", "rel": "canRead", "dst": "Field:Sales Order.customer"}]}))
    code, out, _ = cli(capsys, "ontology", "validate", "--repo", app_repo)
    assert code == 1 and "(Role, canRead, Field) is not an allowed triple" in out


def test_brief_builds_in_memory_until_an_ontology_is_saved(app_repo, capsys):
    code, out, err = cli(capsys, "brief", "--repo", app_repo, "Field orders with big discounts need approval")
    assert code == 0 and "building the ontology in memory" in err
    assert out.startswith("Ontology brief") and "- Field Order (module Field Sales, submittable)" in out
    assert "frappe_app.handlers.check_discount on Field Order.validate" in out

    cli(capsys, "ontology", "build", "--repo", app_repo)
    code, saved, err = cli(capsys, "brief", "--repo", app_repo, "--max-tokens", "60",
                           "Field orders with big discounts need approval")
    assert code == 0 and "in memory" not in err and "of 60 tokens" in err
    assert len(saved.strip()) <= 60 * 4 and saved.startswith("Ontology brief")


def test_route_prints_the_decision_from_the_issue_text_alone(app_repo, capsys, monkeypatch):
    """route routes as the factory does, on the issue text alone: it reads and builds no ontology, prints no
    concepts and takes no --ontology. The Auditor role in the text sets no lane, so the keyword rule's test stands."""
    monkeypatch.setattr(runner_mod, "repo_ontology", lambda *a, **k: pytest.fail("route builds no ontology"))
    text = "Field orders with a discount above 10% need a Field Sales Manager to approve"
    code, out, _ = cli(capsys, "route", "--repo", app_repo, "--id", "FO-2", text)
    lines = out.splitlines()
    assert code == 0 and lines[0].startswith("FO-2: lane ") and lines[0].endswith("backend local")
    assert [line.split(":")[0].strip() for line in lines[1:4]] == ["work_type", "lane", "touches_money_or_access"]
    assert "reasons:" in out and "concepts" not in out and "DocType:" not in out

    code, out, _ = cli(capsys, "route", "--repo", app_repo, "--json", text)
    data = json.loads(out)
    assert set(data) == {"route", "decision"} and "concepts" not in data["decision"]["provenance"]
    assert set(data["route"]) == {"lane", "work_type", "load_graph", "abstained", "backend", "probabilities"}
    assert data["route"]["lane"] in ("proof", "test", "human") and data["route"]["backend"] == "local"

    code, out, _ = cli(capsys, "route", "--repo", app_repo, "Rename the Auditor column in the list view")
    assert code == 0 and out.splitlines()[0].startswith("CLI-1: lane test (set by keyword)")
    with pytest.raises(SystemExit):
        parser().parse_args(["route", "x", "--ontology", "saved.json"])


# ---------------------------------------------------------------- proof
CONTRACTS = '''
from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="{package}.discount:needs_approval", item="T-1")
spec.domain(discount_bp=finite(range(0, 2001)))


@spec.ensures("C1", requirement="R1", text="above 10% needs approval")
def c1(discount_bp, result):
    return result == (discount_bp > 1000)
'''


def toy_repo(tmp_path: Path, op: str, crosshair: str = "") -> Path:
    """A repo with one pure function and its spec. The package name is unique per test because
    prove imports the target in this process."""
    package = f"toy_{tmp_path.name}"
    (tmp_path / package).mkdir(exist_ok=True)
    (tmp_path / package / "__init__.py").write_text("")
    (tmp_path / package / "discount.py").write_text(f"def needs_approval(discount_bp):\n"
                                                     f"    return discount_bp {op} 1000\n")
    spec = tmp_path / "specs" / "T-1"
    spec.mkdir(parents=True, exist_ok=True)
    (spec / "intent.md").write_text("## Requirements\n- R1: a discount above 10% needs approval\n\n"
                                    "## Intent map\n- R1 -> C1\n")
    (spec / "contracts.py").write_text(CONTRACTS.format(package=package))
    tools = f'\n[tools]\ncrosshair = "{crosshair}"\n' if crosshair else ""
    return write_config(tmp_path, f'[approval]\napprover = "{APPROVER}"\n{tools}')


def test_prove_reports_proved_clauses_and_exits_zero(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">")
    code, out, _ = cli(capsys, "prove", "T-1", "--repo", repo)
    assert code == 0
    assert out.splitlines()[0] == ("T-1: clauses 1 proved, 0 checked, 0 trusted, 0 uncovered; requirements 1 proved, "
                                   "0 checked, 0 trusted, 0 uncovered, 0 refuted; mutation score 1.00")


def test_prove_lists_a_counterexample_and_exits_one(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">=")
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", repo)  # --ci with no item proves every spec
    assert code == 1
    assert out.startswith("T-1: clauses 0 proved") and "problem: refuted C1 (R1)" in out and "discount_bp" in out


def test_prove_needs_an_item_or_ci(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">")
    code, _, err = cli(capsys, "prove", "--repo", repo)
    assert code == 2 and "--ci" in err
    code, _, err = cli(capsys, "prove", "T-9", "--repo", repo)
    assert code == 2 and "specs/T-9/intent.md" in err


def test_prove_ci_passes_when_there_is_no_spec_yet(tmp_path, capsys):
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", tmp_path)
    assert code == 0 and "nothing to prove" in out


@pytest.mark.parametrize("names", [[], ["SALE-1", "T-1"], ["T-1"]])
def test_mixed_ci_reports_both_items_without_running_legacy_python(tmp_path, capsys, names, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    repo = toy_repo(checkout, ">")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    with (repo / ".ontofactory/config.toml").open("a") as f:
        f.write('\n[pdd]\nbend_items = ["SALE-1"]\n')
    monkeypatch.setattr(runner_mod, "prove_spec", lambda *a, **k: pytest.fail("ran legacy proof on host"))
    code, out, _ = cli(capsys, "prove", "--ci", *names, "--repo", repo)
    assert code == 1
    assert "SALE-1: Bend verification is required; missing specs/SALE-1/bend.json" in out.splitlines()
    assert ("T-1: could not prove: CliError: legacy Python verification not run: no isolated legacy prover "
            "for a Bend checkout") in out.splitlines()


def test_prove_ci_reports_a_spec_that_cannot_load_and_still_proves_the_others(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">")
    broken = repo / "specs" / "T-0"
    shutil.copytree(repo / "specs" / "T-1", broken)
    contracts = broken / "contracts.py"
    contracts.write_text(contracts.read_text().replace(f"toy_{tmp_path.name}.discount", "no_such_package.discount"))
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", repo)
    lines = out.splitlines()
    assert code == 1
    assert lines[0].startswith("T-0: could not prove: ModuleNotFoundError")
    assert lines[1].startswith("T-1: clauses 1 proved")


def test_receipt_writes_the_pr_body_section_with_the_sandbox_note(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">")
    code, out, err = cli(capsys, "receipt", "T-1", "--repo", repo)
    written = (repo / "specs" / "T-1" / "receipt.md").read_text(encoding="utf-8")
    assert code == 0 and out == written and "receipt.md" in err
    assert written.startswith("## Receipt") and f"simulated: {APPROVER}" in written
    assert "| R1 | a discount above 10% needs approval | C1 | proved |" in written
    evidence = json.loads((repo / "specs" / "T-1" / "receipt.json").read_text(encoding="utf-8"))
    assert evidence["spec_hash"] == runner_mod.spec_hash(repo / "specs" / "T-1")
    assert evidence["clauses"] == [{"clause": "C1", "status": "proved", "method": "exhaustive", "inputs_checked": 2001}]
    assert "decision card changed" not in written  # no cards, nothing rewritten


def test_the_receipt_flags_a_requirement_a_decision_card_rewrote_for_the_issue_author(tmp_path, capsys):
    """gates/MISSION.md, phase 2 (LFS-1: D7 replaced R13's date, and the receipt still showed R13 as trusted). The
    receipt lists each requirement whose card a person answered with something other than the recommended option, so
    the issue author, not the approver of record, can accept the change; the requirement's evidence row stays."""
    repo = toy_repo(tmp_path, ">")
    (repo / "specs" / "T-1" / "decision-cards.md").write_text(
        "# Decision cards: T-1\n\n## D1: Does exactly 10.00% need approval?\n\nRequirement: R1\n\nOptions:\n"
        "- A. No, only above 10.00% (recommended). Consequence: 1000 bp needs no approval.\n"
        "- B. Above 9% instead. Consequence: the threshold moves.\n\n"
        "Answer: B. Approval from 9% | as Finance asked\nApproved by: sandbox-operator\n", encoding="utf-8")
    code, out, _ = cli(capsys, "receipt", "T-1", "--repo", repo)
    assert code == 0 and "| R1 | a discount above 10% needs approval | C1 | proved |" in out
    section = out.split("### Requirements a decision card changed\n", 1)[1].split("\n### ", 1)[0]
    assert "The issue author accepts each change below" in section
    assert ("| R1 | a discount above 10% needs approval | D1 | B. Approval from 9% \\| as Finance asked | the answer "
            "picks option B, not the recommended option A |") in section


def approve(repo: Path, item: str = "T-1", answer: str = "A") -> None:
    """What decide leaves behind: answered cards and the frozen spec hash."""
    spec = repo / "specs" / item
    (spec / "decision-cards.md").write_text(
        f"# Decision cards: {item}\n\n## D1: Does exactly 10% need approval?\n\nAnswer: {answer}\n"
        f"Approved by: {APPROVER}\n", encoding="utf-8")
    (spec / "approved.sha256").write_text(runner_mod.spec_hash(spec) + "\n", encoding="utf-8")


def test_prove_ci_fails_on_open_cards_and_on_a_spec_changed_after_approval(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">")
    code, out, _ = cli(capsys, "prove", "T-1", "--repo", repo)
    assert code == 0  # a local prove does not need approvals yet
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", repo)
    assert code == 1 and "problem: decision-cards.md does not exist" in out and "no approved.sha256" in out

    approve(repo)
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", repo)
    assert code == 0 and "problem" not in out

    approve(repo, answer="")
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", repo)
    assert code == 1 and "problem: card 1 (Does exactly 10% need approval?): no answer" in out

    approve(repo)
    contracts = repo / "specs" / "T-1" / "contracts.py"
    contracts.write_text(contracts.read_text() + "\n# pushed after the approval\n")
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", repo)
    assert code == 1 and "problem: the spec changed after it was approved" in out


def test_prove_ci_reports_a_spec_without_intent_and_still_proves_the_others(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">")
    (repo / "specs" / "AAA-0").mkdir()
    (repo / "specs" / "AAA-0" / "contracts.py").write_text("# no intent.md next to me\n")
    code, out, _ = cli(capsys, "prove", "--ci", "--repo", repo)
    lines = out.splitlines()
    assert code == 1
    assert lines[0].startswith("AAA-0: could not prove: CliError: no ") and "intent.md" in lines[0]
    assert lines[1].startswith("T-1: clauses 1 proved")


def test_symbolic_method_uses_the_configured_crosshair_path(tmp_path, capsys):
    repo = toy_repo(tmp_path, ">", crosshair=(tmp_path / "missing" / "crosshair.exe").as_posix())
    code, out, _ = cli(capsys, "receipt", "T-1", "--method", "symbolic", "--repo", repo)
    assert code == 0
    assert "| uncovered |" in out and "C1 unavailable: crosshair not found" in out  # never a faked result


# ---------------------------------------------------------------- lifecycle (fake agents, real git)
ISSUE = "https://github.com/o/r/issues/1"
INTENT = """# Intent: LFS-1

## Requirements
- R1: A discount above 10% needs a Sales Manager.
- R2: Approver roles come from Frappe for the session user.

## Intent map
- R1 -> C1
- R2 -> T1
"""
CARD = """# Decision cards: LFS-1

## D1: Does exactly 10.00% need approval?

Requirement: R1
Why it matters: C1 differs at 1000 basis points.

Context: the policy says "above 10%".

```python
# larkspur/policy/discount.py:1-2
def required_approval(discount_bp, roles):
```

Options:
- A. No, only above 10.00% (recommended). Consequence: 1000 bp needs no approval.
- B. Yes. Consequence: 1000 bp needs a Sales Manager.

Answer:
Approved by:
"""


class FakeEngine:
    """Writes the four spec files when the real plan prompt arrives; reviewers change nothing."""

    def __init__(self):
        self.prompts = []

    def run(self, prompt, cwd, allowed_tools, max_turns, timeout, model=None):
        self.prompts.append(prompt.split("\n", 1)[0])
        spec = Path(cwd) / "specs" / "LFS-1"
        if prompt.startswith("You are the planning agent"):
            spec.mkdir(parents=True, exist_ok=True)
            (spec / "intent.md").write_text(INTENT)
            if not (spec / "decision-cards.md").exists():  # answered cards are kept on a re-plan
                (spec / "decision-cards.md").write_text(CARD)
            (spec / "contracts.py").write_text("# contracts for LFS-1\n")
            (spec / "build-plan.md").write_text("# Build plan: LFS-1\n")
        result = parse_stream(STREAM, 0, "")
        result.text = "RESULT: planned, 1 decision cards"
        return result


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.statuses = []

    def issue_view(self, ref):
        return {"title": "Approval before big discounts", "body": "Above 10% needs a Sales Manager.", "url": ref,
                "labels": [{"name": "finance"}]}

    def issue_comment(self, ref, body):
        self.calls.append(("comment", ref, body))

    def issue_add_labels(self, ref, labels):
        self.calls.append(("labels", ref, list(labels)))

    def status(self, sha, context, description, state="success"):
        self.statuses.append((sha, context, description, state))


def decision(lane: str) -> RoutingDecision:
    def choice(name, probs):
        top = max(probs, key=probs.get)
        return Answer(name, top, probs, None, True, "local")

    def noul(name, p):
        return Answer(name, "yes" if p >= 0.8 else "no", {"yes": p, "no": 1 - p}, p, True, "local")

    answers = {"work_type": choice("work_type", {"feature": 0.9, "bug": 0.1}),
               "lane": choice("lane", {"proof": 0.04, "test": 0.04, "human": 0.04} | {lane: 0.92}),
               "needs_code_graph": noul("needs_code_graph", 0.9),
               "touches_money_or_access": noul("touches_money_or_access", 0.95)}
    return RoutingDecision("LFS-1", answers, lane, "feature", True, False, [f"lane: {lane} (p=0.92, local)"])


def git(cwd, *args) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def factory(tmp_path, monkeypatch):
    """A git repo whose runner gets fake agents, GitHub, router and ontology; lane is settable."""
    repo = tmp_path / "work"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.name", "Factory Test"), ("user.email", "factory@example.test"),
                       ("commit.gpgsign", "false"), ("core.autocrlf", "false"), ("core.hooksPath", "no-hooks")):
        git(repo, "config", key, value)
    write_config(repo, f'[project]\ngithub = "o/r"\n\n[approval]\napprover = "{APPROVER}"\n')
    (repo / "README.md").write_text("sandbox\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    git(tmp_path, "init", "-q", "--bare", "-b", "main", "origin.git")  # GitHub has main: log statuses go on it
    git(repo, "remote", "add", "origin", "../origin.git")
    git(repo, "push", "-q", "-u", "origin", "main")
    engine, github, state = FakeEngine(), FakeGitHub(), {"lane": "proof"}
    monkeypatch.setattr(runner_mod, "_default_commit", lambda: "0" * 40, raising=False)  # the checkout may be dirty
    monkeypatch.setattr(runner_mod, "_default_engine", lambda config: engine)
    monkeypatch.setattr(runner_mod, "_default_github", lambda config: github)
    monkeypatch.setattr(runner_mod, "_default_router",
                        lambda config, client=None: lambda wi, onto: decision(state["lane"]))
    monkeypatch.setattr(runner_mod, "_default_ontology",
                        lambda repo, config: lambda wi: (None, "Ontology brief: DocType Sales Order", "- impact"))
    return repo, engine, github, state


def test_plan_stops_after_the_plan_stage_and_shows_landscape_and_cards(factory, capsys):
    repo, engine, _, _ = factory
    (repo / ".ontofactory" / "cache").mkdir()
    (repo / ".ontofactory" / "cache" / "code-graph.json").write_text("{}")  # left by earlier commands
    (repo / ".ontofactory" / "ontology.json").write_text("{}")

    code, out, _ = cli(capsys, "plan", "LFS-1", "--issue", "1", "--repo", repo)
    assert code == 0, out
    assert [line.split()[0] for line in out.splitlines()[1:4]] == ["intake", "route", "plan"]
    assert "\n  decide " not in out  # no decide stage line
    assert "  R1 -> C1: A discount above 10% needs a Sales Manager." in out
    assert "  R2 -> T1: Approver roles come from Frappe for the session user." in out
    assert "  D1 [open] Does exactly 10.00% need approval?" in out
    assert "decide waits on 1 card problem(s)" in out
    assert len(engine.prompts) == 3  # plan, intent review, over-promise review

    committed = git(repo, "show", "--name-only", "--format=", "factory/LFS-1").splitlines()
    assert sorted(committed) == [f"specs/LFS-1/{n}" for n in ("build-plan.md", "contracts.py",
                                                               "decision-cards.md", "intent.md")]
    assert [s.name for s in load(repo / "factory-runs" / "lifecycle.json").item("LFS-1").stages] == [
        "intake", "route", "plan"]

    cards = repo / "specs" / "LFS-1" / "decision-cards.md"
    cards.write_text(CARD.replace("Answer:\n", "Answer: A\n").replace("Approved by:", f"Approved by: {APPROVER}"))
    code, out, _ = cli(capsys, "plan", "LFS-1", "--repo", repo)
    assert code == 0 and "\n  decide " not in out and len(engine.prompts) == 3
    assert "D1 [approved]" in out and "every card has an answer and an approver" in out

    code, out, _ = cli(capsys, "plan", "LFS-1", "--replan", "--repo", repo)
    assert code == 0 and len(engine.prompts) == 6 and "D1 [approved]" in out


def test_run_stops_a_human_lane_item_after_route_and_metrics_count_it(factory, capsys):
    repo, engine, github, state = factory
    state["lane"] = "human"
    code, out, _ = cli(capsys, "run", "LFS-1", "--issue", ISSUE, "--repo", repo)
    assert code == 0 and engine.prompts == []
    assert [line.split()[0] for line in out.splitlines()[1:3]] == ["intake", "route"]
    assert "next: a person" in out
    assert github.calls[0][0] == "comment" and "factory stops here" in github.calls[0][2]

    code, out, _ = cli(capsys, "metrics", "--repo", repo)
    report = json.loads(out)
    assert code == 0 and report["summary"]["items"] == 1 and report["summary"]["by_lane"] == {"human": 1}
    assert report["items"][0]["stages"] == {"intake": "passed", "route": "passed"}
    assert report["experiments"] == {"brief_vs_random_concepts_control": "not run"}


def test_run_lane_logs_who_sent_the_item_on_and_for_how_long(factory, capsys):
    """A real person's lane decision is logged as person-kind with their minutes, not as the simulated approver."""
    repo, _, github, state = factory
    state["lane"] = "human"
    assert cli(capsys, "run", "LFS-1", "--issue", ISSUE, "--repo", repo)[0] == 0
    code, out, err = cli(capsys, "run", "LFS-1", "--lane", "test", "--by", "Dana", "--approver-kind", "person",
                         "--active-minutes", "7.5", "--repo", repo)
    assert code in (0, 1), out + err  # the item goes on from plan; the fake implement agent changes nothing
    lines = [json.loads(x) for x in (repo / "factory-runs" / "attempts.jsonl").read_text(encoding="utf-8").splitlines()]
    (lane,) = [r for r in lines if r["kind"] == "human"]
    assert (lane["action"], lane["approver_kind"], lane["active_minutes"], lane["by"]) == ("lane", "person", 7.5, "Dana")
    with pytest.raises(SystemExit) as exit_:
        main(["run", "LFS-1", "--approver-kind", "boss", "--repo", str(repo)])
    assert exit_.value.code == 2 and "invalid choice" in capsys.readouterr().err


def test_run_needs_an_item_or_an_incident(tmp_path, capsys):
    code, _, err = cli(capsys, "run", "--repo", tmp_path)
    assert code == 2 and "--incident" in err


def test_prove_ci_can_list_trusted_tests_for_another_job_to_run(tmp_path, capsys, monkeypatch):
    repo = toy_repo(tmp_path, ">")
    spec = repo / "specs" / "T-1"
    (spec / "contracts.py").write_text(
        (spec / "contracts.py").read_text() + '\nspec.trusted("T1", guards="frappe.get_roles", assumes="returns '
        'the real roles", test="tests\\\\test_toy.py::TestToy::test_roles")\n')
    (spec / "intent.md").write_text("## Requirements\n- R1: a discount above 10% needs approval\n"
                                    "- R2: roles come from the framework\n\n## Intent map\n- R1 -> C1\n- R2 -> T1\n")
    (repo / "tests").mkdir()
    test_file = repo / "tests" / "test_toy.py"
    test_file.write_text("class TestToy:\n    def test_roles(self):\n        pass\n")
    approve(repo)
    verify_module = importlib.import_module("ontofactory.pdd.verify")  # ontofactory.pdd.verify is also a function
    monkeypatch.setattr(verify_module, "_run_test", lambda *a, **k: pytest.fail("must not run"))
    code, out, _ = cli(capsys, "prove", "--ci", "--no-trusted-run", "--repo", repo)
    assert code == 0 and "problem" not in out
    assert out.splitlines()[0] == ("T-1: clauses 1 proved, 0 checked, 1 trusted, 0 uncovered; requirements 1 proved, "
                                   "0 checked, 1 trusted, 0 uncovered, 0 refuted; mutation score 1.00")

    test_file.write_text("class TestToy:\n    def test_renamed(self):\n        pass\n")
    code, out, _ = cli(capsys, "prove", "--ci", "--no-trusted-run", "--repo", repo)
    assert code == 1 and "problem: failing test T1 tests\\test_toy.py::TestToy::test_roles: missing" in out


def test_ontology_migrate_writes_a_version_1_file_as_version_2(app_repo, capsys, tmp_path):
    """`ontology migrate --in v1.json --out v2.json` runs the migration Ontology.load runs (SPEC section 1.7)."""
    old = tmp_path / "v1.json"
    old.write_text(json.dumps({"version": 1, "nodes": [
        {"id": "DocType:Sales Order", "cls": "DocType", "props": {"module": "Selling", "istable": False,
                                                                 "is_submittable": True}},
        {"id": "Field:Sales Order.grand_total", "cls": "Field",
         "props": {"doctype": "Sales Order", "fieldname": "grand_total", "fieldtype": "Currency"}}],
        "edges": [{"src": "DocType:Sales Order", "rel": "hasField", "dst": "Field:Sales Order.grand_total"}]}))
    new = tmp_path / "v2.json"
    code, out, _ = cli(capsys, "ontology", "migrate", "--repo", app_repo, "--in", str(old), "--out", str(new))
    assert code == 0 and out.strip() == f"wrote {new.as_posix()}: version 2, 2 nodes, 1 edges, 0 problem(s)"
    data = json.loads(new.read_text(encoding="utf-8"))
    assert data["version"] == 2 and data["nodes"][0]["id"] == "Entity:Sales Order"
    assert data["nodes"][1]["props"]["semtype"] == "money"
    code, _, err = cli(capsys, "ontology", "migrate", "--repo", app_repo, "--in", str(old))
    assert code == 2 and "--out" in err
