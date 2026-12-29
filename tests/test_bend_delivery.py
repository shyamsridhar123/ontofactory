"""Release invariants on local Git objects; no credentials, provider calls, or deployment."""
from types import SimpleNamespace

import pytest

from test_pdd_bend import git


@pytest.fixture
def history(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    git(repo, "init", "-qb", "main")
    (repo / "app.py").write_text("value = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    git(repo, "checkout", "-qb", "factory/SALE")
    (repo / "app.py").write_text("value = 2\n")
    git(repo, "commit", "-qam", "reviewed")
    head = git(repo, "rev-parse", "HEAD").decode().strip()
    remote = tmp_path / "upstream.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(remote))
    return repo, base, head, remote


def test_independent_checkout_reads_exact_remote_ref_not_dirty_local_files(history, monkeypatch):
    from ontofactory.lifecycle import bend_transport as t
    repo, base, head, remote = history
    (repo / "app.py").write_text("uncommitted local version")
    monkeypatch.setattr(t, "_origin", lambda policy: (str(remote), "file"))
    policy = SimpleNamespace(base_branch="main", repository="test/store")
    with t.remote_checkout(repo, policy, object(), "factory/SALE", head, base) as clean:
        assert clean != repo and git(clean, "rev-parse", "HEAD").decode().strip() == head
        assert (clean / "app.py").read_text() == "value = 2\n"
        assert b"extraheader" not in (clean / ".git/config").read_bytes()
    with pytest.raises(ValueError):
        with t.remote_checkout(repo, policy, object(), "factory/SALE", base, base):
            pytest.fail("accepted a different remote head")


def test_replacement_push_is_an_exact_fast_forward(history, monkeypatch):
    from ontofactory.lifecycle import bend_transport as t

    repo, base, head, remote = history
    branch = "factory/SALE"
    ref = "refs/heads/" + branch
    monkeypatch.setattr(t, "_origin", lambda _: (str(remote), "file"))
    git(repo, "commit", "--allow-empty", "-qm", "replacement receipt")
    target = git(repo, "rev-parse", "HEAD").decode().strip()

    def push(previous, proposed):
        t.push_head(repo, SimpleNamespace(repository="test/store"), object(), branch, proposed,
                    expected_head=previous)

    # The remote has moved from base to head. A normal fast-forward to target would succeed,
    # but a replacement conditional on base must not modify it.
    with pytest.raises(ValueError):
        push(base, target)
    assert git(remote, "rev-parse", ref).decode().strip() == head
    with pytest.raises(ValueError):
        push(head, base)  # matching expected head does not authorize rewriting history
    assert git(remote, "rev-parse", ref).decode().strip() == head
    push(head, target)
    assert git(remote, "rev-parse", ref).decode().strip() == target


def test_squash_requires_exact_tree_and_parent_not_equal_commit_names(history):
    from ontofactory.lifecycle.bend_release import check_squash
    repo, base, head, _ = history
    tree = git(repo, "rev-parse", f"{head}^{{tree}}").decode().strip()
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "--squash", head)
    git(repo, "commit", "-qm", "squashed")
    merged = git(repo, "rev-parse", "HEAD").decode().strip()
    assert merged != head
    check_squash(repo, merged, base, tree)
    git(repo, "commit", "--allow-empty", "-qm", "later main, same files")
    later = git(repo, "rev-parse", "HEAD").decode().strip()
    with pytest.raises(ValueError):
        check_squash(repo, later, base, tree)
    with pytest.raises(ValueError):
        check_squash(repo, merged, base, "c"*40)


@pytest.mark.parametrize("folder", [".github", ".gitea"])
def test_checkout_control_change_cannot_be_pushed_as_an_enrolled_product(history, folder):
    from ontofactory.lifecycle.bend_release import guard_controls
    repo, base, head, _ = history
    guard_controls(repo, base, head)
    path = repo / folder / "workflows/ci.yml"
    path.parent.mkdir(parents=True)
    path.write_text("# changed test fixture")
    git(repo, "add", folder)
    git(repo, "commit", "-qm", "change CI definition")
    with pytest.raises(ValueError, match="controls"):
        guard_controls(repo, base, git(repo, "rev-parse", "HEAD").decode().strip())


def test_wrong_app_identity_is_rejected_before_receipt_or_remote_access(history):
    from ontofactory.lifecycle.bend_release import Delivery
    repo, _, _, _ = history
    token = lambda: pytest.fail("minted a credential for another app")
    token.app_id, token.repo = 58, "test/store"
    project = SimpleNamespace(github="test/store", default_branch="main", github_app=True)
    runner = SimpleNamespace(repo=repo, config=SimpleNamespace(project=project), _bend_lease=None,
                             github=SimpleNamespace(repo=project.github, token=token))
    with pytest.raises(ValueError, match="GitHub App"):
        Delivery(runner, SimpleNamespace(id="SALE"), SimpleNamespace(repository=project.github, base_branch="main", app_id=57))


def test_retry_revokes_the_prior_remote_check_even_if_the_base_preflight_fails(history):
    from ontofactory.config import from_dict
    from ontofactory.lifecycle import bend_release, bend_state
    repo, base, head, _ = history
    (repo / ".ontofactory").mkdir()
    (repo / ".ontofactory/config.toml").write_text('[pdd]\nbend_items = ["SALE"]\n')
    with bend_state.item_lease(repo, "SALE", state_dir=repo.parent / "operator") as lease:
        d = bend_release.Delivery.__new__(bend_release.Delivery)
        d.lease, d.head, d.pin, d.gate = lease, head, "1"*64, {"binary_sha256": "2"*64}
        d.i = SimpleNamespace(id="SALE", metrics={})
        d.context = {"head": head, "base": base}
        d.p = SimpleNamespace(repository="test/store", app_id=57)
        ticket = {"repository": "test/store", "head": head, "run": 421, "app": 57}
        d.journal = {"context": d.context, "pr": 42, "check": 421, "ci": "3"*64, "attempt": ticket}
        d.save()
        observed = []
        def finish(*args):
            observed.append(args)
            if len(observed) == 1:
                raise ValueError("provider unavailable")
        def moved(**_):
            raise ValueError("PR base moved")
        d.gh = SimpleNamespace(finish_bend_check=finish)
        d.repo = repo
        d.r = SimpleNamespace(config=from_dict({"pdd": {"bend_items": ["SALE"]}}), _log=lambda *a, **k: None)
        d.view = moved
        with pytest.raises(ValueError, match="provider unavailable"):
            d.ci()
        pending = lease.delivery_checkpoint()
        assert not pending.get("check") and pending["revoking"] == ticket
        d.journal = pending
        with pytest.raises(ValueError, match="PR base moved"):
            d.ci()
        assert observed == [(head, 421, 57, None)]*2
        assert not lease.delivery_checkpoint().get("revoking")


@pytest.mark.parametrize("state,merged,definitely_rejected,clear", [
    ("open", False, True, True), ("open", False, False, False),
    ("closed", False, False, True), ("closed", True, True, False)])
def test_restart_only_releases_merge_intent_after_authoritative_nonmerge(history, state, merged, definitely_rejected, clear):
    from ontofactory.lifecycle import bend_release
    _, base, head, _ = history
    intent = {"review": 812, "check": 3, "ci": "e"*64}
    ctx = {"repository": "test/store", "item": "SALE", "head": head, "base": base, "policy": "f"*64}
    j = {"context": ctx, "pr": 42, "intent": intent, "rejected": intent if definitely_rejected else None}
    gh = SimpleNamespace(release_pr=lambda n: dict(number=n, state=state, merged=merged, head_repo="test/store",
        base_repo="test/store", head_ref="factory/SALE", base_ref="main", head_sha=head, base_sha="c"*40))
    policy = SimpleNamespace(repository="test/store", base_branch="main", sha256="f"*64)
    result = bend_release.reconciled_rejection(gh, policy, j)
    if clear:
        assert result and not result.get("intent") and not result.get("review")
    else:
        assert result is None
