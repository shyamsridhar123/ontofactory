"""Use the protected v2 gate to withdraw a stale App check before any log anchoring."""
import pytest

from ontofactory.adapters.frappe import qualification
from ontofactory.lifecycle import bend_state
from test_frappe_log_publication import ITEM, audit, checked, paths, record_gate


@pytest.mark.parametrize("change", ["missing-file", "removed-selection", "merge-outstanding"])
def test_stale_profile_checks_are_reconciled_before_local_work(audit, monkeypatch, change):
    a = audit
    gate = record_gate(a, profiled=True)
    if change != "removed-selection":
        monkeypatch.setenv(qualification.profile_env, "missing-profile")

        def missing(*_):
            raise FileNotFoundError("missing selected profile")

        monkeypatch.setattr(qualification, "load_profile", missing)
    r = a.new()
    monkeypatch.setattr(r, "_anchor", lambda: pytest.fail("anchored before checking profile"))
    ticket = dict(repository=a.gh.repo, head=gate["revision"], run=421, app=a.policy.app_id)
    r._bend_transport_policy = a.policy
    with bend_state.item_lease(a.repo, ITEM) as r._bend_lease:
        pin = r._bend_lease.checkpoint(a.approval).application_sha256
        journal = dict(context=dict(item=ITEM, head=ticket["head"], gate=pin, repository=a.gh.repo,
                                    policy=a.policy.sha256), attempt=ticket, pr=42, ci="3"*64, check=421)
        if change == "merge-outstanding":
            journal.update(intent={"check": 421, "ci": journal["ci"], "review": 812}, review={"id": 812})
            a.gh.release_pr.return_value = {"merged": True}
        r._bend_lease.save_delivery(journal)
        with pytest.raises((ValueError, FileNotFoundError), match="profile|reconcile"):
            r._ready(ITEM)
        saved = r._bend_lease.delivery_checkpoint()
    if change == "merge-outstanding":
        assert saved == journal
        a.gh.release_pr.assert_called_once_with(42)
        a.gh.finish_bend_check.assert_not_called()
    else:
        a.gh.finish_bend_check.assert_called_once_with(ticket["head"], 421, a.policy.app_id, None)
        assert not any(saved.get(key) for key in ("ci", "check", "attempt", "revoking"))
