"""The intake filter: which issues the factory takes.

Anyone can open an issue on a public repository, and issue text reaches the agents. So when [intake] allow is set,
the runner takes an issue only when it carries the factory:go label, a login in the list opened it, and a login in
the list put the label on it: the actor of the label's last `labeled` event, after any `unlabeled` one. Only people
with triage rights can label an issue, but one of them could label an outsider's issue, so the author counts too.
GitHub logins and label names ignore case.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

GO_LABEL = "factory:go"


def refusal(author: str | None, labels: Iterable[str], label_actor: str | None, allow: Sequence[str]) -> str | None:
    """Why the factory does not take the issue, or None when it does. An empty allow list admits nobody."""
    allowed = {login.strip().lower() for login in allow} - {""}
    if GO_LABEL not in {label.lower() for label in labels}:
        return f"no {GO_LABEL} label"
    if (author or "").lower() not in allowed:
        return f"opened by {author or 'an author GitHub does not name'}, who is not in [intake] allow"
    if (label_actor or "").lower() not in allowed:
        return f"{GO_LABEL} put on by {label_actor or 'nobody GitHub names'}, who is not in [intake] allow"
    return None


def check(github, ref: str | int, allow: Sequence[str]) -> str | None:
    """refusal() for an issue as GitHub has it now: its author and labels, and who put GO_LABEL on it."""
    issue = github.issue_view(ref)
    labels = [x if isinstance(x, str) else x.get("name", "") for x in issue.get("labels") or []]
    labeled = GO_LABEL in {label.lower() for label in labels}
    actor = github.issue_label_actor(ref, GO_LABEL) if labeled else None
    return refusal((issue.get("author") or {}).get("login"), labels, actor, allow)
