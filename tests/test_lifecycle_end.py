"""Runner.end: an end line with outcome stopped or infra written outside run(), for a run a cap, a stop rule or an
infrastructure failure ended (gates/MISSION.md, "Factory log": every run ends with an end line, and the last one
counts). Standard library only: `python -m unittest tests/test_lifecycle_end.py` runs it, and pytest collects it."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from ontofactory.config import from_dict
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.model import Item, Stage, load
from ontofactory.lifecycle.runner import Runner

COMMIT = "0123456789abcdef0123456789abcdef01234567"  # the ontofactory commit the log lines name
ISSUE = "https://github.com/o/r/issues/1"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def remove(path):
    for p in Path(path).rglob("*"):  # git writes its objects read-only on Windows
        if p.is_file():
            os.chmod(p, stat.S_IWRITE)
    shutil.rmtree(path, ignore_errors=True)


class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc)

    def now(self):
        self.t += timedelta(seconds=5)
        return self.t


class GitHub:
    def __init__(self):
        self.calls = []

    def status(self, sha, context, description, state="success"):
        self.calls.append((sha, context, description))


class EndTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="ontofactory-end-"))
        self.addCleanup(remove, tmp)
        origin, self.repo = tmp / "origin.git", tmp / "work"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(origin))
        git(tmp, "init", "-q", "-b", "main", str(self.repo))
        for key, value in (("user.name", "Factory Test"), ("user.email", "factory@example.test"),
                           ("commit.gpgsign", "false"), ("core.hooksPath", "no-hooks")):
            git(self.repo, "config", key, value)
        (self.repo / "README.md").write_text("sandbox\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        git(self.repo, "remote", "add", "origin", str(origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        self.base = git(self.repo, "rev-parse", "HEAD")
        commit = mock.patch.object(runner_mod, "_default_commit", lambda: COMMIT)  # the checkout under test may be dirty
        commit.start()
        self.addCleanup(commit.stop)
        self.github = GitHub()
        self.runner = Runner(self.repo, from_dict({"project": {"github": "o/r"}}), engine=object(), github=self.github,
                             prover=object(), clock=Clock())
        item = Item(id="LFS-1", issue_url=ISSUE, stages=[Stage("intake", "passed", "2026-11-29T09:00:05+00:00")])
        self.runner._record(item, "intake", "stage", stage="intake", status="passed")  # as _run_stage records it

    def lines(self):
        return [rec for rec, _ in attempts.read(self.repo / "factory-runs" / "attempts.jsonl")]

    def test_a_capped_run_ends_stopped_and_its_status_is_posted(self):
        item = self.runner.end("LFS-1", "stopped")
        last = self.lines()[-1]
        self.assertEqual((item.id, last["kind"], last["outcome"], last["item"]), ("LFS-1", "end", "stopped", "LFS-1"))
        self.assertEqual((last["seq"], last["sha"], last["ontofactory_commit"]), (2, self.base, COMMIT))
        digest = attempts.read(self.repo / "factory-runs" / "attempts.jsonl")[-1][1]
        self.assertEqual(self.github.calls[-1], (self.base, "ontofactory/log/LFS-1", digest))

    def test_an_infrastructure_failure_ends_infra_and_the_last_end_line_counts(self):
        self.runner.end("LFS-1", "stopped")
        self.runner.end("LFS-1", "infra")
        self.assertEqual([r["outcome"] for r in self.lines() if r["kind"] == "end"], ["stopped", "infra"])

    def test_delivered_and_unknown_outcomes_are_refused_without_a_line(self):
        for outcome in ("delivered", "cancelled"):
            with self.assertRaisesRegex(ValueError, "stopped or infra"):
                self.runner.end("LFS-1", outcome)
        self.assertEqual(len(self.lines()), 1)

    def test_an_item_the_record_lacks_is_refused(self):
        with self.assertRaisesRegex(ValueError, "LFS-2 is not in"):
            self.runner.end("LFS-2", "stopped")
        self.assertEqual(len(self.lines()), 1)

    def test_a_merged_item_is_delivered_so_it_is_refused(self):
        item = load(self.repo / "factory-runs" / "lifecycle.json").item("LFS-1")
        item.stages.append(Stage("merge", "passed", "2026-11-29T09:01:00+00:00"))
        self.runner._save(item)
        with self.assertRaisesRegex(ValueError, "merged"):
            self.runner.end("LFS-1", "infra")
        self.assertEqual(len(self.lines()), 1)


if __name__ == "__main__":
    unittest.main()
