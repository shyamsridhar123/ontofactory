"""Real Git, approvals, independent Bend kernel and repairs; agent responses and GitHub are scripted."""
import os
import subprocess
from pathlib import Path

from ontofactory.config import from_dict
from ontofactory.engine.claude import parse_stream
from ontofactory.lifecycle import bend_state, runner as lifecycle
from ontofactory.pdd.bend_manifest import load_manifest


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/bend_discount"
EVENTS = (ROOT / "tests/fixtures/engine/claude_stream_ok.jsonl").read_bytes()


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Author:
    cell = True

    def __init__(self):
        self.calls = []
        self.steps = []

    def run(self, prompt, *, cwd, allowed_tools, **_):
        self.calls.append(prompt)
        assert not any(tool.startswith("Bash") for tool in allowed_tools)
        self.steps.pop(0)(Path(cwd))
        result = parse_stream(EVENTS, 0, "")
        result.text = "RESULT: done"
        return result


class GitHub:
    def __init__(self):
        self.calls = []
        self.body = "Include a discount rule and boundary tests."

    def issue_view(self, url):
        return {"title": "Discounts above 10% require approval", "body": self.body,
                "labels": [], "url": url}

    def issue_add_labels(self, *args):
        self.calls.append(("labels", args))

    def issue_comment(self, *args):
        self.calls.append(("comment", args))

    def status(self, *args, **kw):
        self.calls.append(("status", args))


def test_real_kernel_rejects_then_agent_repairs_with_same_operator_approval(tmp_path, monkeypatch):
    repo = tmp_path / "store"
    repo.mkdir()
    git(repo, "init", "-qb", "main")
    for k,v in (("user.name", "Fixture"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false"),
                ("core.hooksPath", "unused-hooks"), ("commit.gpgsign", "false")):
        git(repo, "config", k, v)
    git(repo, "commit", "--allow-empty", "-qm", "Base")
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-qb", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-qu", "origin", "main")
    store = tmp_path / "operator"
    actual_lease = bend_state.item_lease
    monkeypatch.setattr(bend_state, "item_lease", lambda root, item, **kwargs: actual_lease(
        root, item, state_dir=kwargs.get("state_dir") or store))
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: "1" * 40)
    config = from_dict({"project":{"github":"test/store"}, "engine":{"cell": True},
                        "pdd":{"bend_items":["SALE"],"max_fix_attempts":1}, "rules":{"brief-impact":"shadow"},
                        "router":{"backend":"rule"}})
    author, github = Author(), GitHub()
    def runner():
        return lifecycle.Runner(repo, config, engine=author, github=github)
    def write(path, data):
        dest = repo / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    m = load_manifest(EXAMPLE, "specs", "SALE")
    def draft(_):
        for path in m.approved_files:
            write(path, (EXAMPLE / path).read_bytes())
        write(m.spec + "/build-plan.md", b"## Tasks\n1. Implement policy.\n")
        write(m.spec + "/decision-cards.md", b"## D1: Is the threshold strict?\n\nAnswer:\nApproved by:\n")
    def tests(_):
        for p in m.boundary_files:
            write(p, (EXAMPLE / p).read_bytes())
    def code(_):
        for p in m.candidate_files:
            if p not in m.boundary_files and p != m.proof:
                write(p, (EXAMPLE / p).read_bytes())
    def broken(_):
        write(m.proof, (EXAMPLE / m.proof).read_bytes().replace(b"{==}", b"?TODO"))
    def repair(_):
        assert "diagnostic" in author.calls[-1].lower()
        write(m.proof, (EXAMPLE / m.proof).read_bytes())
    author.steps = [draft, lambda _: None, lambda _: None, tests]
    item = runner().run("SALE", issue=1)
    assert item.stage("plan").status == "passed", item.stages
    assert item.stage("decide").status == "waiting"
    cards = repo / m.spec / "decision-cards.md"
    cards.write_text("## D1: Is the threshold strict?\n\nAnswer: Yes\nApproved by: fixture-operator\n")
    item = runner().run("SALE")
    assert item.stage("decide").status == "waiting" and not item.stage("implement")
    pins = bend_state.contract_pins(repo, "SALE")
    grant = bend_state.operator_approve(repo, "SALE", native_sha256=pins[0], spec_sha256=pins[1],
                                       max_repairs=1, state_dir=store)
    config.approval.approver = "simulated sandbox approver"  # not the person who issued the real test grant
    author.steps = [code, broken, repair]
    item = runner().run("SALE")
    assert item.stage("decide").status == "passed", item.stage("decide").evidence
    assert grant.by in item.stage("decide").evidence and "simulated" not in item.stage("decide").evidence
    assert item.stage("implement").status == "passed", item.stages
    assert item.stage("verify").status == "waiting", item.stages
    assert not author.steps and "kernel accepted" in item.stage("verify").evidence
    assert not item.stage("pr")
    with actual_lease(repo, "SALE", state_dir=store) as lease:
        state = lease.checkpoint(grant)
        assert state.repairs_used == 1 and state.record_sha256 and state.revision == git(repo, "rev-parse","HEAD").decode().strip()
    assert (repo / m.spec / "LAWS.bend").read_bytes() == (EXAMPLE / m.spec / "LAWS.bend").read_bytes()
    before = len(author.calls)
    github.body = "The item changed; do not reuse the previous approval."
    stale = runner().run("SALE")
    assert stale.stage("verify").status == "failed" and "issue changed" in stale.stage("verify").evidence
    github.body = "Include a discount rule and boundary tests."
    restarted = runner().run("SALE", restart_from="implement")
    assert restarted.stage("implement").status == "failed" and len(author.calls) == before
    with actual_lease(repo, "SALE", state_dir=store) as lease:
        assert lease.checkpoint(grant).repairs_used == 1
