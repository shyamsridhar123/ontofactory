"""Real kernel, Git transfer, isolated application checks and deployment. The GitHub service and writer are scripted."""
import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from ontofactory import config as factory_config
from ontofactory.lifecycle import bend_deploy, bend_state, bend_transport
from ontofactory.lifecycle.model import STAGES, load
from test_authoring_loop import authored_case, git
from test_ci_release import LocalHub


def test_actual_release_round_waits_for_the_review_and_deploys_the_ci_bytes(tmp_path, monkeypatch, record_property):
    _release_round(tmp_path, monkeypatch, record_property, pilot=False)


def test_private_pilot_keeps_the_review_check_and_artifact_gates(tmp_path, monkeypatch, record_property):
    _release_round(tmp_path, monkeypatch, record_property, pilot=True)


def _release_round(tmp_path, monkeypatch, record_property, *, pilot):
    origin = tmp_path / "origin.git"
    hub = LocalHub(origin)
    if pilot:
        hub.protected = False
        hub.private = True
        hub.bend_branch_protected = lambda *_: pytest.fail("private pilot requested branch protection")
        hub.bend_private_pilot = lambda branch, repo_id: hub.private and (branch, repo_id) == ("main", 321)
    repo, config, manifest, author, _, grant, actual_lease, ledger, runner = authored_case(tmp_path, monkeypatch, github=hub)
    # Configure the real policy parser with an isolated, private operator file, not target-repo TOML.
    dest, settings = tmp_path / "deployment", tmp_path / "private"
    dest.mkdir(mode=0o700)
    settings.mkdir(mode=0o700)
    path = settings / "bend-release.json"
    policy = dict(checkout=str(repo.resolve()), repository="test/store", base_branch="main",
                  reviewers=[11], app_id=57, destination=str(dest.resolve()))
    if pilot:
        policy["private_pilot_repository_id"] = 321
    path.write_text(json.dumps(policy))
    path.chmod(0o600)
    monkeypatch.setattr(factory_config, "BEND_RELEASE_POLICY", path)
    monkeypatch.setattr(bend_transport, "_origin", lambda p: (str(origin), "file"))
    config.project.github_app = True
    config.ci.command = config.deploy.command = "unused-candidate-command"
    law_file = manifest.spec + "/LAWS.bend"
    laws_before = hashlib.sha256((repo / law_file).read_bytes()).hexdigest()
    with actual_lease(repo, "SALE", state_dir=ledger) as lease:
        repairs_before = lease.checkpoint(grant).repairs_used
    rounds = []
    finish = bend_state.ItemLease.finish_check
    def observe_check(lease, approval, check):
        cp = finish(lease, approval, check)
        rounds.append((cp.status, cp.repairs_used, approval.native_sha256))
        return cp

    with monkeypatch.context() as patch:
        patch.setattr(bend_state.ItemLease, "finish_check", observe_check)
        item = runner().run("SALE")
    assert rounds == [("invalid-or-incomplete", 0, grant.native_sha256), ("kernel-accepted", 1, grant.native_sha256)]
    assert item.stage("pr").status == "failed" and hub.created == 1 and hub.check is None
    item = runner().run("SALE")
    assert item.stage("ci").status == "failed" and hub.conclusions == ["failure"] and not item.stage("approve")
    assert hub.branch_head("factory/SALE") != hub.head and "candidate or base changed" in item.stage("ci").evidence
    branches = {"moved_pr_head": item.stage("ci").status}
    git(origin, "update-ref", "refs/heads/factory/SALE", hub.head, hub.branch_head("main"))
    item = runner().run("SALE")
    assert item.done("ci") and item.stage("approve").status == "waiting", item.stages
    assert hub.conclusions == ["failure", "success"] and hub.started == 2
    assert hub.created == 1 and hub.check is not None and not hub.merges and bend_deploy.active_release(dest) is None
    hub.review = {"id": 987, "user_id": 11, "login": "fixture-reviewer", "commit": hub.head}
    hub.check_current = False
    item = runner().run("SALE")
    assert item.stage("approve").status == "failed" and not item.stage("merge"), item.stages
    hub.check_current = True
    item = runner().run("SALE", stop_after="approve")
    assert item.done("approve") and not item.stage("merge"), item.stages
    target_flag = "private" if pilot else "protected"
    setattr(hub, target_flag, False)
    if pilot:
        # The failed attempt is saved locally; its log cannot be published to a now-public repo.
        with pytest.raises(ValueError, match="pinned private repository"):
            runner().run("SALE")
        item = load(repo / "factory-runs/lifecycle.json").item("SALE")
    else:
        item = runner().run("SALE")
    assert item.stage("merge").status == "failed" and not hub.merges
    setattr(hub, target_flag, True)
    hub.review = None
    item = runner().run("SALE")
    assert item.stage("merge").status == "waiting" and not hub.merges
    branches["dismissed_review"] = item.stage("merge").status
    hub.review = {"id": 1001, "user_id": 11, "login": "fixture-reviewer", "commit": hub.head}
    original_base = hub.branch_head("main")
    item = runner().run("SALE")
    assert item.stage("merge").status == "failed" and hub.branch_head("main") != original_base and hub.merges == 0
    item = runner().run("SALE", restart_from="ci")
    assert item.stage("ci").status == "failed" and hub.conclusions[-1] == "failure"  # old check revoked despite stale base
    # Restore the disposable bare fixture for the remaining controls. No real repository is rewound.
    git(origin, "update-ref", "refs/heads/main", original_base, hub.branch_head("main"))
    hub.lose_merge_reply = True
    item = runner().run("SALE")
    assert item.stage("merge").status == "failed" and hub.merges == 1 and not item.stage("deploy")
    item = runner().run("SALE", stop_after="merge")
    assert item.done("merge") and hub.merges == 1
    recorded_review = hub.review
    hub.review = {**recorded_review, "id": 1002}
    item = runner().run("SALE")
    assert item.stage("deploy").status == "failed" and bend_deploy.active_release(dest) is None
    assert "review reserved before merge" in item.stage("deploy").evidence
    branches["wrong_approval"] = item.stage("deploy").status
    hub.review = recorded_review
    # Damage a retained executable in this disposable operator store; restoration is test setup only.
    pin = item.metrics["bend_delivery"]["binary_sha256"]
    database = next(ledger.glob("*.sqlite3"))
    with closing(sqlite3.connect(database)) as conn, conn:
        original, = conn.execute("SELECT payload FROM evidence WHERE kind='release-file' AND digest=?", (pin,)).fetchone()
        conn.execute("UPDATE evidence SET payload=? WHERE digest=?", (b"different artifact", pin))
    item = runner().run("SALE")
    assert item.stage("deploy").status == "failed" and "corrupted" in item.stage("deploy").evidence
    branches["changed_artifact"] = item.stage("deploy").status
    assert bend_deploy.active_release(dest) is None
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE evidence SET payload=? WHERE digest=?", (original, pin))

    class LostHost(BaseException):
        pass

    original_save = bend_state.ItemLease.save_delivery
    def interrupt_after_activation(lease, record, **kwargs):
        if record.get("release") and not record.get("smoked"):
            raise LostHost
        return original_save(lease, record, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(bend_state.ItemLease, "save_delivery", interrupt_after_activation)
        with pytest.raises(LostHost):
            runner().run("SALE")
    active = bend_deploy.active_release(dest)
    assert active and bend_deploy.release_status(dest, active) == "pending"
    item = runner().run("SALE")
    assert all(item.done(stage) for stage in STAGES), [(s.name, s.status, s.evidence) for s in item.stages]
    assert hub.merges == 1 and hub.merged != hub.head and bend_deploy.active_release(dest) == active
    assert item.metrics["bend_delivery"]["smoked"] == active
    assert item.metrics["bend_delivery"]["branch_policy"] == ("private-pilot" if pilot else "github-protected")
    saved = load(repo / "factory-runs/lifecycle.json").item("SALE")
    assert [s.name for s in saved.stages] == list(STAGES) and all(s.status == "passed" for s in saved.stages)
    with actual_lease(repo, "SALE", state_dir=ledger) as lease:
        cp = lease.checkpoint(grant)
        gate, kernel = lease.provenance(cp.application_sha256)
        journal = lease.delivery_checkpoint()
        ci = json.loads(lease.release_blob("ci-gate", journal["ci"]))
        assert lease.has_publication(cp.application_sha256, hub.head)
    original = git(origin, "rev-parse", hub.head + "^").decode().strip()
    assert cp.revision == gate["revision"] == original and gate["epoch"] == grant.epoch
    assert journal["merged"] == hub.branch_head("main") == hub.merged
    assert journal["context"]["head"] == ci["gate"]["revision"] == hub.branch_head("factory/SALE") == hub.head
    assert journal["context"]["gate"] == cp.application_sha256 == item.metrics["bend_gate_sha256"]
    assert git(origin, "rev-parse", hub.merged + "^{tree}").decode().strip() == ci["tree"]
    assert bend_deploy.release_status(dest, active) == "passed" and journal["smoked"] == active
    deployed = (dest / "releases" / active / "policy").read_bytes()
    assert deployed.startswith(b"\x7fELF") and hashlib.sha256(deployed).hexdigest() == pin
    laws_after = hashlib.sha256(git(origin, "show", hub.merged + ":" + law_file)).hexdigest()
    assert laws_before == laws_after and gate["approval_sha256"] == ci["gate"]["approval_sha256"] == grant.native_sha256
    observation = {
        "scope": "local acceptance; scripted GitHub, reviewer and author; real Git, Bend, ELF, Python and release store",
        "actors": {"author": type(author).__name__, "github": type(hub).__name__, "reviewer": journal["review"]["login"]},
        "stages": {s.name: s.status for s in saved.stages}, "checks": hub.conclusions, "branches": branches,
        "source_gate": cp.application_sha256, "ci_gate": journal["ci"], "source_revision": original,
        "receipt_head": hub.head, "squash_commit": hub.merged, "snapshot_sha256": gate["snapshot_sha256"],
        "elf_sha256": gate["binary_sha256"], "ci_elf_sha256": ci["gate"]["binary_sha256"],
        "deployed_elf_sha256": hashlib.sha256(deployed).hexdigest(), "deployed_release": active, "smoked": journal["smoked"],
        "pull_requests_created": hub.created, "merges_observed": hub.merges,
        "repair_rounds": rounds, "repairs_before": repairs_before, "repair_attempts": cp.repairs_used,
        "repair_limit": grant.max_repairs, "approved_native_sha256": grant.native_sha256,
        "laws_before": laws_before, "laws_after": laws_after, "accepted_laws": json.loads(kernel)["accepted_laws"],
        "suite": gate["suite"], "ci_suite": ci["gate"]["suite"],
    }
    before = bend_deploy.active_release(dest)
    # A legitimate later commit on main, even with identical files, is not this delivery.
    later = git(origin, "-c", "user.name=Sandbox", "-c", "user.email=sandbox@example.invalid",
                "commit-tree", hub.merged + "^{tree}", "-p", hub.merged, "-m", "Later default branch").decode().strip()
    git(origin, "update-ref", "refs/heads/main", later, hub.merged)
    retry = runner().run("SALE", restart_from="deploy")
    assert retry.stage("deploy").status == "failed" and "different main" in retry.stage("deploy").evidence
    assert bend_deploy.active_release(dest) == before
    branches["later_main"] = retry.stage("deploy").status
    observation["later_main_deployment"] = "refused; active good release unchanged"
    (tmp_path / "release-observation.json").write_text(json.dumps(observation, indent=2) + "\n", encoding="utf-8")
    record_property("factory-observation", json.dumps(observation))
