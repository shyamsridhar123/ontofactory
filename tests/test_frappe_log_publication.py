"""Connected lifecycle audit on disposable Git objects. No application, provider or release is run."""
import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote

import pytest

from ontofactory import config as settings
from ontofactory.adapters.frappe import qualification
from ontofactory.engine.github import GhError, GitHub
from ontofactory.lifecycle import attempts, bend_gate, bend_release, bend_state, bend_transport, runner
from ontofactory.lifecycle.model import STAGES, Item, Stage, WorkItem
from test_bend_gate_state import oid
from test_bend_receipt_authority import checked
from test_bend_state import ITEM, paths, verdict
from test_pdd_bend import git


def has(remote, sha):
    return subprocess.run(["git", "-C", str(remote), "cat-file", "-e", sha], capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0


@pytest.fixture
def audit(checked, tmp_path, monkeypatch):
    repo, config, approval, gate, _, _ = checked
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-qb", "main", str(origin))
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    config.project.github = "fixture/store"
    config.project.github_app = True
    config.engine.cell = True
    gh = Mock(repo=config.project.github, calls=[])
    gh.git_env.return_value = None
    gh.token.repo, gh.token.app_id = gh.repo, 17
    gh.status.side_effect = lambda sha, *_, **kw: has(origin, sha) or pytest.fail("status on absent object")
    client = GitHub(gh.repo)

    def api(*args, bend):
        prefix = f"repos/{client.repo}/"
        assert bend and args[:4] == ("api", "--hostname", "github.com", "--include") and args[4].startswith(prefix)
        path = unquote(args[4][len(prefix):].split("?")[0])
        op, ref = path.split("/", 1)
        assert op in ("branches", "compare")
        command = ["rev-parse", "--verify", "refs/heads/" + ref] if op == "branches" else ["merge-base", *ref.split("...")]
        result = subprocess.run(["git", "-C", str(origin), *command], capture_output=True, text=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pin = result.stdout.strip()
        root = f"https://api.github.com/{prefix}"
        commit = {"sha": pin, "url": root + "commits/" + pin}
        body = {"name": ref, "commit": commit} if op == "branches" else {"url": root + path, "merge_base_commit": commit}
        status = "404 Not Found" if result.returncode else "200 OK"
        return SimpleNamespace(returncode=result.returncode, stdout=f"HTTP/2.0 {status}\r\n\r\n{json.dumps(body)}"), ""

    monkeypatch.setattr(client, "_run_gh", api)
    gh.branch_contains.side_effect = client.branch_contains
    policy = SimpleNamespace(repository=gh.repo, base_branch="main", app_id=17, sha256="d"*64)
    monkeypatch.setattr(bend_transport, "_origin", lambda _: (str(origin), "file"))
    monkeypatch.setattr(runner, "_default_commit", lambda: "1"*40)
    profile = SimpleNamespace(item=ITEM, app=config.project.app_package, sha256="4"*64)
    monkeypatch.setattr(qualification, "load_profile", lambda *_: profile)
    monkeypatch.delenv(qualification.profile_env, raising=False)

    def new():
        return runner.Runner(repo, config, engine=SimpleNamespace(cell=True), github=gh)

    return SimpleNamespace(repo=repo, origin=origin, gate=gate, approval=approval, gh=gh, policy=policy,
                           new=new, profile=profile, config=config)


def record_gate(a, *, profiled):
    gate = a.gate.copy()
    if profiled:
        gate.update(version=2, application_backend=qualification.backend_id,
                    application_profile_sha256=a.profile.sha256, service_images=qualification.service_images())
    check = verdict(a.repo, revision=gate["revision"])
    check = replace(check, evidence=replace(check.evidence, identity=replace(
        check.evidence.identity, toolchain_sha256=gate["toolchain_sha256"])))
    with bend_state.item_lease(a.repo, ITEM) as lease:
        lease.begin_check(a.approval, revision=gate["revision"], snapshot_sha256=gate["snapshot_sha256"],
                          toolchain_sha256=gate["toolchain_sha256"])
        lease.finish_check(a.approval, check)
        lease.record_application(a.approval, revision=gate["revision"], gate=gate)
    return gate


@pytest.mark.parametrize("release", [False, True], ids=["generic", "bend"])
def test_connected_verify_and_pr_wait_for_operator_publication(audit, monkeypatch, release):
    a = audit
    policy = a.policy if release else None
    monkeypatch.setattr(settings, "bend_release_policy", lambda _: policy)
    monkeypatch.setenv(qualification.profile_env, "fixture-profile")
    # The fixture supplies the checker observation, not a bypass of receipt issuance.
    gate = record_gate(a, profiled=True)
    monkeypatch.setattr(bend_gate, "runner_gate", lambda *_: gate)
    monkeypatch.setattr(bend_gate, "matches_profile", lambda g, p: g == gate and p == a.profile)
    monkeypatch.setattr(bend_gate, "refresh_stage", lambda *_, **kw: None)
    monkeypatch.setattr(bend_release, "_glue_paths", lambda *_: [])
    monkeypatch.setattr(bend_release, "guard_controls", lambda *_: None)  # synthetic checkout adds all fixture files
    a.gh.branch_head.return_value = gate["base"]
    a.gh.bend_branch_protected.return_value = True
    a.gh.find_release_pr.return_value = None
    r = a.new()
    issue = WorkItem(ITEM, "Qualify discounts", issue_url="https://github.com/fixture/store/issues/1")
    a.gh.issue_view.return_value = issue.to_dict()
    item = Item(ITEM, issue_url=issue.issue_url, route={"lane": "proof"},
                metrics={"issue_sha": runner._issue_sha(issue)},
                stages=[Stage(s, "passed") for s in STAGES[:STAGES.index("verify")]])
    r._save(item)
    r._append(item, "decision", rule="route", rule_version=1, verdict="proof", acted=True, issue=1,
              base=gate["base"], backend="rule", lane_source="keyword", issue_text="", issue_sha256=attempts.sha256(""))
    item = r.run(ITEM, stop_after="pr")
    assert item.done("verify") and item.stage("pr").status == "waiting", item.stages
    receipt = item.metrics["bend_receipt_commit"]
    assert not has(a.origin, receipt) and not has(a.origin, gate["revision"])
    lines = attempts.read(r.log_path)
    assert [row.get("rule") or row["stage"] for row, _ in lines] == ["route", attempts.BEND_VERIFICATION, "verify", "pr"]
    mark = r.log_path.with_name(runner.ANCHORED_FILE)
    assert mark.read_text().strip() == lines[0][1]

    # A fresh entry point with no current lease, even with a misleading remote-tracking ref, cannot drain by push.
    monkeypatch.delenv(qualification.profile_env)
    git(a.repo, "update-ref", "refs/remotes/elsewhere/factory/SALE", receipt)
    a.new()._ready()
    assert not has(a.origin, receipt) and mark.read_text().strip() == lines[0][1]
    if release:
        git(a.repo, "push", "-q", str(a.origin), f"{receipt}:refs/heads/factory/{ITEM}")  # operator
        monkeypatch.setenv(qualification.profile_env, "fixture-profile")
        a.gh.find_release_pr.return_value = 42
        a.gh.release_pr.return_value = dict(number=42, head_repo=a.gh.repo, base_repo=a.gh.repo,
            head_ref=f"factory/{ITEM}", base_ref="main", head_sha=receipt, base_sha=gate["base"], merged=False, state="open")
        item = a.new().run(ITEM, stop_after="pr")
        assert item.done("pr") and item.pr_url.endswith("/pull/42"), item.stage("pr").evidence
        assert a.new().run(ITEM, stop_after="pr").done("pr")  # confirmed resume does not republish or skip audit
        digests = [d for _, d in attempts.read(r.log_path)]
        assert [c.args[2] for c in a.gh.status.call_args_list] == digests
        assert mark.read_text().strip() == digests[-1]
    assert not git(a.origin, "for-each-ref", "refs/ontofactory/")


def test_old_fix_line_protects_its_second_object_but_not_an_unrelated_item(audit, monkeypatch):
    a = audit
    r = a.new()
    other = Item("OTHER")
    git(a.repo, "checkout", "-qb", "other", a.gate["base"])
    git(a.repo, "commit", "--allow-empty", "-qm", "unrelated audit object")
    unrelated = oid(a.repo, "HEAD")
    r._append(other, "stage", stage="plan", status="passed", head=unrelated)
    r._append(Item(ITEM), "agent", stage="verify", role="fix", head=a.gate["base"], commit=a.gate["revision"],
              error="fixture", tokens=None, cost_usd=None, model=None, claude_cli=None, events=None,
              events_sha256=None, prompts_sha256="b"*64, brief_sha256="c"*64)
    r._append(other, "end", outcome="stopped")
    monkeypatch.setenv(qualification.profile_env, "fixture-profile")
    a.new()._ready()
    assert has(a.origin, unrelated) and not has(a.origin, a.gate["revision"])
    lines = attempts.read(r.log_path)
    assert [c.args[2] for c in a.gh.status.call_args_list] == [lines[0][1]]
    monkeypatch.delenv(qualification.profile_env)
    a.new()._ready()
    assert not has(a.origin, a.gate["revision"])
    git(a.repo, "checkout", "-q", "factory/SALE")
    git(a.repo, "commit", "--allow-empty", "-qm", "receipt child of the logged fix")
    git(a.repo, "push", "-q", str(a.origin), "factory/SALE")  # operator, not the runner
    a.new()._ready()
    assert [c.args[2] for c in a.gh.status.call_args_list] == [d for _, d in lines]


def test_archived_profile_before_transport_marks_outlives_current_reference_gate(audit):
    a = audit
    record_gate(a, profiled=True)
    record_gate(a, profiled=False)
    r = a.new()
    r._append(Item(ITEM), "stage", stage="verify", status="passed", head=a.gate["revision"])
    # No current profile, no new denial marker, and a different active item replays the shared log.
    with bend_state.item_lease(a.repo, "OTHER") as r._bend_lease:
        r._bend_transport_policy = a.policy
        r._ready()
    assert not has(a.origin, a.gate["revision"])
    assert not r.log_path.with_name(runner.ANCHORED_FILE).exists()
    a.gh.status.assert_not_called()


def test_older_item_cannot_publish_the_same_recorded_source(audit, monkeypatch):
    a = audit
    r = a.new()
    for item in ("EARLIER", ITEM):
        r._append(Item(item), "stage", stage="verify", status="passed", head=a.gate["revision"])
    monkeypatch.setenv(qualification.profile_env, "fixture-profile")
    r._ready()
    assert not has(a.origin, a.gate["revision"])
    a.gh.status.assert_not_called()


@pytest.mark.parametrize("wrong", ["repository", "compared-head"])
def test_remote_comparison_must_attest_selected_repo_and_heads(wrong, monkeypatch):
    client = GitHub("fixture/store")
    sha, tip = "1"*40, "2"*40
    root = "https://api.github.com/repos/fixture/store/"
    comparison = {"url": root + "compare/" + sha + "..." + tip, "merge_base_commit": {"sha": sha, "url": root + "commits/" + sha}}
    if wrong == "repository":
        comparison["merge_base_commit"]["url"] = comparison["merge_base_commit"]["url"].replace("/fixture/", "/other/")
    else:
        comparison["url"] = comparison["url"].replace(tip, "3"*40)
    monkeypatch.setattr(client, "_bend_api", Mock(side_effect=[
        {"name": "main", "commit": {"sha": tip, "url": root + "commits/" + tip}}, comparison]))
    with pytest.raises(GhError, match="selected repository"):
        client.branch_contains("main", sha)


def test_reference_log_keeps_its_original_push(audit):
    a = audit
    r = a.new()
    with bend_state.item_lease(a.repo, ITEM) as r._bend_lease:
        r._bend_transport_policy = a.policy
        r._ready()
        r._log(Item(ITEM), "stage", stage="verify", status="passed", head=a.gate["revision"])
    assert oid(a.origin, f"refs/ontofactory/{ITEM}/{a.gate['revision']}") == a.gate["revision"]


@pytest.mark.parametrize("release", [False, True], ids=["generic-child", "bend-second-parent"])
def test_log_does_not_transfer_another_items_unpublished_ancestor(audit, monkeypatch, release):
    a = audit
    r = a.new()
    base, private = a.gate["base"], a.gate["revision"]
    git(a.repo, "checkout", "-qb", "unrelated", base)
    git(a.repo, "commit", "--allow-empty", "-qm", "independent reference work")
    unrelated = oid(a.repo, "HEAD")
    parents = ["-p", unrelated, "-p", private] if release else ["-p", private]
    child = git(a.repo, "commit-tree", oid(a.repo, private + "^{tree}"), *parents, "-m", "dependent work").decode().strip()
    r._append(Item("EARLIER"), "stage", stage="plan", status="passed", head=unrelated)
    r._append(Item("EARLIER"), "stage", stage="implement", status="passed", head=child)
    r._append(Item(ITEM), "stage", stage="verify", status="passed", head=private)
    monkeypatch.setenv(qualification.profile_env, "fixture-profile")
    r._bend_transport_policy = a.policy if release else None
    r._ready()
    assert has(a.origin, unrelated)
    assert not has(a.origin, private) and not has(a.origin, child)
    lines = attempts.read(r.log_path)
    assert r.log_path.with_name(runner.ANCHORED_FILE).read_text().strip() == lines[0][1]
    git(a.repo, "push", "-q", str(a.origin), f"{child}:refs/heads/factory/EARLIER", f"{private}:refs/heads/factory/{ITEM}")
    a.new()._ready()
    assert [c.args[2] for c in a.gh.status.call_args_list] == [d for _, d in lines]


def test_pre_gate_ledger_does_not_disable_reference_logging_or_migrate(audit):
    import sqlite3
    from contextlib import closing

    a = audit
    key = bend_state._item_key(a.repo, "EARLIER")
    db = bend_state._database(a.repo, key, None)
    with closing(sqlite3.connect(db)) as conn:
        conn.executescript("BEGIN;\n" + bend_state._SCHEMA + bend_state._REVIEW_SCHEMA)
    before = db.read_bytes()
    r = a.new()
    r._log(Item("EARLIER"), "stage", stage="plan", status="passed", head=a.gate["revision"])
    assert has(a.origin, a.gate["revision"])
    assert bend_state.status_only_log(a.repo, "EARLIER", None, gate_pins=["a"*64])
    assert bend_state.status_only_log(a.repo, "MISSING", None, gate_pins=["a"*64])
    assert not (db.parent / (bend_state._item_key(a.repo, "MISSING") + ".sqlite3")).exists()
    assert db.read_bytes() == before


def test_legacy_version_on_gate_capable_ledger_is_not_a_reference_grant(audit):
    import sqlite3
    from contextlib import closing

    a = audit
    db = bend_state._database(a.repo, bend_state._item_key(a.repo, ITEM), None, create=False)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA user_version=1")
    with pytest.raises(ValueError):
        a.new()._log(Item(ITEM), "stage", stage="plan", status="passed", head=a.gate["revision"])
    assert not has(a.origin, a.gate["revision"])


@pytest.mark.parametrize("uncertainty", ["shallow", "different-origin"])
def test_unknown_history_or_unconfirmed_destination_leaves_legacy_child_pending(audit, monkeypatch, uncertainty):
    a = audit
    r = a.new()
    git(a.repo, "commit", "--allow-empty", "-qm", "reference child")
    child, private = oid(a.repo, "HEAD"), a.gate["revision"]
    # The selected repository already has this parent. A second destination has not published it.
    git(a.repo, "push", "-q", str(a.origin), f"{private}:refs/heads/factory/{ITEM}")
    other = a.origin.with_name("other.git")
    git(a.repo, "init", "--bare", "-qb", "main", str(other))
    if uncertainty == "shallow":
        (a.repo / ".git/shallow").write_bytes(child.encode() + b"\n")
    else:
        git(a.repo, "remote", "set-url", "--push", "origin", str(other))
    r._append(Item("EARLIER"), "stage", stage="verify", status="passed", head=child)
    r._append(Item(ITEM), "stage", stage="verify", status="passed", head=private)
    monkeypatch.setenv(qualification.profile_env, "fixture-profile")
    r._ready()
    assert not has(a.origin, child) and not has(other, private)
    a.gh.status.assert_not_called()
