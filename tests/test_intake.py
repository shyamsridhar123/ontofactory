"""The intake filter (lifecycle/intake.py): the factory takes an issue only when it carries factory:go, an allowed login
opened it, and an allowed login put the label on it. GitHub.issue_label_actor reads who put a label on from the
issue's events."""

import json
import subprocess

import pytest

from ontofactory.engine import github
from ontofactory.engine.github import GitHub
from ontofactory.lifecycle.intake import GO_LABEL, refusal

ALLOW = ["owner-a", "Owner-B"]


def test_an_allowed_author_and_labeler_are_admitted():
    assert refusal("owner-a", ["finance", GO_LABEL], "owner-b", ALLOW) is None


def test_logins_and_the_label_ignore_case():
    assert refusal("OWNER-A", ["Factory:Go"], "owner-B", ALLOW) is None


def test_an_issue_without_the_label_is_refused():
    assert "no factory:go label" in refusal("owner-a", ["finance"], "owner-a", ALLOW)


@pytest.mark.parametrize("author", ["outsider", "", None, "owner-a-fork"])
def test_a_canary_from_an_outside_author_is_refused(author):
    why = refusal(author, [GO_LABEL], "owner-a", ALLOW)
    assert why and "opened by" in why and "[intake] allow" in why


@pytest.mark.parametrize("actor", ["outsider", None])
def test_a_label_put_on_by_an_outsider_is_refused(actor):
    why = refusal("owner-a", [GO_LABEL], actor, ALLOW)
    assert why and "put on by" in why


def test_an_empty_allow_list_admits_nobody():
    assert refusal("owner-a", [GO_LABEL], "owner-a", []) is not None


def events(*rows):
    return [{"event": kind, "label": {"name": name}, "actor": {"login": who}} for kind, name, who in rows]


def gh_reply(monkeypatch, data):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(e) for e in data), "")

    monkeypatch.setattr(github.subprocess, "run", run)
    return calls


def test_the_label_actor_is_who_put_the_label_on_last(monkeypatch):
    calls = gh_reply(monkeypatch, events(("labeled", GO_LABEL, "outsider"), ("unlabeled", GO_LABEL, "owner-a"),
                                         ("labeled", "finance", "outsider"), ("labeled", "factory:go", "owner-a")))
    assert GitHub("o/r").issue_label_actor("https://github.com/o/r/issues/7", GO_LABEL) == "owner-a"
    assert calls[0][:3] == ["gh", "api", "--paginate"] and "repos/o/r/issues/7/events" in calls[0]


def test_a_label_taken_off_again_has_no_actor(monkeypatch):
    gh_reply(monkeypatch, events(("labeled", GO_LABEL, "owner-a"), ("unlabeled", GO_LABEL, "owner-a")))
    assert GitHub("o/r").issue_label_actor(7, GO_LABEL) is None


def test_a_relabel_by_an_outsider_wins_over_an_earlier_allowed_one(monkeypatch):
    gh_reply(monkeypatch, events(("labeled", GO_LABEL, "owner-a"), ("unlabeled", GO_LABEL, "outsider"),
                                 ("labeled", GO_LABEL, "outsider")))
    assert GitHub("o/r").issue_label_actor(7, GO_LABEL) == "outsider"
