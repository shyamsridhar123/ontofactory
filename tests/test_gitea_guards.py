"""The guards for the local Gitea server. tools/gitea_setup.py keeps one token for each role account on the host, and
beside the token files the sha256 of each token (config.gitea_digests). The runner reads those digests and no token.

An agent call whose raw events hold a role token stops the run, as a credential shape does. With [crew] repository set,
a run starts only while the digest file gives a digest, and a call that could not be scanned stops the run too. No
agent may change a file under .gitea/. The cell drill probes the server's port from the agent cell.
"""

import json
import sys
import time

import pytest
from test_drill_schedule import load
from test_lifecycle_runner import (  # noqa: F401  (fixtures)
    STREAM, agent_calls, committed, f, factory_checkout, git, sandbox, sha, statuses, tool_result,
)

from ontofactory import config
from ontofactory.engine import gitea
from ontofactory.lifecycle import runner as runner_mod

# the form of a Gitea token, 40 lower-case hex characters, one for each role, built from pieces: this file holds none
TOKENS = [piece * 5 for piece in ("0a1b2c3d", "4e5f6a7b", "8c9d0e1f", "a2b3c4d5")]
TOKEN = TOKENS[2]
PLANNED = [("intake", "passed"), ("route", "passed"), ("plan", "passed"), ("decide", "waiting")]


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


@pytest.mark.parametrize("text", ["ab" + TOKEN, TOKEN + "cd", "ab" + TOKEN + "cd", "\b" + TOKEN, "\u00e9" + TOKEN],
                         ids=["hex before", "hex after", "hex on both sides", "an escaped backspace before",
                              "an escaped letter before"])
def test_a_token_inside_a_longer_hex_run_is_found(text):
    """Hex characters can stand right beside a token: in stream-json a backspace is a backslash and b, and a letter
    outside ASCII ends in four hex characters. The token is then inside a longer run of hex characters, so the scan
    hashes each window of 40 in the run. Its answer is yes or no and never the match. The digest of another token
    gives no hit on the same bytes."""
    line = json.dumps(tool_result(text), separators=(",", ":")).encode("utf-8")
    assert TOKEN.encode() in line
    assert runner_mod.gitea_token_seen(line, {sha(TOKEN)}) is True
    assert runner_mod.gitea_token_seen(line, {sha(TOKENS[0])}) is False


def test_a_megabyte_of_hex_characters_is_scanned_in_under_15_cpu_seconds():
    """An agent can print hex characters with no break between them, and the scan hashes each window of 40 in such a
    run: about a million hashes for a megabyte, with the token found in the last one. A scan that copied the run for
    each window took minutes on the same bytes."""
    line = json.dumps(tool_result("0123456789abcdef" * 65536 + TOKEN), separators=(",", ":")).encode("utf-8")
    start = time.process_time()
    assert runner_mod.gitea_token_seen(line, {sha(TOKEN)}) is True
    assert time.process_time() - start < 15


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
