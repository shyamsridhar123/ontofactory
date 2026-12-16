"""ontofactory metrics splits merged items by who approved them (#65).

An approval is a human line in the factory log, factory-runs/attempts.jsonl, beside the run record. Each merged item
counts once, by the approver_kind of its approval line. A merged item with no approval line counts as unknown, not as
zero.
"""

import json

from ontofactory.cli import main
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle.model import Item, Stage, save_items
from ontofactory.lifecycle.runner import LOG_FILE, RECORD_FILE

SPLIT = "merged_by_approver"  # the summary figure: merged items per approval kind
APPROVER = "sandbox-operator (simulated Larkspur approver)"
LARKSPUR = f'[approval]\napprover = "{APPROVER}"\n'  # the config that sets the simulated approver
TS, HEAD, AT = "2026-11-26T09:00:00+00:00", "b" * 40, "1" * 40
ISSUE = "https://github.com/o/r/issues/{}".format


def merged(item_id, number, **fields):
    """An item whose pull request merged, as the runner records it."""
    return Item(id=item_id, type="feature", pr_url=f"https://github.com/o/r/pull/{number}",
                route={"lane": "test", "abstained": False, "probabilities": {}},
                stages=[Stage("approve", "passed"), Stage("merge", "passed")], **fields)


def approval(item_id, kind, **extra):
    """An approval line: runner._approve logs simulated ones, the Bend release review logs person ones."""
    return dict(item=item_id, kind="human", action="approval", approver_kind=kind, active_minutes=0, **extra)


def target(repo, items, lines=(), config=""):
    """A target repository with its run record and, when lines are given, its factory log."""
    (repo / ".ontofactory").mkdir(parents=True)
    (repo / ".ontofactory" / "config.toml").write_text(config, encoding="utf-8")
    save_items(repo / RECORD_FILE, items)
    for line in lines:  # append() refuses any line the mission gate would refuse
        attempts.append((repo / RECORD_FILE).parent / LOG_FILE, {"ts": TS, "sha": HEAD, "ontofactory_commit": AT,
                                                                 **line})
    return repo


def summary(capsys, repo):
    code = main(["metrics", "--repo", str(repo)])
    out, err = capsys.readouterr()
    assert code == 0, err
    return json.loads(out)["summary"]


def test_metrics_reports_merged_items_by_approval_kind(tmp_path, capsys):
    """Each merged item counts once, by its approval line: person, simulated or agent, else unknown. An approve stage
    that ran twice counts its item once. An approval on a pull request that never merged counts nowhere."""
    unmerged = Item(id="LFS-6", pr_url="https://github.com/o/r/pull/9",
                    stages=[Stage("approve", "passed"), Stage("merge", "failed")])
    items = [merged("LFS-1", 3), merged("LFS-2", 4), merged("LFS-3", 5), merged("SALE", 6), merged("LFS-4", 7),
             unmerged]
    lines = [approval("LFS-1", "simulated", by=APPROVER),
             approval("LFS-2", "simulated", by=APPROVER),
             approval("LFS-2", "simulated", by=APPROVER),  # approve ran again after a restart
             approval("LFS-3", "agent", by="review-agent"),
             approval("SALE", "person", by="fixture", review_id=812, head=HEAD),
             approval("LFS-6", "person", by="Dana")]
    s = summary(capsys, target(tmp_path, items, lines, LARKSPUR))
    assert s[SPLIT] == {"person": 1, "simulated": 2, "agent": 1, "unknown": 1}  # LFS-4 has no approval line
    assert sum(s[SPLIT].values()) == s["merged"] == 5


def test_a_merged_item_with_no_approval_line_counts_as_unknown(tmp_path, capsys):
    """Items merged before the factory log existed count as unknown, not as zero. So does a merged item whose log has
    no approval line. A person's answer to a decision card is not an approval."""
    old = target(tmp_path / "old", [merged("LFS-1", 3), merged("LFS-2", 4)])  # no factory log
    assert summary(capsys, old)[SPLIT] == {"person": 0, "simulated": 0, "agent": 0, "unknown": 2}

    lines = [dict(item="LFS-1", kind="human", action="card", approver_kind="person", active_minutes=3, cards=[1],
                  by="Dana"),
             dict(item="LFS-1", kind="stage", stage="approve", status="passed"),
             approval("LFS-2", "simulated", by=APPROVER)]
    logged = target(tmp_path / "logged", [merged("LFS-1", 3), merged("LFS-2", 4)], lines, LARKSPUR)
    assert summary(capsys, logged)[SPLIT] == {"person": 0, "simulated": 1, "agent": 0, "unknown": 1}


def test_a_bend_item_merged_after_its_release_review_counts_as_person(tmp_path, capsys):
    """The Larkspur config sets the simulated approver, so the approve stage of a Python-path item logs a simulated
    approval. A Bend item's release review logs a person approval (bend_release.Delivery.current_review). Merge logs
    another one when it reads a new review. The Bend item counts once, as person."""
    review = {"id": 813, "user_id": 7, "commit": HEAD, "login": "fixture"}
    sale = merged("SALE", 42, metrics={"bend_delivery": {"receipt_head": HEAD, "pr": 42, "review": review,
                                                         "merged": "c" * 40}})
    lines = [dict(item="SALE", kind="human", action="card", approver_kind="person", active_minutes=0.0, cards=[1],
                  by="operator"),
             approval("SALE", "person", by="fixture", review_id=812, head=HEAD),
             approval("SALE", "person", by="fixture", review_id=813, head=HEAD),
             approval("LFS-1", "simulated", by=APPROVER)]
    repo = target(tmp_path, [sale, merged("LFS-1", 3)], lines, LARKSPUR)
    assert summary(capsys, repo)[SPLIT] == {"person": 1, "simulated": 1, "agent": 0, "unknown": 0}


def test_guard_existing_figures_do_not_change(tmp_path, capsys):
    """Guard: the approval lines change none of the figures that metrics reported before. These are merged, change
    failure rate, escaped defects and agent cost."""
    items = [merged("LFS-1", 3, metrics={"agent_cost_usd": 1.25}), merged("LFS-2", 4, metrics={"agent_cost_usd": 2.0}),
             Item(id="INC-9", type="incident", issue_url=ISSUE(9), suspects=["https://github.com/o/r/pull/3"],
                  route={"lane": "human", "abstained": True, "probabilities": {}}),
             Item(id="LFS-3", pr_url="https://github.com/o/r/pull/5", stages=[Stage("merge", "failed")],
                  metrics={"agent_cost_usd": 0.5})]
    expected = {"items": 4, "by_lane": {"human": 1, "test": 2, "unrouted": 1}, "abstentions": 1, "merged": 2,
                "failed_changes": ["LFS-1"], "change_failure_rate": 0.5,
                "escaped_defects": {"merged": 2, "defects": 1, "with_defects": 1, "rate": 0.5,
                                    "items": {"LFS-1": [{"source": "incident", "ref": ISSUE(9)}]}},
                "agent_cost_usd": 3.75}
    lines = [approval("LFS-1", "simulated", by=APPROVER), approval("LFS-2", "person", by="Dana")]
    for repo in (target(tmp_path / "bare", items, config=LARKSPUR),
                 target(tmp_path / "logged", items, lines, LARKSPUR)):
        s = summary(capsys, repo)
        assert {k: s.get(k) for k in expected} == expected
