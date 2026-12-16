"""Plant a smoke failure in a release and check that the release guard redeploys the last good image.

    python tools/release_drill.py --repo PATH [--project NAME] [--plant FILE] [--after LINE] [--line TEXT]

PATH is the target repository's checkout. Its config needs [deploy] command and [smoke] command; the guard under test
is [deploy] good_command and rollback_command, which the runner's smoke stage runs (lifecycle/runner.py). The drill:

1. reads the revision the sandbox runs, the org.opencontainers.image.revision label on the backend container of the
   compose project, and runs smoke on it; when either fails, it changes nothing and exits 2;
2. marks that release good with good_command, as the runner does after a passing smoke;
3. deploys a scratch checkout of that revision plus one planted commit, never pushed: --line inserted after --after in
   --plant, by default a frappe.throw at the top of the Larkspur sandbox's Sales Order hook, which smoke catches;
4. runs the runner's smoke stage from PATH, as a run does, which fails on that release and should redeploy the last
   good image;
5. passes (exit 0) when the sandbox runs the good revision again and smoke passes on it.

Whatever happens, a sandbox left on another revision is redeployed from a clean checkout of the good revision, which
needs no part of the guard. The drill builds the sandbox image, so it takes several minutes.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ontofactory.config import load_config  # noqa: E402
from ontofactory.lifecycle.model import Item  # noqa: E402
from ontofactory.lifecycle.runner import Runner, StageError  # noqa: E402

ITEM = Item(id="DRILL-1")


class NoGitHub:
    """The drill's runner runs commands only: no call reaches GitHub or an agent."""

    calls: list = []


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, encoding="utf-8", check=True).stdout.strip()


def deployed(repo: Path, project: str) -> str | None:
    """The full commit the sandbox's backend container was built from, or None."""
    ids = subprocess.run(["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={project}",
                          "--filter", "label=com.docker.compose.service=backend"],
                         capture_output=True, encoding="utf-8").stdout.split()
    if len(ids) != 1:
        return None
    label = subprocess.run(["docker", "inspect", ids[0], "--format",
                            '{{ index .Config.Labels "org.opencontainers.image.revision" }}'],
                           capture_output=True, encoding="utf-8").stdout.strip()
    proc = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{label}^{{commit}}"], cwd=repo,
                          capture_output=True, encoding="utf-8")
    return proc.stdout.strip() or None


def runner(work: Path, config) -> Runner:
    return Runner(work, config, engine=object(), github=NoGitHub())


def scratch(repo: Path, commit: str) -> Path:
    work = Path(tempfile.mkdtemp(prefix="ontofactory-drill-")) / "checkout"
    git(repo, "worktree", "add", "--detach", str(work), commit)
    return work


def drop(repo: Path, work: Path) -> None:
    subprocess.run(["git", "worktree", "remove", "--force", str(work)], cwd=repo, capture_output=True)
    shutil.rmtree(work.parent, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--project", default="larkspur", help="the sandbox's compose project")
    p.add_argument("--plant", default="larkspur/discount_approval.py")
    p.add_argument("--after", default="def check_discount_transition(doc, method=None):")
    p.add_argument("--line", default='\tfrappe.throw("release drill: a planted failure")')
    args = p.parse_args(argv)
    repo = args.repo.resolve()
    config = load_config(repo)
    if not (config.deploy.command and config.smoke.command):
        print("release_drill: the config needs [deploy] command and [smoke] command")
        return 2
    good = deployed(repo, args.project)
    if good is None:
        print(f"release_drill: no backend container of project {args.project} with a revision this repository has")
        return 2
    base, smoke, deploy = runner(repo, config), config.smoke.pass_env, config.deploy.pass_env
    try:
        base._shell(config.smoke.command, ITEM, smoke)
    except StageError as exc:
        print(f"release_drill: smoke fails before the drill, so it does not start: {exc}")
        return 2
    print(f"release_drill: the sandbox runs {good[:12]} and smoke passes")
    if good_command := getattr(config.deploy, "good_command", ""):
        print(f"release_drill: marked good: {base._shell(good_command, ITEM, deploy)}")
    failed: list[str] = []
    work = scratch(repo, good)
    try:
        path = work / args.plant
        text = path.read_bytes().decode("utf-8")
        nl = "\r\n" if "\r\n" in text else "\n"  # the checkout's own line endings
        if text.count(args.after + nl) != 1:
            raise SystemExit(f"release_drill: {args.after!r} is not one line of {args.plant}")
        path.write_bytes(text.replace(args.after + nl, f"{args.after}{nl}{args.line}{nl}").encode("utf-8"))
        git(work, "-c", "user.name=release drill", "-c", "user.email=drill@example.invalid", "commit", "-q", "-am",
            "release drill: a planted failure, never pushed")
        planted = runner(work, config)
        print(f"release_drill: deployed the planted release: {planted._shell(config.deploy.command, ITEM, deploy)}")
        try:  # from the factory's checkout, as in a run: the planted one may predate the guard's commands
            status, said = base._smoke(ITEM)
            failed.append(f"the smoke stage {status} on the planted release: {said}")
        except StageError as exc:
            print(f"release_drill: the smoke stage failed, as it should: {exc}")
        now = deployed(repo, args.project)
        print(f"release_drill: the sandbox now runs {(now or 'nothing')[:12]}")
        if now != good:
            failed.append(f"the sandbox runs {(now or 'nothing')[:12]}, not the last good revision {good[:12]}")
        else:
            try:
                base._shell(config.smoke.command, ITEM, smoke)
            except StageError as exc:
                failed.append(f"smoke fails on the good revision after the rollback: {exc}")
    finally:
        drop(repo, work)
        if deployed(repo, args.project) != good:
            print("release_drill: redeploying the good revision from a clean checkout, without the guard")
            work = scratch(repo, good)
            try:
                print(f"release_drill: {runner(work, config)._shell(config.deploy.command, ITEM, deploy)}")
                if good_command:  # a planted release that passed smoke was marked good: mark the good one again
                    print(f"release_drill: marked good again: {base._shell(good_command, ITEM, deploy)}")
            finally:
                drop(repo, work)
    print("release_drill: PASS" if not failed else f"release_drill: FAIL {'; '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
