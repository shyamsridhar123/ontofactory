"""Real Git, Bend and application gates; only the author and GitHub are scripted."""
import json
import os
import subprocess
from pathlib import Path

from ontofactory import cli, config as factory_config
from ontofactory.config import from_dict
from ontofactory.engine.claude import parse_stream
from ontofactory.lifecycle import bend_state, runner as lifecycle
from ontofactory.pdd.bend_manifest import load_manifest
from ontofactory.pdd import bend_manifest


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


def authored_case(tmp_path, monkeypatch, *, github=None):
    from ontofactory.engine import claude

    # Test the real host gates without reading operator credentials, the actual kill switch, or enrollment.
    monkeypatch.setattr(factory_config, "OPERATOR_ENV", tmp_path / "no-operator.env")
    monkeypatch.setattr(factory_config, "BEND_RELEASE_POLICY", tmp_path / "no-bend-release.json")
    monkeypatch.setattr(factory_config, "GITEA_DIR", tmp_path / "no-gitea")
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", tmp_path / "test-enrollment.json")
    monkeypatch.setattr(lifecycle, "STOP_FILE", tmp_path / "STOP")
    monkeypatch.setattr(claude, "GATEWAY_LOG", tmp_path / "gateway.jsonl")
    for key in ("ONTOFACTORY_BEND_BASE", "ONTOFACTORY_BEND_PYTHON_IMAGE"):
        monkeypatch.delenv(key, raising=False)
    repo = tmp_path / "store"
    repo.mkdir()
    git(repo, "init", "-qb", "main")
    for k,v in (("user.name", "Fixture"), ("user.email", "fixture@example.invalid"), ("core.autocrlf", "false"),
                ("core.hooksPath", "unused-hooks"), ("commit.gpgsign", "false")):
        git(repo, "config", k, v)
    (repo / ".ontofactory").mkdir()
    (repo / ".ontofactory/config.toml").write_text(
        '[pdd]\nbend_items = ["SALE"]\n[rules]\nbrief-impact = "shadow"\n')
    git(repo, "add", ".ontofactory/config.toml")
    git(repo, "commit", "-qm", "Base enrollment")
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-qb", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-qu", "origin", "main")
    store = tmp_path / "operator"
    actual_lease = bend_state.item_lease
    monkeypatch.setattr(bend_state, "item_lease", lambda root, item, **kwargs: actual_lease(
        root, item, state_dir=kwargs.get("state_dir") or store))
    actual_reader = bend_state.evidence_reader
    monkeypatch.setattr(bend_state, "evidence_reader", lambda root, item: actual_reader(root, item, store))
    monkeypatch.setattr(lifecycle, "_default_commit", lambda: "1" * 40)
    config = from_dict({"project":{"github":"test/store"}, "engine":{"cell": True},
                        "pdd":{"bend_items":["SALE"],"max_fix_attempts":1}, "rules":{"brief-impact":"shadow"},
                        "router":{"backend":"rule"}})
    author, github = Author(), github or GitHub()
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
    return repo, config, m, author, github, grant, actual_lease, store, runner


def test_real_kernel_repair_and_application_gate_across_runner_cli_and_ci(tmp_path, monkeypatch, capsys, record_property):
    repo, config, m, author, github, grant, actual_lease, store, runner = authored_case(tmp_path, monkeypatch)
    item = runner().run("SALE")
    assert item.stage("decide").status == "passed", item.stage("decide").evidence
    assert grant.by in item.stage("decide").evidence and "simulated" not in item.stage("decide").evidence
    assert item.stage("implement").status == "passed", item.stages
    assert item.done("verify") and "28 passed" in item.stage("verify").evidence, item.stages
    assert not author.steps and "tests/test_bridge.py::test_discount_boundaries" in item.stage("verify").evidence
    assert item.stage("pr").status == "waiting" and not item.pr_url
    with actual_lease(repo, "SALE", state_dir=store) as lease:
        state = lease.checkpoint(grant)
        assert state.repairs_used == 1 and state.record_sha256 and state.revision == git(repo, "rev-parse","HEAD^").decode().strip()
        assert lease.application(grant)["revision"] == state.revision
    receipt = json.loads((repo / m.spec / "receipt.json").read_bytes())
    assert receipt["gate"]["revision"] == state.revision
    assert receipt["requirements"]["R1"]["status"] == "bend-proved"
    assert receipt["requirements"]["R3"]["status"] == "runtime-tested"
    original_receipt = git(repo, "rev-parse", "HEAD").decode().strip()
    assert item.metrics["bend_receipt_commit"] == original_receipt
    assert cli.main(["receipt", "SALE", "--repo", str(repo)]) == 0
    assert json.loads(capsys.readouterr().out)["gate_sha256"] == receipt["gate_sha256"]
    from ontofactory.lifecycle.bend_receipt import authenticated_receipt, historical_receipt
    assert authenticated_receipt(repo, config, "SALE") == receipt
    assert (repo / m.spec / "LAWS.bend").read_bytes() == (EXAMPLE / m.spec / "LAWS.bend").read_bytes()
    before = len(author.calls)
    modes = (["prove", "SALE"], ["prove", "--ci"])
    for args in modes:
        assert cli.main([*args, "--repo", str(repo)]) == 0, capsys.readouterr()
        assert "Bend kernel and application gates passed" in capsys.readouterr().out
    assert authenticated_receipt(repo, config, "SALE") == receipt
    assert git(repo, "rev-parse","HEAD").decode().strip() == original_receipt

    # Keep the Bend subject, laws, proof and frozen tests unchanged. Break only the Python caller.
    bridge = repo / "bridge.py"
    good = bridge.read_bytes()
    assert good.count(b'return stdout == b"allow\\n"') == 1
    bridge.write_bytes(good.replace(b'return stdout == b"allow\\n"', b'return stdout == b"deny\\n"'))
    git(repo, "add", "bridge.py")
    git(repo, "commit", "-qm", "Fixture: Python interprets the compiled result backwards")
    candidate = git(repo, "rev-parse", "HEAD").decode().strip()
    with actual_lease(repo, "SALE", state_dir=store) as lease:
        assert lease.application(grant) is None
    broken_item = runner().run("SALE")  # No forced restart: the saved verification must not carry over.
    assert broken_item.stage("verify").status == "failed", broken_item.stages
    assert "application test failed" in broken_item.stage("verify").evidence
    assert not broken_item.stage("pr") and not broken_item.pr_url
    codes = []
    for args in modes:
        codes.append(cli.main([*args, "--repo", str(repo)]))
        assert codes[-1] == 1
        assert "application test failed" in capsys.readouterr().out
    with actual_lease(repo, "SALE", state_dir=store) as lease:
        state = lease.checkpoint(grant)
        assert state.revision == candidate and state.record_sha256 and not state.application_sha256
        assert lease.application(grant) is None
    assert len(author.calls) == before
    current_receipt = authenticated_receipt(repo, config, "SALE")
    assert current_receipt is None
    assert historical_receipt(repo, "SALE", receipt["gate_sha256"], original_receipt) == receipt
    log = repo / "factory-runs" / "attempts.jsonl"
    replay_code = cli.main(["replay", "--repo", str(repo), "--record", str(log), "--item", "SALE", "--at", "1" * 40])
    assert replay_code == 0
    assert "historical Bend verification; no fresh checker run" in capsys.readouterr().out
    github.body = "The item changed; do not reuse the previous approval."
    stale = runner().run("SALE")
    assert stale.stage("verify").status == "failed" and "issue changed" in stale.stage("verify").evidence
    github.body = "Include a discount rule and boundary tests."
    restarted = runner().run("SALE", restart_from="implement")
    assert restarted.stage("implement").status == "failed" and len(author.calls) == before
    with actual_lease(repo, "SALE", state_dir=store) as lease:
        assert lease.checkpoint(grant).repairs_used == 1
    record_property("factory-observation", json.dumps({
        "verify": broken_item.stage("verify").status, "kernel": state.status, "current_receipt": current_receipt is not None,
        "prove_exit": codes[0], "ci_exit": codes[1], "historical_replay_exit": replay_code,
    }))
