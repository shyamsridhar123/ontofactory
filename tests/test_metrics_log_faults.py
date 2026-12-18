"""ontofactory metrics keeps its figures when it cannot use the factory log, or a line in it (review of pull request
#78).

attempts.read refuses a log whose hash chain is broken. Only attempts.append checks the fields of a line, so a line
that a person or another tool wrote, with its chain made by hand, reaches metrics as it is. A log that another process
holds open reaches metrics as an OSError.
"""

import json
from pathlib import Path

from test_metrics_approver import APPROVER, approval, merged, target

from ontofactory.cli import main
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle.runner import LOG_FILE, RECORD_FILE


def metrics(capsys, repo):
    """The JSON that ontofactory metrics prints, after a check that it exits 0."""
    code = main(["metrics", "--repo", str(repo)])
    out, err = capsys.readouterr()
    assert code == 0, err
    return json.loads(out)


def chain(path, lines):
    """Writes lines as a factory log with an unbroken hash chain, so attempts.read takes each line as it is."""
    prev, out = attempts.GENESIS, b""
    for n, line in enumerate(lines, 1):
        data = json.dumps({"seq": n, "prev": prev, **line}, separators=(",", ":")).encode()
        out, prev = out + data + b"\n", attempts.sha256(data)
    path.write_bytes(out)


def test_metrics_keeps_its_figures_when_the_factory_log_cannot_be_opened(tmp_path, capsys, monkeypatch):
    """On Windows, a scanner or backup tool that holds the log open without read sharing makes the read raise
    PermissionError. metrics still prints every figure. Merged items count as unknown, and factory_log_error and
    fingerprints give the error."""
    repo = target(tmp_path / "repo", [merged("LFS-1", 3)], [approval("LFS-1", "simulated", by=APPROVER)])
    read_bytes = Path.read_bytes

    def held(self):
        if self.name == Path(LOG_FILE).name:
            raise PermissionError(13, "Permission denied", str(self))
        return read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", held)
    out = metrics(capsys, repo)
    assert out["summary"]["merged_by_approver"] == {"person": 0, "simulated": 0, "agent": 0, "unknown": 1}
    assert "Permission denied" in out["summary"]["factory_log_error"]
    assert out["fingerprints"] == {"error": out["summary"]["factory_log_error"]}


def test_metrics_counts_an_approval_line_it_cannot_use_as_unknown(tmp_path, capsys):
    """A line that misses a field, or holds a value of the wrong kind, stops nothing. The item of an approval line that
    metrics cannot use counts as unknown, so the split still sums to merged. A fix line that metrics cannot use counts
    under no fingerprint."""
    repo = target(tmp_path / "repo", [merged(f"LFS-{n}", n) for n in range(1, 6)])
    fingerprint = "a" * 64
    chain((repo / RECORD_FILE).parent / LOG_FILE, [
        {"item": "LFS-1", "kind": "human", "approver_kind": "person"},  # no action
        {"item": "LFS-2", "kind": "human", "action": "approval"},  # no approver_kind
        {"item": "LFS-3", "kind": "human", "action": "approval", "approver_kind": "operator"},  # no kind metrics knows
        {"item": "LFS-4", "stage": "plan", "status": "passed"},  # no kind
        {"kind": "human", "action": "approval", "approver_kind": "person"},  # no item
        {"item": ["LFS-5"], "kind": "human", "action": "approval", "approver_kind": "person"},  # an item that is no id
        approval("LFS-5", "simulated"),
        {"kind": "agent", "role": "fix", "fingerprint": fingerprint},  # no item
        {"item": "LFS-5", "kind": "agent", "role": "fix", "fingerprint": ["planted"]},  # a fingerprint that is no text
        {"item": "LFS-5", "kind": "agent", "role": "fix", "fingerprint": fingerprint},
    ])
    out = metrics(capsys, repo)
    assert out["summary"]["merged_by_approver"] == {"person": 0, "simulated": 1, "agent": 0, "unknown": 4}
    assert out["summary"]["factory_log_error"] is None
    assert out["fingerprints"] == {fingerprint: {"attempts": 1, "items": 1}}
