"""Resume a head-pinned merge whose response was lost, using the real release journal."""
import json

import pytest

from ontofactory import config
from ontofactory.lifecycle.model import load
from test_bend_delivery_enrollment import checked, delivery, issued_ci, paths, resume_runner
from test_pdd_bend import git


@pytest.mark.parametrize("change_at", ["final-pr-read", "intent-write", "remove-toml-after-intent"])
def test_changed_enrollment_does_not_dispatch_or_leave_an_unsent_merge(delivery, monkeypatch, change_at):
    d, registry, events = delivery
    if change_at == "remove-toml-after-intent":
        registry.write_text("{}")  # SALE is enrolled only by the checkout, also present in the runner's cache.
    issued_ci(d)

    def change():
        if change_at == "remove-toml-after-intent":
            (d.repo / ".ontofactory/config.toml").write_text("[pdd]\nbend_items = []\n")
        else:
            registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))

    if change_at == "final-pr-read":
        original = d.gh.release_pr

        def read_pr(number):
            view = original(number)
            if d.journal.get("review"):
                change()
            return view

        monkeypatch.setattr(d.gh, "release_pr", read_pr)
    else:
        original = d.save

        def save(**fields):
            original(**fields)
            if fields.get("intent"):
                change()

        monkeypatch.setattr(d, "save", save)
    with pytest.raises(ValueError, match="exactly one enrolled Bend item"):
        d.merge()
    assert events == [("finish", (d.head, 421, 57, None))]
    assert not any(d.lease.delivery_checkpoint().get(k) for k in ("intent", "attempt", "check", "ci", "review"))


@pytest.mark.parametrize("drift", ["test-image", "enrollment"])
def test_lost_merge_response_keeps_evidence_until_exact_squash_is_confirmed(delivery, monkeypatch, drift):
    d, registry, events = delivery
    ci = issued_ci(d)
    review = d.current_review()
    runner, item, _ = resume_runner(d, monkeypatch, through="approve")
    monkeypatch.setattr(config, "bend_release_policy", lambda repo: d.p)
    monkeypatch.setattr(runner, "_anchor", lambda: None)  # unrelated log-status transport
    view = d.gh.release_pr(42)
    squash = git(d.repo, "commit-tree", ci["tree"], "-p", d.base, "-m", "Accepted squash").decode().strip()

    def accept_then_disconnect(pr, head):
        events.append(("merge", (pr, head)))
        view.update(state="closed", merged=True, merge_sha=squash)
        raise TimeoutError("merge response lost")

    monkeypatch.setattr(d.gh, "merge_bend_pr", accept_then_disconnect)
    monkeypatch.setattr(d.gh, "release_pr", lambda n: view)
    monkeypatch.setattr(d.gh, "branch_head", lambda _: squash if view["merged"] else d.base)

    def resume(stop_after):
        return runner._run_item(item.id, None, None, stop_after, None, 0)

    assert "merge response lost" in resume("merge").stage("merge").evidence
    reserved = d.lease.delivery_checkpoint()
    assert reserved["intent"] == {"ci": reserved["ci"], "check": 421, "review": review["id"]}
    original = registry.read_bytes()
    with monkeypatch.context() as patch:
        if drift == "test-image":
            patch.setenv("ONTOFACTORY_BEND_PYTHON_IMAGE", "sha256:" + "5" * 64)
        else:
            registry.write_text(json.dumps({str(d.repo.resolve()): ["SALE", "LIMIT"]}))
        with pytest.raises(ValueError, match="reconcile"):
            resume("implement")
    assert d.lease.delivery_checkpoint() == reserved
    saved = load(runner.record_path).item(item.id)
    assert all(saved.done(s) for s in ("verify", "pr", "ci", "approve"))
    assert not saved.done("merge") and not saved.stage("deploy")

    registry.write_bytes(original)
    with monkeypatch.context() as patch:
        patch.setattr(d.gh, "release_review", lambda *a, **k: None)
        assert "review reserved before merge" in resume("merge").stage("merge").evidence
        assert d.lease.delivery_checkpoint() == reserved
    assert resume("merge").done("merge")
    assert d.lease.delivery_checkpoint()["merged"] == squash
    assert events == [("merge", (42, d.head))]


def test_only_confirmed_nonmerge_allows_automatic_verification_rewind(delivery, monkeypatch):
    d, _, events = delivery
    issued_ci(d)
    review = d.current_review()
    d.save(intent={"ci": d.journal["ci"], "check": d.journal["check"], "review": review["id"]})
    reserved = d.lease.delivery_checkpoint()
    runner, item, _ = resume_runner(d, monkeypatch, through="approve")
    monkeypatch.setenv("ONTOFACTORY_BEND_PYTHON_IMAGE", "sha256:" + "5" * 64)
    view = d.gh.release_pr(42)
    lookups = []

    def release_pr(pr):
        lookups.append(pr)
        if len(lookups) == 1:
            raise ConnectionError("merge status unavailable")
        return view

    monkeypatch.setattr(d.gh, "release_pr", release_pr)

    def resume():
        return runner._run_item(item.id, None, None, "implement", None, 0)

    for error, message in [(ConnectionError, "merge status unavailable"), (ValueError, "reconcile")]:
        with pytest.raises(error, match=message):
            resume()
        assert d.lease.delivery_checkpoint() == reserved
        assert load(runner.record_path).item(item.id).done("approve")
        assert not events
    view["state"] = "closed"  # GitHub now confirms the request cannot land.
    rewound = resume()
    assert not rewound.stage("verify") and not rewound.stage("ci")
    journal = d.lease.delivery_checkpoint()
    assert not any(journal.get(k) for k in ("pr", "intent", "attempt", "check", "ci", "review", "revoking"))
    assert lookups == [42, 42, 42]
    assert events == [("finish", (d.head, 421, 57, None))]
