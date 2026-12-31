"""The guards for the local Gitea server. tools/gitea_setup.py keeps one token for each role account on the host, and
beside the token files the sha256 of each token (config.gitea_digests). The runner reads those digests and no token.

An agent call whose raw events hold a role token stops the run, as a credential shape does. With [crew] repository set,
a run, an incident and a lane assignment start only while the digest file gives a digest, and a call at whose end the
file gives none stops the run too. The runner keeps each digest that it read and scans with all of them, so a call
that changes the file hides no token of an earlier read. No agent may change a file under .gitea/. The cell drill
probes the server's port from the agent cell, and its control must reach some other target.
"""

import json
import subprocess
import sys
import time

import pytest
from test_drill_schedule import load
from test_lifecycle_runner import (  # noqa: F401  (fixtures)
    APPROVER, JWT, KEY_ID, STREAM, agent_calls, committed, f, factory_checkout, git, sandbox, sha, statuses, streamed,
    tool_result,
)
from test_lifecycle_runner import TOKEN as GITHUB

from ontofactory import cli, config
from ontofactory.engine import claude, gitea
from ontofactory.lifecycle import bend_agents
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.model import Item, Stage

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


def longest_start():
    """The longest start of the evidence of a call that stops a run: a line number of four digits and the longest
    role name of the runner's prompt table and of the Bend roles."""
    role = max([*runner_mod.PROMPT_TOOLS, *bend_agents.ROLES], key=len)
    return f"systemic: line 9999 ({role}): "


def printed(capsys, evidence):
    """The line that the command line prints for a failed plan stage with this evidence (cli._print_item)."""
    capsys.readouterr()
    cli._print_item(Item("LFS-1", stages=[Stage("plan", "failed", evidence=evidence)]))
    return capsys.readouterr().out.splitlines()[1]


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


def test_a_digest_file_that_goes_away_during_a_call_stops_the_run(f, digests, capsys):
    """The run started with a digest on file, and the file is gone when the plan call ends. The runner then has no
    digest of that moment, so the run stops as systemic and names the file, and no other call starts."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.actions["plan"] = lambda root, spec: digests.unlink()
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: line ")
    assert "token-digests" in evidence and "gives no digest at the end of this call" in evidence
    assert [c.name for c in f.engine.calls] == ["plan"] and len(agent_calls(f)) == 1
    # the command line cuts a stage's evidence that has more than EVIDENCE_CLIP characters: it prints this reason
    # whole when it is the one reason, behind the start that longest_start() gives, with a line number of four digits
    reason = evidence.split("): ", 1)[1]
    assert reason.endswith("run tools/gitea_setup.py before anything else runs")
    assert printed(capsys, longest_start() + reason).endswith(reason)


# the raw events of a call whose reply holds TOKEN, and a digest file with one line: the digest of no role token
HOLDS_TOKEN = STREAM.replace(b'"result":"OK"', b'"result":"OK ' + TOKEN.encode() + b'"')
OTHER = lines(sha("no role token"))


@pytest.mark.parametrize("crew, left", [("", OTHER), ("", None), ("store", None)],
                         ids=["crew off, another digest in the file", "crew off, no file", "crew on, no file"])
def test_a_token_in_the_call_that_replaces_or_deletes_the_digest_file_stops_the_run(f, digests, capsys, crew, left):
    """A call that can change a file outside the checkout can replace the digest file, or delete it, and then print a
    role token. The runner read the file before the call and scans with those digests too, so the plan stage fails as
    systemic and its evidence says that the events hold a role token. The evidence holds no token. With [crew]
    repository set and no file at the end of the call, the evidence has the stop for that too. The token comes first
    there: the command line cuts a long evidence, and what it prints must say to delete the role token files."""
    f.config.crew.repository = crew
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.stream = HOLDS_TOKEN
    f.engine.actions["plan"] = lambda root, spec: digests.unlink() if left is None else digests.write_bytes(left)
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: line ")
    assert "hold a Gitea role token" in evidence and TOKEN not in evidence
    assert ("gives no digest at the end of this call" in evidence) == bool(crew)
    assert "delete the role token files and run tools/gitea_setup.py" in printed(capsys, evidence)
    assert [c.name for c in f.engine.calls] == ["plan"]


SAYS = "hold a Gitea role token: delete the role token files and run tools/gitea_setup.py before anything else runs"
ROTATE = "credential shape: rotate the secret before anything else runs"
ANTHROPIC = "sk-" + "ant-" + "api03-" + "Z7Q2" * 6  # the shape of a key, assembled so that this file holds none


def holds(*texts):
    """The raw events of a call whose reply holds these texts."""
    return STREAM.replace(b'"result":"OK"', b'"result":"OK ' + " ".join(texts).encode() + b'"')


def uncounted(data):
    """An engine run made for these tests: what the engine gives for these raw events, with an empty reply, and with
    its cost taken away so that the call is not counted."""
    def run(prompt, cwd, allowed_tools, max_turns, timeout, model=None):
        result = streamed(data, "")
        result.cost_usd = None
        return result
    return run


def git_config(root, spec):
    """A plan action that adds a section to .git/config, a file that the git guard watches."""
    with open(root / ".git" / "config", "a", encoding="utf-8") as out:
        out.write("[planted]\n\tkey = 1\n")


# a second reason that a call with a role token can have, and words that only that reason has
OTHERS = {"a bearer credential shape": "hold a bearer credential shape",
          "a call that is not counted": "the call was not counted (",
          "a git file that changed during the call": ".git/config changed during the call",
          "a ref that moved in the agent cell": ".git changed during the call ("}


@pytest.mark.parametrize("other", OTHERS)
def test_the_role_token_reason_is_the_first_reason_of_a_call(f, digests, capsys, other):
    """A call can have more than one reason that stops the run. A role token behind the word Bearer has a credential
    shape too. A call that holds a role token can also be one that is not counted, one that changes .git/config or,
    with [engine] cell on, one that moves a ref. The reason of the role token comes first, and the other reason
    after it. So the command line, which cuts a stage's evidence that has more than EVIDENCE_CLIP characters, prints
    what to delete and what to run, also behind the start that longest_start() gives."""
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.stream = HOLDS_TOKEN
    if other == "a bearer credential shape":
        f.engine.stream = STREAM.replace(b'"result":"OK"', b'"result":"OK Bearer ' + TOKEN.encode() + b'"')
    elif other == "a call that is not counted":
        f.engine.run = uncounted(HOLDS_TOKEN)
    elif other == "a git file that changed during the call":
        f.engine.actions["plan"] = git_config
    else:
        f.config.engine.cell = True
        f.engine.actions["plan"] = lambda root, spec: git(root, "update-ref", "refs/heads/planted", "HEAD")
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: line ")
    reason = evidence.split("): ", 1)[1]
    assert reason.startswith(f"its raw events {SAYS}; ")
    assert OTHERS[other] in reason and TOKEN not in evidence
    assert SAYS in printed(capsys, evidence) and SAYS in printed(capsys, longest_start() + reason)


@pytest.mark.parametrize("texts, kinds, digits", [
    ((GITHUB, TOKEN), "github", 4),
    ((ANTHROPIC, GITHUB, KEY_ID, JWT, "Bearer " + TOKEN), "anthropic, github, aws_key_id, jwt, bearer", 9),
], ids=["a GitHub token shape", "each of the five shapes, behind a line number of nine digits"])
def test_the_command_line_prints_what_to_do_with_a_role_token_and_with_a_credential_shape(f, digests, capsys, texts,
                                                                                         kinds, digits):
    """A call's events can hold a role token and the credential shape of another service. Each of the two reasons
    says what to do with its secret, so the two come first and are short. The call here is also not counted, so its
    evidence has three reasons and more than EVIDENCE_CLIP characters. The command line prints both pieces of advice
    and cuts the third reason, also behind the start that longest_start() gives with a line number of that many
    digits. With each of the five shapes and nine digits, the second piece of advice ends at the cut."""
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.run = uncounted(holds(*texts))
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: line ")
    reason = evidence.split("): ", 1)[1]
    assert reason.startswith(f"its raw events {SAYS}; its raw events hold a {kinds} {ROTATE}; "
                             "the call was not counted (")
    assert not any(text in evidence for text in (*texts, TOKEN))
    for line in (printed(capsys, evidence), printed(capsys, longest_start().replace("9999", "9" * digits) + reason)):
        assert SAYS in line and ROTATE in line and line.endswith("...")


def test_a_credential_shape_comes_before_a_call_that_is_not_counted(f, digests, capsys):
    """A call whose events hold a credential shape can also be one that is not counted. The reason of the shape comes
    first, so the command line prints its advice behind the start that longest_start() gives, and it cuts the end of
    the other reason."""
    f.engine.run = uncounted(holds(GITHUB))
    item = f.runner().run("LFS-1", issue=1)
    reason = item.stage("plan").evidence.split("): ", 1)[1]
    assert reason.startswith(f"its raw events hold a github {ROTATE}; the call was not counted (")
    line = printed(capsys, longest_start() + reason)
    assert ROTATE in line and line.endswith("...") and GITHUB not in line


def test_one_runner_keeps_its_digests_over_two_runs(f, digests):
    """One Runner object serves one command or one shift pass, which can run more than one item. The first run of the
    object stops after route, and it read the digest file at its start. The file is then replaced. The second run of
    the same object makes a call whose events hold a token of the first file, and that call stops the run."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    runner = f.runner()
    assert statuses(runner.run("LFS-1", issue=1, stop_after="route"))[-1] == ("route", "passed")
    digests.write_bytes(OTHER)
    f.engine.stream = HOLDS_TOKEN
    item = runner.run("LFS-1")
    assert statuses(item)[-1] == ("plan", "failed") and "hold a Gitea role token" in item.stage("plan").evidence


def test_a_later_runner_has_only_the_digests_that_the_file_gives_then(f, digests):
    """A later command is a new Runner object, which starts with no kept digest. The first object read the first
    file. The file is then replaced, and a call of the second object returns a token of the first file. The second
    object never read the digest of that token, so the run goes on."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    assert statuses(f.runner().run("LFS-1", issue=1, stop_after="route"))[-1] == ("route", "passed")
    digests.write_bytes(OTHER)
    f.engine.stream = HOLDS_TOKEN
    assert statuses(f.runner().run("LFS-1")) == PLANNED


def test_a_token_in_a_later_call_than_the_one_that_changed_the_digest_file_stops_the_run_there(f, digests):
    """The runner keeps each digest that it read, for each later call of the run. The plan call replaces the digest
    file and its events hold no token, so the run goes on. The events of the next call hold a role token whose digest
    only the first file gave. The run stops at that call: the evidence names its line, and no third call starts."""
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.actions["plan"] = lambda root, spec: digests.write_bytes(OTHER)
    f.engine.actions["review_intent"] = lambda root, spec: setattr(f.engine, "stream", HOLDS_TOKEN)  # from this call on
    item = f.runner().run("LFS-1", issue=1)
    assert [c.name for c in f.engine.calls] == ["plan", "review_intent"]
    plan, review = agent_calls(f)
    assert [(f.repo / call["events"]).read_bytes() for call in (plan, review)] == [STREAM, HOLDS_TOKEN]
    evidence = item.stage("plan").evidence
    assert evidence.startswith(f"systemic: line {review['seq']} (review_intent): ")
    assert "hold a Gitea role token" in evidence and TOKEN not in evidence


@pytest.mark.parametrize("crew", ["", "store"], ids=["crew off", "crew on"])
def test_a_token_whose_digest_the_file_gets_during_the_call_stops_the_run(f, digests, crew):
    """A setup run writes the digest of each new token into the digest file, and it can do that while an agent call
    runs. The runner reads the file again when the call ends and scans with those digests too, also with [crew]
    repository empty. So a call whose events hold the new token stops the run, and no later call starts."""
    f.config.crew.repository = crew
    digests.write_bytes(lines(*map(sha, TOKENS[:2])))
    f.engine.stream = HOLDS_TOKEN
    f.engine.actions["plan"] = lambda root, spec: digests.write_bytes(lines(*map(sha, TOKENS)))
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: line ")
    assert "hold a Gitea role token" in evidence and [c.name for c in f.engine.calls] == ["plan"]


def test_a_token_whose_digest_only_the_start_check_of_the_run_read_stops_the_run(f, digests):
    """With [crew] repository set, a run reads the digest file before its first stage, and the runner keeps those
    digests. The route stage calls no agent. During it the file is replaced, and the first agent call then returns a
    role token of the first file. Each read at that call gives the new file only, and the run still stops."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.stream = HOLDS_TOKEN
    route = f.router

    def replacing(work_item, ontology):
        digests.write_bytes(OTHER)
        return route(work_item, ontology)

    f.router = replacing
    item = f.runner().run("LFS-1", issue=1)
    evidence = item.stage("plan").evidence
    assert statuses(item)[-1] == ("plan", "failed") and evidence.startswith("systemic: line ")
    assert "hold a Gitea role token" in evidence and "gives no digest" not in evidence
    assert [c.name for c in f.engine.calls] == ["plan"]


def test_a_digest_file_that_changes_during_a_call_with_no_token_does_not_stop_the_run(f, digests):
    """A change of the digest file is no stop by itself. With [crew] repository set, the plan call replaces the file
    by one that still gives a digest. No call's events hold a role token, so the run goes on to the decision cards."""
    f.config.crew.repository = "store"
    digests.write_bytes(lines(*map(sha, TOKENS)))
    f.engine.actions["plan"] = lambda root, spec: digests.write_bytes(OTHER)
    item = f.runner().run("LFS-1", issue=1)
    assert statuses(item) == PLANNED and len(agent_calls(f)) == 3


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
