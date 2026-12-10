"""Transfer exact Git objects using a disposable host-owned Git configuration. Never use a candidate's remote URL."""
from __future__ import annotations

import os
import re
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from ..pdd import bend_cell
from ..pdd.bend_app_snapshot import GitInputs
from .integrity import _commit


def _origin(repository):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repository):
        raise ValueError("invalid operator GitHub repository")
    return f"https://github.com/{repository}.git", "https"


@contextmanager
def _transport(repo, repository, github):
    with tempfile.TemporaryDirectory(prefix="ontofactory-release-git-") as raw:
        temp = Path(raw).resolve()
        if temp.is_relative_to(repo.resolve()):
            raise ValueError("release transport must be outside the candidate")
        clone = temp / "candidate"
        clone.mkdir()
        plumbing = GitInputs(repo.resolve(), temp, time.monotonic() + 180)
        url, protocol = _origin(repository)

        def git(*args, transport=None):
            env = {**plumbing.env, "HOME": str(temp), "XDG_CONFIG_HOME": str(temp),
                   "GIT_GRAFT_FILE": os.devnull, "GIT_ALLOW_PROTOCOL": transport or "", "GCM_INTERACTIVE": "never"}
            if transport == "https":
                auth = github.git_env()
                if not auth or auth.get("GIT_CONFIG_KEY_0") != "http.https://github.com/.extraheader":
                    raise ValueError("Bend releases require an authenticated factory GitHub App")
                env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
                           GIT_CONFIG_VALUE_0=auth["GIT_CONFIG_VALUE_0"])
            fixed = ["core.hooksPath=" + os.devnull, "core.fsmonitor=false", "core.autocrlf=false",
                     "core.protectNTFS=true", "core.symlinks=false", "credential.helper=", "gc.auto=0",
                     "submodule.recurse=false", "http.followRedirects=false", "fetch.fsckObjects=true"]
            command = [plumbing.exe, "--no-pager", "--no-replace-objects", "-C", str(clone),
                       *(v for setting in fixed for v in ("-c", setting)), *args]
            result = bend_cell._capture(command, temp, env, time.monotonic() + 120, 65536)
            if result.error or result.returncode:
                # Remote errors and URLs are not proof diagnostics and must not enter the public factory log.
                raise ValueError(f"release Git {args[0]} failed ({result.error or result.returncode})")
            return result.stdout.decode("utf-8").strip()

        git("init", "--quiet", "--template=", "-b", "factory-transport")
        yield clone, git, url, protocol


def _branch(git, name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", name):
        raise ValueError("invalid release branch")
    ref = "refs/heads/" + name
    git("check-ref-format", ref)
    return ref


def _push(repo, repository, github, head, *, branch=None, log_item=None):
    with _transport(repo, repository, github) as (_, git, url, protocol):
        if log_item is None:
            ref = _branch(git, branch)
        else:
            from ..pdd.bend_manifest import validate_items
            validate_items([log_item])
            ref = f"refs/ontofactory/{log_item}/{_commit(head)}"
        git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", str(repo.resolve()), _commit(head),
            transport="file")
        git("push", "--quiet", "--no-verify", url, f"{head}:{ref}", transport=protocol)


def push_head(repo, policy, github, branch, head):
    """Only transport the receipt commit. No forced update or credential in the source checkout."""
    _push(repo, policy.repository, github, head, branch=branch)


def push_log(repo, repository, github, item, head):
    """Publish a factory log object to the operator-selected repository, not a configurable remote."""
    _push(repo, repository, github, head, log_item=item)


def log_ancestors(repo, head, protected):
    """Protected commits a push of head could carry. Unknown or incomplete local history is not disjoint."""
    from .bend_state import _read_git

    try:
        if _read_git(repo, "rev-parse", "--is-shallow-repository").strip() != b"false":
            return None
        # _read_git disables replacement objects, grafts and lazy fetches and bounds time/output.
        history = _read_git(repo, "-c", "core.commitGraph=false", "rev-list", _commit(head), "--")
        return protected & set(history.decode("ascii").splitlines())
    except (ValueError, OSError):
        return None


@contextmanager
def remote_checkout(repo, policy, github, branch, head, base=None):
    """Read back the actual pushed branch (and, for CI, base) before exposing any candidate files."""
    with _transport(repo, policy.repository, github) as (clone, git, url, protocol):
        refs = [_branch(git, branch) + ":refs/ontofactory/candidate"]
        if base is not None:
            refs.append(_branch(git, policy.base_branch) + ":refs/ontofactory/base")
        git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", url, *refs, transport=protocol)
        if (git("rev-parse", "refs/ontofactory/candidate^{commit}") != _commit(head)
                or (base is not None and git("rev-parse", "refs/ontofactory/base^{commit}") != _commit(base))):
            raise ValueError("remote release candidate or base changed")
        inputs = GitInputs(clone, clone.parent, time.monotonic() + 60)
        tree = inputs.tree(head)
        if (len(tree) > 16000 or any(mode not in (b"100644", b"100755") or kind != b"blob"
                                    for mode, kind, _, _ in tree.values())
                or sum(int(meta[3]) for meta in tree.values()) > 256 * 1024**2):
            raise ValueError("release checkout must be a bounded tree of regular files")
        git("checkout", "--quiet", "--detach", "--no-recurse-submodules", head)
        yield clone
