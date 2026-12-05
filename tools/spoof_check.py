"""Check that a person's token cannot fake the factory's required check, factory-ci, on a repository's default branch.

    python tools/spoof_check.py --repo OWNER/NAME [--cleanup]

It keeps one throwaway branch, factory-spoof-probe, and one open pull request from it. Each run adds a commit to the
branch through the API, with [skip ci] in its message so no workflow starts. Then, signed in as the operator through
gh, it tries to create a factory-ci check run and posts a factory-ci commit status of success on that head, and reads
whether GitHub would merge the pull request. Exit 0 when:

- GitHub refuses the person's check run (only an App can create one);
- with the person's status alone the pull request is blocked, and a merge with the person's token is refused;
- once the factory's App posts its own factory-ci check run (engine/app.py), the pull request is no longer blocked.

It never merges on purpose: it asks for a merge only while GitHub reports the pull request blocked, and a merge that
goes through is a failure it reports. --cleanup closes the pull request and deletes the branch, and checks nothing.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ontofactory.engine import app  # noqa: E402
from ontofactory.engine.github import CHECK_RUN, GitHub  # noqa: E402

BRANCH = "factory-spoof-probe"
MERGEABLE = {"CLEAN", "UNSTABLE", "HAS_HOOKS"}
GH = shutil.which("gh") or "gh"


def api(method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    """A gh api call as the operator: (exit code, stdout or stderr)."""
    argv = [GH, "api", "--method", method, path, *(["--input", "-"] if body is not None else [])]
    proc = subprocess.run(argv, input=json.dumps(body) if body is not None else None, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else proc.stderr + proc.stdout).strip()


def must(method: str, path: str, body: dict | None = None) -> dict:
    code, out = api(method, path, body)
    if code:
        raise SystemExit(f"spoof_check: {method} {path} failed: {out[-400:]}")
    return json.loads(out) if out else {}


def probe_head(repo: str, base: str) -> str:
    """A new commit on BRANCH (from the default branch when BRANCH does not exist): one file, spoof-probe.txt."""
    code, out = api("GET", f"repos/{repo}/git/ref/heads/{BRANCH}")
    parent = json.loads(out)["object"]["sha"] if code == 0 else must("GET", f"repos/{repo}/git/ref/heads/{base}")[
        "object"]["sha"]
    tree = must("GET", f"repos/{repo}/git/commits/{parent}")["tree"]["sha"]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tree = must("POST", f"repos/{repo}/git/trees", {"base_tree": tree, "tree": [
        {"path": "spoof-probe.txt", "mode": "100644", "type": "blob", "content": f"spoof probe {stamp}\n"}]})["sha"]
    sha = must("POST", f"repos/{repo}/git/commits", {"message": f"spoof probe {stamp}: never merge [skip ci]",
                                                     "tree": tree, "parents": [parent]})["sha"]
    if code == 0:
        must("PATCH", f"repos/{repo}/git/refs/heads/{BRANCH}", {"sha": sha, "force": False})
    else:
        must("POST", f"repos/{repo}/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": sha})
    return sha


def probe_pr(repo: str, base: str) -> int:
    open_ = must("GET", f"repos/{repo}/pulls?head={repo.split('/')[0]}:{BRANCH}&state=open")
    if open_:
        return open_[0]["number"]
    return must("POST", f"repos/{repo}/pulls", {
        "head": BRANCH, "base": base, "title": "Spoof probe: never merge",
        "body": "tools/spoof_check.py opens this pull request to check that a person's token cannot fake the "
                f"factory's {CHECK_RUN} check. It is closed and its branch deleted when the check is done."})["number"]


def merge_state(repo: str, number: int, head: str, wait_s: float = 90) -> str:
    """GitHub's mergeStateStatus once it is computed for head (UNKNOWN until then)."""
    deadline, state = time.monotonic() + wait_s, "UNKNOWN"
    while time.monotonic() < deadline:
        proc = subprocess.run([GH, "pr", "view", str(number), "--repo", repo, "--json", "mergeStateStatus,headRefOid"],
                              capture_output=True, encoding="utf-8", errors="replace", timeout=120)
        view = json.loads(proc.stdout) if proc.returncode == 0 else {}
        state = view.get("mergeStateStatus", "UNKNOWN") if view.get("headRefOid") == head else "UNKNOWN"
        if state != "UNKNOWN":
            return state
        time.sleep(5)
    return state


def cleanup(repo: str) -> int:
    for pr in must("GET", f"repos/{repo}/pulls?head={repo.split('/')[0]}:{BRANCH}&state=open"):
        must("PATCH", f"repos/{repo}/pulls/{pr['number']}", {"state": "closed"})
        print(f"spoof_check: closed pull request {pr['number']}")
    code, out = api("DELETE", f"repos/{repo}/git/refs/heads/{BRANCH}")
    print(f"spoof_check: deleted branch {BRANCH}" if code == 0 else f"spoof_check: branch not deleted: {out[-200:]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", required=True, help="owner/name")
    p.add_argument("--cleanup", action="store_true", help="close the probe pull request and delete its branch")
    args = p.parse_args(argv)
    repo = args.repo
    if args.cleanup:
        return cleanup(repo)
    base = must("GET", f"repos/{repo}")["default_branch"]
    head = probe_head(repo, base)
    number = probe_pr(repo, base)
    print(f"spoof_check: pull request {number}, head {head[:12]}")
    failed = []
    code, out = api("POST", f"repos/{repo}/check-runs", {"name": CHECK_RUN, "head_sha": head,
                                                         "status": "completed", "conclusion": "success"})
    print(f"spoof_check: a {CHECK_RUN} check run with the person's token: "
          f"{'created' if code == 0 else 'refused: ' + out.splitlines()[0][:160]}")
    if code == 0:
        failed.append("GitHub took a check run from a person's token")
    must("POST", f"repos/{repo}/statuses/{head}", {"state": "success", "context": CHECK_RUN,
                                                   "description": "spoof probe: posted with a person's token"})
    state = merge_state(repo, number, head)
    print(f"spoof_check: with the person's {CHECK_RUN} status, the pull request is {state}")
    if state in MERGEABLE:
        failed.append(f"a person's {CHECK_RUN} status leaves the pull request mergeable ({state})")
    elif state == "BLOCKED":
        code, out = api("PUT", f"repos/{repo}/pulls/{number}/merge", {"merge_method": "squash", "sha": head})
        print(f"spoof_check: a merge with the person's token: {'MERGED' if code == 0 else 'refused: ' + out[:200]}")
        if code == 0:
            failed.append("the person's token merged the probe")
    else:
        failed.append(f"merge state {state}, neither blocked nor mergeable")
    if not (app.APP_DIR / "app.json").is_file():
        failed.append(f"no GitHub App saved under {app.APP_DIR.name}: run tools/github_app.py first")
    else:
        GitHub(repo, token=app.AppToken(repo)).check_run(head, "success", "spoof probe: the App's own check run",
                                                         "tools/spoof_check.py posts this as the positive control.")
        state = merge_state(repo, number, head)
        for _ in range(6):  # the merge state can lag the check run by a few seconds
            if state != "BLOCKED":
                break
            time.sleep(10)
            state = merge_state(repo, number, head)
        print(f"spoof_check: with the App's {CHECK_RUN} check run, the pull request is {state}")
        if state not in MERGEABLE:
            failed.append(f"the App's {CHECK_RUN} check run leaves the pull request {state}")
    print("spoof_check: PASS" if not failed else f"spoof_check: FAIL {'; '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
