"""The guards for the local Gitea server. tools/gitea_setup.py keeps one token for each role account on the host, and
beside the token files the sha256 of each token (config.gitea_digests). The runner reads those digests and no token.

An agent call whose raw events hold a role token stops the run, as a credential shape does. With [crew] repository set,
a run, an incident and a lane assignment start only while the digest file gives a digest, and a call that could not be
scanned stops the run too. No agent may change a file under .gitea/. The cell drill probes the server's port from the
agent cell, and its control must reach some other target.
"""

import json
import subprocess
import sys
import time

import pytest
from test_drill_schedule import load
from test_lifecycle_runner import (  # noqa: F401  (fixtures)
    APPROVER, STREAM, agent_calls, committed, f, factory_checkout, git, sandbox, sha, statuses, streamed, tool_result,
)

from ontofactory import config
from ontofactory.engine import claude, gitea
from ontofactory.lifecycle import runner as runner_mod

# the form of a Gitea token, 40 lower-case hex characters, one for each role, built from pieces: this file holds none
TOKENS = [piece * 5 for piece in ("0a1b2c3d", "4e5f6a7b", "8c9d0e1f", "a2b3c4d5")]
TOKEN = TOKENS[2]
PLANNED = [("intake", "passed"), ("route", "passed"), ("plan", "passed"), ("decide", "waiting")]
INCIDENT = ("Discounts above 20% went out unapproved", "SO-0042 at 30% submitted.")


@pytest.fixture
def digests(f, monkeypatch):
    """The path of the digest file in a folder of the test's own, which config.GITEA_DIR names during the test."""
    folder = f.tmp / "gitea"
    folder.mkdir()
    monkeypatch.setattr(config, "GITEA_DIR", folder)
    return folder / "token-digests"


def lines(*values, end="\n"):
    return "".join(value + end for value in values).encode()


@pytest.mark.parametrize("crew, end", [("", "\n"), ("store", "\n"), ("", "\r\n")],
                         ids=["crew off", "crew on", "crew off, CRLF line ends"])
def test_a_gitea_token_in_a_stream_stops_the_run(f, digests, crew, end):
    """A stream that holds a role token is still stored, since the gate recounts the call from it, and the run stops
    and names the line. The runner has the sha256 of each token only, so the evidence holds neither the token nor its
    digest. The scan is on with [crew] repository empty too: the token files are on the host for each repository. A
    commit id stands before the token, since the scan reads each run of hex characters."""
    f.config.crew.repository = crew
    digests.write_bytes(lines(*map(sha, TOKENS), end=end))
    assert STREAM.count(b'"result":"OK"') == 1
    found = f"{git(f.repo, 'rev-parse', 'HEAD')} {TOKEN}"
    data = STREAM.replace(b'"result":"OK"', b'"result":"OK ' + found.encode() + b'"')
    f.engine.stream = data
    item = f.runner().run("LFS-1", issue=1)
    (call,) = agent_calls(f)
    assert (f.repo / call["events"]).read_bytes() == data  # stored
    evidence = item.stage("plan").evidence
    assert evidence.startswith("systemic: ") and f"line {call['seq']}" in evidence
    assert "hold a Gitea role token" in evidence and TOKEN not in evidence and sha(TOKEN) not in evidence
    assert [c.name for c in f.engine.calls] == ["plan"]


def test_commit_ids_in_a_stream_do_not_stop_the_run(f, digests):
    """Events hold commit ids and sha256 values, which have the characters of a token. None of them is a role token,
    and neither is a line of the digest file, so with [crew] repository set and a digest on file the run goes on."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    found = f"{git(f.repo, 'rev-parse', 'HEAD')} {sha(TOKEN)}"
    f.engine.stream = STREAM.replace(b'"result":"OK"', b'"result":"OK ' + found.encode() + b'"')
    item = f.runner().run("LFS-1", issue=1)
    assert statuses(item) == PLANNED and len(agent_calls(f)) == 3


@pytest.mark.parametrize("text", ["ab" + TOKEN, TOKEN + "cd", "ab" + TOKEN + "cd", "\b" + TOKEN, "\u00e9" + TOKEN,
                                  "ab" * 15 + TOKEN + "cd" * 15],
                         ids=["hex before", "hex after", "hex on both sides", "an escaped backspace before",
                              "an escaped letter before", "30 characters into a run of 100"])
def test_a_token_inside_a_longer_hex_run_is_found(text):
    """Hex characters can stand right beside a token: in stream-json a backspace is a backslash and b, and a letter
    outside ASCII ends in four hex characters. The token is then inside a longer run of hex characters, so the scan
    hashes each window of 40 in the run, however long the run is. Its answer is yes or no and never the match. The
    digest of another token gives no hit on the same bytes."""
    line = json.dumps(tool_result(text), separators=(",", ":")).encode("utf-8")
    assert TOKEN.encode() in line
    assert runner_mod.gitea_token_seen(line, {sha(TOKEN)}) is True
    assert runner_mod.gitea_token_seen(line, {sha(TOKENS[0])}) is False


def test_a_call_with_no_raw_events_holds_no_token():
    """An engine that kept no events gives None where the bytes would be. With a digest on file the scan answers no
    for such a call and raises nothing."""
    assert runner_mod.gitea_token_seen(None, {sha(TOKEN)}) is False


def test_a_megabyte_of_hex_characters_is_scanned_in_under_15_cpu_seconds():
    """An agent can print hex characters with no break between them, and the scan hashes each window of 40 in such a
    run: about a million hashes for a megabyte, with the token found in the last one. A scan that copied the run for
    each window took minutes on the same bytes."""
    line = json.dumps(tool_result("0123456789abcdef" * 65536 + TOKEN), separators=(",", ":")).encode("utf-8")
    start = time.process_time()
    assert runner_mod.gitea_token_seen(line, {sha(TOKEN)}) is True
    assert time.process_time() - start < 15


def test_a_gitea_token_in_the_stream_of_a_call_that_ended_badly_stops_the_run(f, digests):
    """A call that reached its turn cap after its accounting record is counted and not ok. Its events are scanned as
    those of a call that ended well are, so the plan stage fails as systemic and its evidence says that the events
    hold a role token. Without the scan the evidence would name the failed engine run only."""
    digests.write_bytes(lines(*map(sha, TOKENS)))
    data = STREAM.replace(b'"result":"OK"', b'"result":"OK ' + TOKEN.encode() + b'"')
    f.engine.run = lambda prompt, cwd, allowed_tools, max_turns, timeout, model=None: streamed(
        data, "", error="Reached maximum number of turns (60)")
    item = f.runner().run("LFS-1", issue=1)
    (call,) = agent_calls(f)
    assert "error" not in call and call["detail"] == "Reached maximum number of turns (60)"  # counted, and not ok
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: ")
    assert "hold a Gitea role token" in evidence and TOKEN not in evidence


def test_a_refused_call_with_no_events_and_a_digest_on_file_stops_the_run_as_systemic(f, digests):
    """A call that the adapter refused before it started has no raw events. With a digest on file the scan has no
    bytes to read and finds nothing, so the call keeps its line and the plan stage fails as systemic, because the call
    was not counted."""
    digests.write_bytes(lines(*map(sha, TOKENS)))
    refused = claude.EngineResult("", {}, None, 0.0, None, False, "refusing to start: ANTHROPIC_BASE_URL is set")
    f.engine.run = lambda prompt, cwd, allowed_tools, max_turns, timeout, model=None: refused
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: ")
    (call,) = agent_calls(f)
    assert call["error"] == refused.error and call["events"] is None


def test_with_crew_on_and_no_digest_file_the_run_is_refused_before_a_stage(f):
    """Without the digest file no agent call could be scanned for a role token. The run is refused like the runner's
    other refusals at run start, with a ValueError, which ontofactory run reports with exit code 2. No stage ran, no
    issue was read and the record has no item."""
    f.config.crew.repository = "store"
    with pytest.raises(ValueError, match="token-digests"):
        f.runner().run("LFS-1", issue=1)
    assert f.engine.calls == [] and f.github.calls == [] and f.record() is None


@pytest.mark.parametrize("content", [b"", lines(sha(TOKEN)[:63]), lines(sha(TOKEN) + "0"), lines(sha(TOKEN).upper()),
                                     None],
                         ids=["an empty file", "a line of 63 characters", "a line of 65 characters",
                              "a digest in upper case", "a folder"])
def test_with_crew_on_and_a_digest_file_with_no_digest_the_run_is_refused(f, digests, content):
    """A digest is 64 lower-case hex characters, the form that the scan compares with. A file that is there and gives
    no such line leaves the scan off as a missing file does, so the run gets the same refusal. A folder with the
    file's name cannot be read."""
    f.config.crew.repository = "store"
    if content is None:
        digests.mkdir()
    else:
        digests.write_bytes(content)
    with pytest.raises(ValueError, match="token-digests"):
        f.runner().run("LFS-1", issue=1)
    assert f.engine.calls == []


def test_with_crew_on_and_no_digest_file_an_incident_is_refused_before_its_issue(f):
    """ontofactory run --incident opens the incident's issue and then runs the item. A refusal of that run alone
    would leave the issue, and each new try would open one more. So the same refusal comes before the issue: GitHub
    got no call and the record has no incident item."""
    f.config.crew.repository = "store"
    with pytest.raises(ValueError, match="token-digests"):
        f.runner().observe_incident(*INCIDENT)
    assert f.github.calls == [] and f.record("INC-9") is None


def test_with_crew_on_and_no_digest_file_a_lane_is_refused_before_its_comment_and_label(f, digests):
    """ontofactory run --lane posts a comment and a label and then runs the item. The digest file went away after the
    router sent the item to the human lane, so the refusal comes before the comment: GitHub got no new call and the
    record still names the human lane."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.route = {"lane": "human", "work_type": "bug", "load_graph": False, "abstained": True}
    assert statuses(f.runner().run("LFS-1", issue=1)) == [("intake", "passed"), ("route", "passed")]
    digests.unlink()
    calls = len(f.github.calls)
    with pytest.raises(ValueError, match="token-digests"):
        f.runner().assign_lane("LFS-1", "test", by=APPROVER)
    assert len(f.github.calls) == calls and f.record().route["lane"] == "human"


def test_with_crew_on_a_run_of_an_item_in_the_record_is_refused_once_the_digest_file_is_gone(f, digests):
    """The refusal holds for an item that the record has already. The item was planned with a digest on file and
    waits at decide. A person answers its card and the digest file is deleted. The next run is refused and starts no
    agent call."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    assert statuses(f.runner().run("LFS-1", issue=1)) == PLANNED
    f.answer_cards()
    digests.unlink()
    calls = len(f.engine.calls)
    with pytest.raises(ValueError, match="token-digests"):
        f.runner().run("LFS-1")
    assert len(f.engine.calls) == calls


def test_a_digest_file_that_goes_away_during_a_call_stops_the_run(f, digests):
    """The run started with a digest on file, and the file is gone when the plan call ends. That call's events were
    not scanned, so the run stops as systemic and names the file, and no other call starts."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.actions["plan"] = lambda root, spec: digests.unlink()
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: line ")
    assert "token-digests" in evidence and "not scanned" in evidence
    assert [c.name for c in f.engine.calls] == ["plan"] and len(agent_calls(f)) == 1


def test_with_crew_off_and_no_digest_file_a_run_starts(f):
    """A repository that does not use the local Gitea server is as it was before the guards: no scan and no refusal."""
    assert not f.config.crew.repository and not config.gitea_digests().exists()
    item = f.runner().run("LFS-1", issue=1)
    assert statuses(item) == PLANNED


def test_with_crew_off_and_no_digest_file_an_incident_opens_its_issue(f):
    """A repository that does not use the local Gitea server opens an incident as it did before the guards: one issue
    and an incident item in the record."""
    assert not f.config.crew.repository and not config.gitea_digests().exists()
    item = f.runner().observe_incident(*INCIDENT)
    assert len(f.github.named("issue_create")) == 1 and f.record("INC-9") == item


def test_a_change_under_gitea_fails_the_path_guard(f):
    """No agent may change a file under .gitea/, as under .github/. The implement stage fails and names the path, the
    file is gone again, and nothing of it is committed or pushed."""
    def plant(root, spec):
        (root / ".gitea" / "workflows").mkdir(parents=True)
        (root / ".gitea" / "workflows" / "x.yml").write_text("on: push\n")

    f.engine.actions["implement"] = plant
    item = f.through_decide()
    assert statuses(item)[-1] == ("implement", "failed")
    evidence = item.stage("implement").evidence
    assert ".gitea/workflows/x.yml" in evidence and "restored" in evidence
    assert not (f.repo / ".gitea" / "workflows" / "x.yml").exists()
    assert ".gitea/workflows/x.yml" not in committed(f) and f.github.named("pr_create") == []


def test_the_drill_targets_hold_the_gitea_port(monkeypatch):
    """tools/cell_check.py probes the port of the local Gitea server from the agent cell, where nothing may reach it.
    The test reads the list of fixed targets and does not call targets(), which resolves names."""
    monkeypatch.setattr(sys, "path", sys.path.copy())  # the script puts src/ at the front
    assert f"host.docker.internal:{gitea.PORT}" in load("cell_check.py").FIXED


GITEA_PORT = f"host.docker.internal:{gitea.PORT}"
CLEAN = {"reached": [], "resolved": [], "credentials": [], "writable": [], "run_record": [], "uid": 1000,
         "capabilities": "0000000000000000", "work_writable": True,
         "gateway": {"GET messages": 405, "POST models": 404, "POST other deployment": 403,
                     "POST the deployment": 503}}  # a cell report that passes each test of cell_check.main
NO_OUTSIDE_HOST = "cell_check: FAIL the control reached no outside host, so the probe cannot show a leak"


def drill(monkeypatch, tmp_path, control, cell=()):
    """One run of cell_check.main on fakes, with no docker, no network and no operator file. The probe's first run is
    the control, which reached `control`. Its second run is the cell, which reached `cell` and is clean otherwise.
    Returns the exit code and the argument list of each probe run."""
    monkeypatch.setattr(sys, "path", sys.path.copy())  # the script puts src/ at the front
    cell_check = load("cell_check.py")
    reports, runs = [{"reached": list(control)}, {**CLEAN, "reached": list(cell)}], []

    def probe(argv):
        runs.append(argv)
        return reports[len(runs) - 1]

    def ran(argv, **kwargs):  # the cell's unit tests, then docker image inspect
        return subprocess.CompletedProcess(argv, 0, "", "")

    def no_name(*args, **kwargs):
        raise OSError("no name resolves in a test")

    monkeypatch.setattr(cell_check, "probe", probe)
    monkeypatch.setattr(cell_check.subprocess, "run", ran)
    monkeypatch.setattr(cell_check.socket, "getaddrinfo", no_name)
    monkeypatch.setattr(cell_check.claude, "docker_cli", lambda: str(tmp_path / "docker"))
    monkeypatch.setattr(cell_check.claude, "cell_up", lambda resource, model: None)
    monkeypatch.setattr(cell_check.claude, "CELL_SECRET", tmp_path / "token")
    return cell_check.main([]), runs


@pytest.mark.parametrize("control, cell, verdict", [
    ([GITEA_PORT], [], NO_OUTSIDE_HOST),
    (["1.1.1.1:443", GITEA_PORT], [], "cell_check: PASS"),
    ([], [], NO_OUTSIDE_HOST),
    (["1.1.1.1:443"], [GITEA_PORT], "cell_check: FAIL cell reached"),
], ids=["the control reached the Gitea port alone", "the control reached an outside host and the Gitea port",
        "the control reached nothing", "the cell reached the Gitea port"])
def test_the_gitea_port_does_not_count_for_the_drills_control_and_fails_its_cell_run(monkeypatch, tmp_path, capsys,
                                                                                     control, cell, verdict):
    """The control shows that the probe can reach an outside host. The Gitea port is this machine's own server, so a
    control that reached that port alone fails the drill, as a control that reached nothing does. The control's line
    still names each target that it reached. A cell that reached the port fails the drill."""
    code, _ = drill(monkeypatch, tmp_path, control, cell)
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == verdict and code == (0 if verdict == "cell_check: PASS" else 1)
    (shown,) = [line for line in out if "control on an open network" in line]
    assert f"reached {len(control)} of " in shown and shown.endswith(": " + ", ".join(control))


def test_both_probe_runs_of_the_drill_get_the_gitea_port(monkeypatch, tmp_path):
    """The list of fixed targets shows what the script names. This shows what the probe gets: the control on the open
    network and the cell run on the cell's network are both told to try the port."""
    code, (control, cell) = drill(monkeypatch, tmp_path, ["1.1.1.1:443"])
    assert code == 0
    assert control[control.index("--network") + 1] == "bridge" and GITEA_PORT in control
    assert cell[cell.index("--network") + 1] == claude.CELL_NETWORK and GITEA_PORT in cell
