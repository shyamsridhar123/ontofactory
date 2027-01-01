"""The card program (lifecycle/crew.py): one run reads the run record of a checkout and writes one card for each item
to the board of the local Gitea server, and it writes what differs and nothing else. The tests hold the rules of a
card (its title, its body, its labels and its state), the steps of a run with the run line, the exit code and the
log, and the calls of one card. They are written from the design text of change B, and a comment before each group
names the entry of that text. Some tests join the program with another part of the change: the command line
(cli.main), the token file and the label step of the setup tool (tools/gitea_setup.py), and the limit of the shift
for its child. No test opens a connection: FakeBoard stands in for the opener of the client and answers as the design
text says the server does, and a guard fails each test that reaches the opener with no fake in its place."""

import base64
import builtins
import inspect
import io
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from test_engine_gitea import FakeReply, refusal
from test_gitea_setup import load as load_tool

from ontofactory import config as config_mod
from ontofactory.cli import main
from ontofactory.config import from_dict
from ontofactory.engine import gitea
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle import shift as shift_mod
from ontofactory.lifecycle.checkout_lease import CheckoutBusy, checkout_lease
from ontofactory.lifecycle.model import STAGES, Item, Stage, load, save_items

TOKEN = "9f8e7d6c" * 5  # 40 hex characters, built from pieces so that this file holds no token
BASIC = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()  # the Basic pair of the token (engine/gitea.py)
# two more values of that form, built from pieces: the token of crew-board and the admin token of a second board
SECOND, ADMIN = "5a4b3c2d" * 5, "1e2f3a4b" * 5
BASE = "/repos/ontofactory/widgets"
LIST = BASE + "/issues?state=all&type=issues"  # the path that the run gives to pages() of the client
DOWN = "no answer from http://127.0.0.1:3900"
LAST = "ontofactory crew writes this text, and writes it again when it differs. Put a note in a comment."
FIELDS = ("number", "title", "body", "state", "content_version", "labels")  # of a row, in the order of the check
URL, PULL = "https://github.com/o/r/issues/7", "https://github.com/o/r/pull/9"
CONFIG = from_dict({"crew": {"repository": "widgets"}, "engine": {"cell": True}})
KEY = '[crew]\nrepository = "widgets"\n\n[engine]\ncell = true\n'  # the text of a config file with the same two keys


def reply(status, data=None):
    """One answer of the fake board in the form of the opener: a reply for a status from 200 to 299, and for each
    other status the error that urllib raises for it. None is an empty body."""
    text = b"" if data is None else json.dumps(data).encode("utf-8")
    if 200 <= status < 300:
        return FakeReply(status, text)
    raise refusal(status, text)


def cut(title):
    """A title as the design text says the server cuts it: one of more than 255 bytes of UTF-8 gets shorter, with
    U+2026 at its end. That is the server's rule for ASCII. For other text the server counts columns after it
    tested the bytes, and it keeps some titles of more than 255 bytes whole (modules/util/truncate.go), so the fake
    is the stricter side. The program sends no title of more than 255 bytes."""
    raw = title.encode("utf-8", "replace")
    return title if len(raw) <= 255 else raw[:252].decode("utf-8", "ignore") + "\u2026"


class FakeBoard:
    """Stands in for gitea._OPEN: the issues and the labels of one repository of the local Gitea server, in memory,
    with the rules that the design text lists for the server (section 13). It records each request. A test can do
    three things to it: give() a status to the requests of a pattern, change() an answer before it goes out, and
    run a hook() before an answer. A pattern is a regular expression for the whole of `METHOD path`, where the path
    is the one after /api/v1, with its query.

    The fake has those rules and no other. For a request that the design text does not list, its answer can differ
    from the server's, so no test may rest on such an answer. By the source of the server these differ. In an
    edit: a title or a state with a content_version that is not the stored one, which the server refuses, a body
    with no content_version, which the server takes, a state that is neither open nor closed, and an empty title.
    In a create: the fields `closed` and `labels`, which the server uses, and an empty title, which is a required
    field there. In a label POST: a number or an object in the list, and a name that the repository lacks and the
    organization has. A DELETE with the id of no label. In the making of a label: a name that ends with a slash,
    which has no scope on the server, a color in another form than six hex digits in lower case, with or without
    a # before them, and an empty name. In the list: a `state` word that the server does not know, `type=pulls`,
    a limit over 50 and page 0."""

    def __init__(self, name, *tokens):
        self.base = f"/repos/{gitea.ORG}/{name}"
        self.tokens = list(tokens)  # the tokens that the board knows: a request with another one gets 401
        self.labels, self.issues = [], []  # in the order of their making; an issue holds the rows of its labels
        self.requests, self.unknown = [], []  # each request, and `METHOD path` of each that met no route
        self.given, self.changes, self.hooks = [], [], []

    def label(self, name, exclusive=False, color="ededed"):
        """Makes one label of the repository and returns its row. A name that exists gets a second label, as on the
        server. A label POST with that name then adds the first of the two only, where the server goes through
        both, so a test makes such a second label after the label calls that name it."""
        row = {"id": max((label["id"] for label in self.labels), default=0) + 1, "name": name, "color": color,
               "exclusive": exclusive}
        self.labels.append(row)
        return row

    def named(self, name):
        """The first label of the repository with this name."""
        return next(label for label in self.labels if label["name"] == name)

    def issue(self, title, body="", state="open", labels=(), pull=False):
        """Puts one issue on the board, as a person or an earlier run made it, and returns it. A test changes the
        returned dict to make the edit of a person."""
        new = {"number": len(self.issues) + 1, "title": title, "body": body, "state": state,
               "labels": [self.named(name) for name in labels], "content_version": 0, "pull": pull}
        self.issues.append(new)
        return new

    def row(self, issue):
        """An issue as the server answers it: the fields that the program reads, with the labels in the order of
        their names, and three fields that the program does not read."""
        return {"id": 100 + issue["number"], "user": {"login": "crew-board"},
                **{key: issue[key] for key in ("number", "title", "body", "state", "content_version")},
                "labels": sorted(issue["labels"], key=lambda label: label["name"]),
                "pull_request": {"merged": False} if issue["pull"] else None}

    def give(self, pattern, status, body=None):
        """Each request of the pattern gets this status, and the board changes nothing for it. With a body, only a
        request with that parsed body gets it."""
        self.given.append((pattern, status, body))

    def change(self, pattern, function):
        """The data of each answer to a request of the pattern becomes function(data) before it goes out."""
        self.changes.append((pattern, function))

    def hook(self, pattern, function):
        """function(request) runs before the answer to each request of the pattern. It can raise, as the opener
        does for a call with no answer."""
        self.hooks.append((pattern, function))

    def __call__(self, req, timeout=None):
        path = req.full_url.removeprefix(gitea.URL + "/api/v1")
        request = {"method": req.get_method(), "path": path, "body": json.loads(req.data) if req.data else None,
                   "authorization": req.get_header("Authorization"), "timeout": timeout}
        self.requests.append(request)
        key = f"{request['method']} {path}"
        for pattern, function in list(self.hooks):
            if re.fullmatch(pattern, key):
                function(request)
        for pattern, status, body in self.given:
            if re.fullmatch(pattern, key) and body in (None, request["body"]):
                return reply(status, {"message": "a test gave this status"})
        if request["authorization"] not in [f"token {token}" for token in self.tokens]:
            return reply(401, {"message": "the server does not know this token"})
        answer = self.play(request["method"], path, request["body"])
        if answer is None:
            self.unknown.append(key)
            return reply(404, {"message": "the board has no such route"})
        status, data = answer
        for pattern, function in self.changes:
            if re.fullmatch(pattern, key):
                data = function(data)
        return reply(status, data)

    def play(self, method, path, body):
        """(status, data) of the answer to one request, or None for a method and a path that the board lacks."""
        path, _, query = path.partition("?")
        query = dict(urllib.parse.parse_qsl(query))
        parts = path.removeprefix(self.base + "/").split("/") if path.startswith(self.base + "/") else []
        issue = next((i for i in self.issues if parts[:2] == ["issues", str(i["number"])]), None)
        if (method, parts) == ("GET", ["issues"]):
            state = query.get("state", "open")
            return 200, self.page([self.row(i) for i in reversed(self.issues) if state in ("all", i["state"])
                                   and not (i["pull"] and query.get("type") == "issues")], query)
        if (method, parts) == ("POST", ["issues"]):  # the cut, then the white space at the ends, then each NUL
            return 201, self.row(self.issue(cut(body["title"]).strip().replace("\x00", " "),
                                            body["body"].replace("\x00", " ")))
        if method == "PATCH" and issue and len(parts) == 2:
            if "body" in body:
                if body.get("content_version") != issue["content_version"]:
                    return 409, {"message": "the issue changed since the read"}
                issue.update(body=body["body"].replace("\x00", " "), content_version=issue["content_version"] + 1)
            if "title" in body:
                issue["title"] = cut(body["title"]).replace("\x00", " ")
            if "state" in body:
                issue["state"] = body["state"]
            return 201, self.row(issue)
        if method == "POST" and issue and parts[2:] == ["labels"]:
            for name in body["labels"]:
                new = next((label for label in self.labels if label["name"] == name), None)
                if new and new not in issue["labels"]:
                    scope = name.rpartition("/")[0]
                    if new["exclusive"] and scope:
                        issue["labels"] = [label for label in issue["labels"] if not (
                            label["exclusive"] and label["name"].rpartition("/")[0] == scope)]
                    issue["labels"].append(new)
            return 200, self.row(issue)["labels"]
        if method == "DELETE" and issue and parts[2:3] == ["labels"] and len(parts) == 4:
            issue["labels"] = [label for label in issue["labels"] if str(label["id"]) != parts[3]]
            return 204, None
        if (method, parts) == ("GET", ["labels"]):
            return 200, self.page(sorted(self.labels, key=lambda label: label["name"]), query)
        if (method, parts) == ("POST", ["labels"]):
            return 201, self.label(body["name"], body["exclusive"], body["color"].removeprefix("#"))
        return None

    @staticmethod
    def page(rows, query):
        """One page of rows: `limit` rows, or 30 with no limit, from page 1 on."""
        limit, page = int(query.get("limit", 30)), int(query.get("page", 1))
        return rows[(page - 1) * limit:page * limit]


@pytest.fixture(autouse=True)
def no_connection(monkeypatch):
    """The guard of this file. The opener of the client is a stand-in that sends nothing, notes the URL and raises.
    So a test that reaches the opener with no fake board in its place fails: at the call when the error comes
    through, and else when the test ends, because a run turns an error into a run line."""
    reached = []

    def refuse(req, timeout=None):
        reached.append(req.full_url)
        raise AssertionError(f"a test reached the opener of the client with no fake in its place: {req.full_url}")

    monkeypatch.setattr(gitea, "_OPEN", refuse)
    yield reached
    assert reached == []


@pytest.fixture
def board(monkeypatch):
    """A fake board of the repository `widgets` in place of the opener, with the 13 labels of a board as the setup
    tool makes them: each stage label is exclusive and needs/person is not. A test that ends with a request that
    met no route of the board fails, so no test of this file sends a PUT."""
    fake = FakeBoard("widgets", TOKEN)
    for name in gitea.LABELS:
        fake.label(name, exclusive=name.startswith(gitea.STAGE_LABEL))
    monkeypatch.setattr(gitea, "_OPEN", fake)
    yield fake
    assert fake.unknown == []


@pytest.fixture
def crew():
    """The module under test. It is imported here and not at the top of the file, so that an error at its import
    fails the tests of the module and not the tests of the fake board."""
    from ontofactory.lifecycle import crew as module

    return module


@pytest.fixture
def w(crew, board, monkeypatch, tmp_path):
    """The world of one test of a run: the module, a checkout folder, the token folder with a token file in the
    form of the setup tool (the token and one line feed), the fake board, the config and the clock. The token
    folder, the STOP file and the shift lease are under the test's own folder. The clock of a run is the value
    `now`, which a test or a hook of the board moves."""
    folder, repo = tmp_path / "gitea", tmp_path / "checkout"
    folder.mkdir()
    (repo / ".git").mkdir(parents=True)  # the checkout lease is then the lease of this folder
    (folder / "crew-board.token").write_bytes(f"{TOKEN}\n".encode())
    monkeypatch.setattr(config_mod, "GITEA_DIR", folder)
    monkeypatch.setattr(runner_mod, "STOP_FILE", tmp_path / "STOP")
    monkeypatch.setattr(shift_mod, "LEASE", tmp_path / "shift.lease")
    return SimpleNamespace(crew=crew, repo=repo, folder=folder, board=board, config=CONFIG, now=1000.0)


def run(w):
    """One run of the program on the checkout of the world, with the clock of the world."""
    return w.crew.run(w.repo, w.config, clock=lambda: w.now)


@pytest.fixture
def command(w, monkeypatch, capsys, tmp_path):
    """`ontofactory crew --repo <the checkout of the world>` in this process: (the exit code, stdout, stderr).
    cli.main loads the config of the checkout, so the checkout gets a config file with `text`. It also loads the
    operator's variables from config.OPERATOR_ENV, which is here a path in the test's own folder with no file at
    it. The run has the clock of the system, because cmd_crew gives it none."""
    monkeypatch.setattr(config_mod, "OPERATOR_ENV", tmp_path / "operator.env")

    def run_command(text=KEY):
        path = w.repo / config_mod.CONFIG_FILE
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        code = main(["crew", "--repo", str(w.repo)])
        out, err = capsys.readouterr()
        return code, out, err

    return run_command


def item(item_id, *stages, **fields):
    """An item of the run record with these stages, each as (name, status), and the title `Fix the price`."""
    return Item(id=item_id, stages=[Stage(name, status) for name, status in stages],
                **{"title": "Fix the price", **fields})


def passed(*names):
    return [(name, "passed") for name in names]


def upto(name):
    """Each stage before this one, passed: the item then stands at this stage."""
    return passed(*STAGES[:STAGES.index(name)])


def record(w, *items):
    """Writes a run record of exactly these items, with the writer of the model."""
    path = w.repo / runner_mod.RECORD_FILE
    path.unlink(missing_ok=True)  # save_items adds to a record that exists
    save_items(path, list(items))


def write(w, text):
    """Writes the text of a run record itself, for a record that the helpers of the model cannot write."""
    path = w.repo / runner_mod.RECORD_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def as_json(*entries, version=1):
    """The JSON text of a run record. An entry is an item or the dict of one. A lone surrogate becomes an escape."""
    return json.dumps({"version": version, "repo": "",
                       "items": [entry.to_dict() if isinstance(entry, Item) else entry for entry in entries]})


def body(item_id, *lines):
    """The body of the card of an item: the item line, these lines and the last line."""
    return "\n".join([f"item: {item_id}", *lines, LAST])


def get(page):
    return ("GET", f"{LIST}&limit=50&page={page}", None)


def create(title, text):
    return ("POST", f"{BASE}/issues", {"title": title, "body": text})


def edit(number, **fields):
    return ("PATCH", f"{BASE}/issues/{number}", fields)


def add(number, *names):
    return ("POST", f"{BASE}/issues/{number}/labels", {"labels": list(names)})


def drop(number, label_id):
    return ("DELETE", f"{BASE}/issues/{number}/labels/{label_id}", None)


def sent(w):
    """The requests that the board got since the last look, each as (method, path, parsed body)."""
    seen = [(request["method"], request["path"], request["body"]) for request in w.board.requests]
    w.board.requests.clear()
    return seen


def give(w, call, status):
    """The board answers each request that equals call, a (method, path, parsed body), with this status."""
    method, path, parsed = call
    w.board.give(re.escape(f"{method} {path}"), status, parsed)


def made(w, *items):
    """Writes a record of these items and runs once on a board that has no card of them: each has its card then.
    The requests of that run are forgotten."""
    record(w, *items)
    assert run(w) == (f"{len(items)} items: {len(items)} made, 0 changed, 0 as they were", 0)
    w.board.requests.clear()


def names(issue):
    return sorted(label["name"] for label in issue["labels"])


def cards(w):
    """Each issue of the board as (title, body, state, the names of its labels in their order)."""
    return [(issue["title"], issue["body"], issue["state"], names(issue)) for issue in w.board.issues]


def log(w, name="checkout"):
    """The lines of the program's log, each without its start. The start is checked: the time in UTC with seconds,
    in the form of the shift log, then the name of the checkout folder and a colon. This helper does not compare
    the time itself: the test of the time of a line does."""
    text = (w.folder / "crew.log").read_text(encoding="utf-8")
    assert text == "" or text.endswith("\n")
    start = re.compile(rf"\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00 {re.escape(name)}: ")
    lines = text.split("\n")[:-1]
    assert all(start.match(line) for line in lines), lines
    return [start.sub("", line, count=1) for line in lines]


def free(w):
    """True when the shift lease and the checkout lease can both be taken, so no run holds one of them."""
    with shift_mod.lease() as held, checkout_lease(w.repo):
        return held


def files(folder):
    """Each file under a folder with its bytes."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def without(row, key):
    return {name: value for name, value in row.items() if name != key}


def shares(text, secret):
    """True when text holds 8 characters in a row of secret, in either case of the letters."""
    text, secret = text.lower(), secret.lower()
    return any(secret[at:at + 8] in text for at in range(len(secret) - 7))


def no_secret(w, *texts):
    """True when neither the token nor its Basic pair is in the program's log or in one of these texts."""
    texts = ((w.folder / "crew.log").read_text(encoding="utf-8"), *texts)
    return not any(secret in text for secret in (TOKEN, BASIC) for text in texts)


# the guard and the fake board itself: one test for each rule of the fake that a test of the program rests on


def test_a_test_that_reaches_the_opener_with_no_fake_in_its_place_fails_and_sends_nothing(no_connection):
    """The rule of change B: no test opens a connection. The guard stands at gitea._OPEN in each test of this file,
    so a request that no fake board takes raises there and is noted, and the real opener is never called."""
    with pytest.raises(AssertionError, match="reached the opener of the client with no fake in its place"):
        gitea.Gitea(TOKEN).call("GET", f"{BASE}/issues")
    assert no_connection == [f"http://127.0.0.1:3900/api/v1{BASE}/issues"]
    no_connection.clear()  # the guard fails each test that ends with an entry here, and this test made one


def test_the_fake_lists_the_newest_issue_first_in_pages_of_the_limit_up_to_an_empty_page(board):
    """Section 13: the rows come newest first. A page holds `limit` rows and the page after the last row is empty,
    which is where pages() of the client stops. The tests of the paged list rest on this."""
    for number in range(1, 6):
        board.issue(f"issue {number}")
    client = gitea.Gitea(TOKEN)

    def numbers(query):
        return [row["number"] for row in client.call("GET", f"{BASE}/issues?{query}")[1]]

    assert (numbers("limit=2&page=1"), numbers("limit=2&page=3"), numbers("limit=2&page=4")) == ([5, 4], [1], [])
    assert [row["number"] for row in client.pages(f"{BASE}/issues?state=all")] == [5, 4, 3, 2, 1]
    assert [request["path"] for request in board.requests[3:]] == [
        f"{BASE}/issues?state=all&limit=50&page=1", f"{BASE}/issues?state=all&limit=50&page=2"]


def test_the_fake_lists_open_issues_only_with_no_state_and_no_pull_request_with_type_issues(board):
    """Section 13: a list with no `state` holds the open issues only, and a list with no `type` holds the pull
    requests too. So a program that leaves one of the two out of its path misses a closed card or reads a pull
    request as a card, and a test of the program shows it."""
    board.issue("an open issue")
    board.issue("a closed issue", state="closed")
    board.issue("a pull request", pull=True)
    client = gitea.Gitea(TOKEN)

    def numbers(query):
        return [row["number"] for row in client.call("GET", f"{BASE}/issues{query}")[1]]

    assert numbers("") == [3, 1] and numbers("?state=all") == [3, 2, 1] and numbers("?state=closed") == [2]
    assert numbers("?type=issues") == [1] and numbers("?state=all&type=issues") == [2, 1]
    row = client.call("GET", f"{BASE}/issues?state=all&type=issues")[1][0]
    assert {name: row[name] for name in FIELDS} == {"number": 2, "title": "a closed issue", "body": "",
                                                    "state": "closed", "content_version": 0, "labels": []}
    assert sorted(set(row) - set(FIELDS)) == ["id", "pull_request", "user"]  # fields that the program does not read


def test_the_fake_makes_an_issue_as_the_server_stores_it(board):
    """Sections 3.1 and 13: a create call gives 201 with the version 0, the state open and no label. The white
    space at the ends of a title goes, and then each NUL of a title and of a body becomes a space, so a NUL at the
    end of a title leaves a space there. A title of more than 255 bytes is stored shorter, with U+2026 at its end.
    So a title that leaves the rules of the design differs on the next run."""
    client = gitea.Gitea(TOKEN)
    status, row = client.call("POST", f"{BASE}/issues", {"title": "  a\x00b \x00\t", "body": " c\x00d\n"})
    assert status == 201 and {name: row[name] for name in FIELDS} == {
        "number": 1, "title": "a b  ", "body": " c d\n", "state": "open", "content_version": 0, "labels": []}
    assert client.call("POST", f"{BASE}/issues", {"title": "a" * 255, "body": ""})[1]["title"] == "a" * 255
    long = client.call("POST", f"{BASE}/issues", {"title": "a" * 256, "body": ""})[1]
    assert (long["number"], long["title"]) == (3, "a" * 252 + "\u2026")
    assert [issue["title"] for issue in board.issues] == ["a b  ", "a" * 255, "a" * 252 + "\u2026"]


def test_the_fake_edits_a_body_by_its_version_and_a_title_and_a_state_with_no_version(board):
    """Section 13: a body edit with another version than the stored one gets 409 and changes nothing. With the
    stored one it gets 201 and the version rises by one. A title edit and a state edit get 201 and leave the
    version, and a title edit does not cut the white space at the ends."""
    issue = board.issue("a title", "a body")
    client, path = gitea.Gitea(TOKEN), f"{BASE}/issues/1"
    assert client.call("PATCH", path, {"body": "new", "content_version": 1})[0] == 409
    assert (issue["body"], issue["content_version"]) == ("a body", 0)
    status, row = client.call("PATCH", path, {"body": "new\x00text", "content_version": 0})
    assert (status, row["body"], row["content_version"]) == (201, "new text", 1)
    status, row = client.call("PATCH", path, {"title": " kept \x00"})
    assert (status, row["title"], row["content_version"]) == (201, " kept  ", 1)
    status, row = client.call("PATCH", path, {"state": "closed"})
    assert (status, row["state"], row["content_version"]) == (201, "closed", 1)
    assert client.call("PATCH", path, {"title": "a" * 300})[1]["title"] == "a" * 252 + "\u2026"
    assert issue == {"number": 1, "title": "a" * 252 + "\u2026", "body": "new text", "state": "closed", "labels": [],
                     "content_version": 1, "pull": False}


def test_the_fake_adds_labels_by_name_and_an_exclusive_one_takes_off_the_others_of_its_scope(board):
    """Section 13: a label POST gives 200 with the labels of the issue after the call. A name that the repository
    lacks is dropped. An exclusive label takes off each other exclusive label of the issue with the same scope,
    the part of the name before its last slash: stage/decide takes off stage/plan and leaves stage/sub/x, and
    stage/sub/y takes off stage/sub/x and leaves stage/decide. A label that is not exclusive stays, and so does
    one of another scope. A label that the issue carries is not added a second time."""
    board.label("stage/loose")
    board.label("kind/bug", exclusive=True)
    board.label("stage/sub/x", exclusive=True)
    board.label("stage/sub/y", exclusive=True)
    issue = board.issue("a title", labels=("stage/plan", "stage/loose", "kind/bug", "needs/person", "stage/sub/x"))
    status, rows = gitea.Gitea(TOKEN).call("POST", f"{BASE}/issues/1/labels", {"labels": ["stage/decide", "no/such"]})
    assert status == 200 and [(row["id"], row["name"]) for row in rows] == [
        (15, "kind/bug"), (13, "needs/person"), (4, "stage/decide"), (14, "stage/loose"), (16, "stage/sub/x")]
    assert names(issue) == ["kind/bug", "needs/person", "stage/decide", "stage/loose", "stage/sub/x"]
    again = {"labels": ["stage/sub/y", "needs/person"]}
    status, rows = gitea.Gitea(TOKEN).call("POST", f"{BASE}/issues/1/labels", again)
    assert status == 200 and [row["id"] for row in rows] == [15, 13, 4, 14, 17]


def test_the_fake_takes_a_label_off_by_its_id_and_answers_204_also_when_the_issue_does_not_carry_it(board):
    """Section 13: DELETE of a label of an issue by the id of the label gives 204, also for a label that the issue
    does not carry."""
    issue = board.issue("a title", labels=("stage/plan", "needs/person"))
    client = gitea.Gitea(TOKEN)
    assert client.call("DELETE", f"{BASE}/issues/1/labels/13") == (204, None) and names(issue) == ["stage/plan"]
    assert client.call("DELETE", f"{BASE}/issues/1/labels/13") == (204, None) and names(issue) == ["stage/plan"]


def test_the_fake_lists_and_makes_the_labels_of_the_repository(board):
    """Section 8 and 13: the list of the labels of a repository has pages, and a label create gives 201 with the
    label, whose color has no #. No test of the program uses these two routes. The label step of the setup tool
    does."""
    client = gitea.Gitea(TOKEN)
    rows = client.pages(f"{BASE}/labels")
    assert [row["name"] for row in rows] == sorted(gitea.LABELS)
    assert [row["name"] for row in rows if not row["exclusive"]] == ["needs/person"]
    assert [row["name"] for row in client.call("GET", f"{BASE}/labels?limit=5&page=3")[1]] == sorted(gitea.LABELS)[10:]
    made_label = client.call("POST", f"{BASE}/labels", {"name": "kind/bug", "color": "#d93f0b", "exclusive": True})
    assert made_label == (201, {"id": 14, "name": "kind/bug", "color": "d93f0b", "exclusive": True})
    assert client.call("POST", f"{BASE}/labels", {"name": "kind/bug", "color": "#1d76db", "exclusive": False})[1] == {
        "id": 15, "name": "kind/bug", "color": "1d76db", "exclusive": False}  # the server has no check against it
    assert [label["id"] for label in board.labels if label["name"] == "kind/bug"] == [14, 15]


def test_the_fake_answers_401_to_a_token_that_it_does_not_know_and_404_to_a_route_that_it_lacks(board):
    """Section 13: the server answers 401 to a token that it does not know. The fake notes a method and a path
    that it lacks and answers 404, and the fixture fails a test that ends with such a note, so a PUT of labels
    cannot pass in silence."""
    other = gitea.Gitea("0123abcd" * 5)  # 40 hex characters, built from pieces: a token that the board does not know
    assert other.call("GET", f"{BASE}/issues")[0] == 401
    board.tokens.append("0123abcd" * 5)  # a board can know more than one token
    assert other.call("GET", f"{BASE}/issues") == (200, [])
    client = gitea.Gitea(TOKEN)
    assert client.call("GET", f"{BASE}/issues") == (200, [])
    assert client.call("PUT", f"{BASE}/issues/1/labels", {"labels": []})[0] == 404
    assert client.call("GET", "/repos/ontofactory/another/issues")[0] == 404
    assert client.call("PATCH", f"{BASE}/issues/1", {"state": "closed"})[0] == 404  # the board has no issue 1
    assert board.unknown == [f"PUT {BASE}/issues/1/labels", "GET /repos/ontofactory/another/issues",
                             f"PATCH {BASE}/issues/1"]
    board.unknown.clear()  # the fixture fails each test that ends with an entry here, and this test made three


def test_the_fake_records_the_method_the_path_the_body_the_header_and_the_time_limit_of_each_request(board):
    """Section 9: the fake records each request with its method, its path, its body, its Authorization header and
    the time limit that the opener got. The tests of the calls of a card read this record."""
    client = gitea.Gitea(TOKEN)
    client.call("POST", f"{BASE}/issues", {"title": "a title", "body": "a body"})
    client.call("GET", f"{BASE}/issues?state=all&page=2")
    assert board.requests == [
        {"method": "POST", "path": f"{BASE}/issues", "body": {"title": "a title", "body": "a body"},
         "authorization": f"token {TOKEN}", "timeout": 60},
        {"method": "GET", "path": f"{BASE}/issues?state=all&page=2", "body": None,
         "authorization": f"token {TOKEN}", "timeout": 60}]


def test_a_test_can_give_the_fake_a_status_change_an_answer_and_run_a_hook_before_an_answer(board):
    """Section 9: the three things that a test can do to the fake. A given status changes nothing on the board. A
    hook runs before the answer to a request of its pattern and sees the request, and a hook that raises an
    OSError is a call with no answer."""
    issue = board.issue("a title")
    client, path = gitea.Gitea(TOKEN), f"{BASE}/issues/1"
    board.give(f"PATCH {BASE}/issues/1", 500, {"state": "closed"})
    assert client.call("PATCH", path, {"state": "closed"})[0] == 500 and issue["state"] == "open"
    assert client.call("PATCH", path, {"title": "another"})[0] == 201  # another body: the status is not given
    board.give("DELETE .*", 403)
    assert client.call("DELETE", f"{path}/labels/3")[0] == 403
    board.change("GET .*page=1", lambda rows: [row | {"number": True} for row in rows])
    assert client.call("GET", f"{BASE}/issues?page=1")[1][0]["number"] is True
    assert client.call("GET", f"{BASE}/issues?page=2")[1] == []
    seen = []
    board.hook("POST .*", lambda request: seen.append((request["path"], len(board.issues))))
    client.call("POST", f"{BASE}/issues", {"title": "a second", "body": ""})
    assert client.call("GET", f"{BASE}/issues?page=2")[1] == []  # a request of another pattern: the hook does not run
    assert seen == [(f"{BASE}/issues", 1)] and len(board.issues) == 2  # the hook ran before the board made the issue

    def down(request):
        raise TimeoutError("the read timed out")

    board.hook(f"PATCH {BASE}/issues/2", down)
    with pytest.raises(gitea.GiteaError) as raised:
        client.call("PATCH", f"{BASE}/issues/2", {"state": "closed"})
    assert str(raised.value) == f"PATCH /api/v1{BASE}/issues/2: {DOWN}: the read timed out"
    assert raised.value.status is None and board.issues[1]["state"] == "open"


# design 9.2, test 1


@pytest.mark.parametrize("item_id, title, expected", [
    pytest.param("GH-1", "Fix the price", "GH-1 Fix the price", id="the id, one space and the title"),
    pytest.param("GH-1", "", "GH-1", id="an empty title leaves the id alone"),
    pytest.param("GH-1", "  Fix \t\x0c the\r\n\u00a0 price  ", "GH-1 Fix the price",
                 id="a run of white space is one space"),
    pytest.param("GH-1", "a" + " " * 300 + "b", "GH-1 a b", id="a run of white space is one space before the cut"),
    pytest.param("GH-1", "a" * 300, "GH-1 " + "a" * 250, id="300 ASCII characters are cut to 255"),
    pytest.param("GH-1", "a" * 249, "GH-1 " + "a" * 249, id="254 bytes stay"),
    pytest.param("GH-1", "a" * 250, "GH-1 " + "a" * 250, id="255 bytes stay"),
    pytest.param("GH-1", "a" * 251, "GH-1 " + "a" * 250, id="256 bytes lose one"),
    pytest.param("GH-1", "\u00e9" * 200, "GH-1 " + "\u00e9" * 125, id="two-byte characters that end at byte 255"),
    pytest.param("GH-12", "\u00e9" * 200, "GH-12 " + "\u00e9" * 124, id="a two-byte character across byte 255"),
    pytest.param("GH-1", "\u20ac" * 100, "GH-1 " + "\u20ac" * 83, id="a three-byte character across byte 255"),
    pytest.param("GH-1", "a" * 249 + " " + "b" * 50, "GH-1 " + "a" * 249, id="a cut that falls after a space"),
    pytest.param("GH-1", "Fix\x00the price\x00", "GH-1 Fix the price", id="a NUL inside and a NUL at the end"),
    pytest.param("GH-1", "Fix \ud800 now", "GH-1 Fix ? now", id="a lone surrogate"),
    pytest.param("a" * 300, "Fix the price", "a" * 255, id="an id of 300 characters"),
])
def test_the_title_of_a_card_is_the_id_and_the_title_of_the_item_in_a_form_that_the_server_keeps(
        crew, item_id, title, expected):
    """Section 3.1. The title is the item id, one space and the item title. A NUL is a space, a character that
    UTF-8 cannot hold is a question mark, each run of white space is one space with none at the ends, and the cut
    is at 255 bytes of UTF-8 on a character boundary, with no white space left at the end. White space is each
    character that split() of a text takes, so a form feed and a no-break space too, and the text is made plain
    before the cut. The server stores such a title as it was sent. Another form would cost one title call and one
    comment at each run."""
    assert crew.card(Item(id=item_id, title=title)).title == expected
    assert len(expected.encode("utf-8")) <= 255


# design 9.2, test 2


def test_the_body_of_a_card_is_the_item_line_the_lines_of_its_values_and_the_last_line(crew):
    """Section 3.2. The lines are joined with a line feed, with no line end after the last one. The item line is
    first, because the program finds a card by it. The last line tells a person where to put a note."""
    full = item("GH-7", *upto("pr"), issue_url=URL, pr_url=PULL, metrics={"verified_sha": "0123abc"})
    assert crew.card(full).body == (
        "item: GH-7\n"
        "GitHub issue: https://github.com/o/r/issues/7\n"
        "GitHub pull request: https://github.com/o/r/pull/9\n"
        "verified head: 0123abc\n"
        "ontofactory crew writes this text, and writes it again when it differs. Put a note in a comment.")
    assert crew.card(item("GH-7")).body == (
        "item: GH-7\n"
        "ontofactory crew writes this text, and writes it again when it differs. Put a note in a comment.")


@pytest.mark.parametrize("fields, lines", [
    pytest.param({"issue_url": URL}, [f"GitHub issue: {URL}"], id="a pull request that is null"),
    pytest.param({"issue_url": URL, "pr_url": ""}, [f"GitHub issue: {URL}"], id="a pull request that is empty"),
    pytest.param({"issue_url": "", "pr_url": PULL}, [f"GitHub pull request: {PULL}"], id="an issue that is empty"),
    pytest.param({"issue_url": " \t\r\n\x0c\u00a0", "pr_url": "\x00"}, [], id="only white space and only a NUL"),
    pytest.param({"issue_url": "https://x/1\r\nitem: GH-9", "pr_url": "a\x00b\n"},
                 ["GitHub issue: https://x/1 item: GH-9", "GitHub pull request: a b"], id="a line break and a NUL"),
])
def test_the_issue_line_and_the_pull_request_line_of_a_body_are_there_for_a_value_that_is_not_empty(
        crew, fields, lines):
    """Section 3.2. A value goes through the rule of the title for a plain text, so it is one line that the server
    stores as sent, and a value that is empty after that gives no line. A line break inside a value would else
    make a second line, which could be read as the line of another item."""
    assert crew.card(item("GH-7", **fields)).body == "\n".join(["item: GH-7", *lines, LAST])


@pytest.mark.parametrize("verify, metrics, lines", [
    pytest.param("passed", {"verified_sha": "0123abc"}, ["verified head: 0123abc"], id="a text while verify passed"),
    pytest.param("passed", {"verified_sha": "0123\r\nabc\x00"}, ["verified head: 0123 abc"], id="a line break"),
    pytest.param("passed", {"verified_sha": 7}, [], id="a number"),
    pytest.param("passed", {"verified_sha": None}, [], id="null"),
    pytest.param("passed", {}, [], id="no key"),
    pytest.param("passed", {"verified_sha": ""}, [], id="an empty text"),
    pytest.param("passed", {"verified_sha": " \x00 "}, [], id="only white space and a NUL"),
    pytest.param("failed", {"verified_sha": "0123abc"}, [], id="verify failed"),
    pytest.param("skipped", {"verified_sha": "0123abc"}, [], id="verify skipped"),
    pytest.param("waiting", {"verified_sha": "0123abc"}, [], id="verify waits"),
    pytest.param(None, {"verified_sha": "0123abc"}, [], id="no verify stage"),
])
def test_the_verified_head_is_in_a_body_only_while_verify_is_passed_and_the_value_is_a_text(
        crew, verify, metrics, lines):
    """Section 3.2. The key can be present while verify is not passed: a later run that failed leaves it. So the
    line is there only while the verify stage has the status passed and the key holds a text that is not empty."""
    stages = [*upto("verify"), *([("verify", verify)] if verify else [])]
    assert crew.card(item("GH-7", *stages, metrics=metrics)).body == "\n".join(["item: GH-7", *lines, LAST])


# design section 3, for the line of the verified head: no entry of section 9 holds it


@pytest.mark.parametrize("statuses, lines", [
    pytest.param(("failed", "passed"), [], id="the first failed"),
    pytest.param(("passed", "failed"), ["verified head: 0123abc"], id="the first passed"),
])
def test_of_two_entries_of_the_verify_stage_the_first_counts_for_the_verified_head(crew, statuses, lines):
    """Section 3. The program reads a stage as the runner does, so where an item holds two entries of one stage,
    the first one counts. That holds for the verify stage of the verified head too."""
    stages = [*upto("verify"), *(("verify", status) for status in statuses)]
    card = crew.card(item("GH-7", *stages, metrics={"verified_sha": "0123abc"}))
    assert card.body == "\n".join(["item: GH-7", *lines, LAST])


# design 9.2, test 3


@pytest.mark.parametrize("text, expected", [
    ("item: GH-1\r\nmore\r\n", "item: GH-1"), ("item: GH-1\rmore", "item: GH-1"),
    ("item: GH-1\nmore\nand more", "item: GH-1"), (" \titem: GH-1 \t\nmore", "item: GH-1"),
    ("item: GH-1", "item: GH-1"), ("\nitem: GH-1", ""), ("", ""),
    ("item: GH-1\x0cmore\nand more", "item: GH-1\x0cmore"),
])
def test_first_line_gives_the_part_before_the_first_line_break_with_no_white_space_at_its_ends(
        crew, text, expected):
    """Section 3.2. A card belongs to the item whose line equals the first line of the body. A person who edits a
    body in a browser can leave other line ends there, and the card is still found. A line break is a carriage
    return or a line feed, and no other character: a form feed inside a line does not end it."""
    assert crew.first_line(text) == expected


# design 9.2, test 4


@pytest.mark.parametrize("it, labels", [
    pytest.param(item("GH-1"), ("stage/intake",), id="no stage"),
    pytest.param(item("GH-1", *upto("decide"), ("decide", "skipped")), ("stage/implement",),
                 id="the first stage that is not done, after a skipped decide"),
    pytest.param(item("GH-1", *upto("decide"), ("decide", "skipped"), *passed(*STAGES[4:10]), ("deploy", "skipped"),
                      ("smoke", "skipped")), ("stage/smoke",), id="each stage done, three of them skipped"),
    pytest.param(item("GH-1", *upto("decide"), ("decide", "waiting"), ("implement", "passed"), ("verify", "failed")),
                 ("stage/decide", "needs/person"), id="a stage that is not done before a passed stage"),
    pytest.param(item("GH-1", *passed(*STAGES[:6]), route={"lane": "human"}), ("stage/route", "needs/person"),
                 id="a routed human-lane item"),
    pytest.param(item("INC-4", ("observe", "passed"), type="incident"), ("stage/intake",),
                 id="an incident item with a passed observe stage"),
    pytest.param(item("GH-1", *passed("intake"), route={"lane": "human"}), ("stage/route",),
                 id="the human lane in the route record and no route stage"),
    pytest.param(item("GH-1", *passed("intake"), ("route", "waiting"), route={"lane": "human"}), ("stage/route",),
                 id="the human lane in the route record and a route stage that is not done"),
    pytest.param(item("GH-1", route={"lane": "human"}), ("stage/intake",),
                 id="the human lane in the route record after a restart from intake"),
    pytest.param(item("GH-1", *passed("intake", "route"),
                      route={"lane": "test", "routed_by": "owner-a", "router_lane": "human"}), ("stage/plan",),
                 id="sent on from the human lane to the test lane"),
    pytest.param(item("GH-1", *passed("intake"), ("route", "failed"), ("route", "passed")),
                 ("stage/route", "needs/person"), id="two entries of one stage, the first failed"),
    pytest.param(item("GH-1", *passed("intake", "route"), ("route", "failed")), ("stage/plan",),
                 id="two entries of one stage, the first done"),
    pytest.param(item("GH-1", *passed("intake"), ("route", "waiting"), ("route", "passed"), route={"lane": "human"}),
                 ("stage/route",), id="two entries of the route stage, the first waits, and the human lane"),
    pytest.param(item("INC-4", ("observe", "failed"), type="incident"), ("stage/intake",),
                 id="an incident item with a failed observe stage"),
])
def test_the_stage_label_of_a_card_names_the_stage_at_which_the_item_stands(crew, it, labels):
    """Section 3.3. The stage is route for a routed human-lane item, else the first stage of STAGES that is not
    done, also when a stage after it is done, else smoke. The rule reads a stage as the runner does, so the first
    of two entries counts, for the place of the item and for the status of its stage, and it does not read observe.
    The human lane in the route record counts only while the route stage is done: a route stage that waits is not."""
    assert crew.card(it).labels == labels


# design 9.3, test 45, for the stage label


def test_a_routed_human_lane_item_whose_route_stage_is_skipped_stands_at_route(crew):
    """Sections 3.3 to 3.5. A stage is done when it is passed or skipped, so an item whose route stage is skipped
    and whose route record names the human lane is a routed human-lane item. Here each other stage is passed: the
    card stands at route, carries needs/person and is open. It does not stand at smoke, and it is not closed."""
    card = crew.card(item("GH-1", *((name, "skipped" if name == "route" else "passed") for name in STAGES),
                          route={"lane": "human"}))
    assert (card.labels, card.state) == (("stage/route", "needs/person"), "open")


# design 9.2, test 5


@pytest.mark.parametrize("it, labels", [
    pytest.param(item("GH-1", *upto("decide"), ("decide", "waiting")), ("stage/decide", "needs/person"),
                 id="a decide stage that waits"),
    pytest.param(item("GH-1", *upto("approve"), ("approve", "waiting")), ("stage/approve", "needs/person"),
                 id="an approve stage that waits"),
    pytest.param(item("GH-1", *upto("verify"), ("verify", "failed")), ("stage/verify", "needs/person"),
                 id="a failed stage"),
    pytest.param(item("GH-1", *upto("implement"), ("implement", "running")), ("stage/implement", "needs/person"),
                 id="a running stage"),
    pytest.param(item("GH-1", *passed("intake", "route"), route={"lane": "human"}), ("stage/route", "needs/person"),
                 id="a routed human-lane item"),
    pytest.param(item("GH-1", *upto("plan"), ("plan", "waiting")), ("stage/plan",), id="a plan stage that waits"),
    pytest.param(item("GH-1", *upto("implement"), ("implement", "waiting")), ("stage/implement",),
                 id="an implement stage that waits"),
    pytest.param(item("GH-1", *upto("verify"), ("verify", "waiting")), ("stage/verify",),
                 id="a verify stage that waits"),
    pytest.param(item("GH-1", *upto("ci"), ("ci", "waiting")), ("stage/ci",), id="a ci stage that waits"),
    pytest.param(item("GH-1", *upto("decide")), ("stage/decide",), id="a stage with no record"),
    pytest.param(item("GH-1", *upto("decide"), ("implement", "failed")), ("stage/decide",),
                 id="a failed stage after the stage at which the item stands"),
    *[pytest.param(item("GH-1", *upto(name), (name, "waiting")), (f"stage/{name}",), id=f"{name} waits")
      for name in STAGES if name not in ("decide", "approve")],
    pytest.param(item("GH-1", *upto("plan"), ("decide", "waiting")), ("stage/plan",),
                 id="a waiting decide stage after the stage at which the item stands"),
    pytest.param(item("GH-1", *upto("plan"), ("approve", "waiting")), ("stage/plan",),
                 id="a waiting approve stage after the stage at which the item stands"),
])
def test_a_card_carries_needs_person_for_a_stage_that_a_person_must_act_on(crew, it, labels):
    """Section 3.4. The label is there for a routed human-lane item, and for the stage at which the item stands
    when it failed, when it is decide or approve and waits, or when a run that died left it as running. Only that
    stage is read. The labels are a tuple with the stage label first, which is the order of the label call."""
    assert crew.card(it).labels == labels


# design 9.3, test 45, for needs/person


def test_a_running_stage_after_the_stage_at_which_the_item_stands_gives_no_needs_person(crew):
    """Section 3.4. The label reads only the stage at which the item stands. Here the item stands at decide, which
    has no record, and the implement stage after it is left as running: the card carries the stage label alone."""
    assert crew.card(item("GH-1", *upto("decide"), ("implement", "running"))).labels == ("stage/decide",)


# design 9.2, test 6


@pytest.mark.parametrize("it, state", [
    pytest.param(item("GH-1", *passed(*STAGES)), "closed", id="each stage passed"),
    pytest.param(item("GH-1", *upto("decide"), ("decide", "skipped"), *passed(*STAGES[4:10]), ("deploy", "skipped"),
                      ("smoke", "skipped")), "closed", id="passed and skipped stages"),
    pytest.param(item("GH-1", *upto("smoke")), "open", id="the last stage has no record"),
    pytest.param(item("GH-1", *upto("ci"), *passed(*STAGES[8:])), "open", id="one stage in the middle has no record"),
    pytest.param(item("GH-1", *upto("smoke"), ("smoke", "failed")), "open", id="the last stage failed"),
    pytest.param(item("GH-1", *passed(*STAGES), route={"lane": "human"}), "open",
                 id="a routed human-lane item with each stage done"),
    pytest.param(item("GH-1"), "open", id="no stage"),
    pytest.param(item("GH-1", *upto("smoke"), ("smoke", "failed"), ("smoke", "passed")), "open",
                 id="two entries of the last stage, the first failed"),
])
def test_a_card_is_closed_when_each_stage_is_done_and_the_item_is_no_routed_human_lane_item(crew, it, state):
    """Section 3.5. The factory log has an end line after a failed stage and after a route to the human lane too,
    so the program does not read it: those are the cards that need a person. The rule reads a stage as the runner
    does (section 3), so of two entries of one stage the first counts."""
    assert crew.card(it).state == state


# design 9.2, test 7


@pytest.mark.parametrize("item_id", [
    pytest.param("GH-1\nmore", id="a line break"), pytest.param("GH-1\n", id="a line break at the end"),
    pytest.param(" GH-1", id="white space at the start"),
    pytest.param("GH-1 ", id="white space at the end"), pytest.param("GH 1", id="a space inside"),
    pytest.param("GH\x001", id="a NUL"), pytest.param("GH-\u00e9", id="a letter that is not ASCII"),
    pytest.param("-GH", id="a dash first"), pytest.param(".GH", id="a dot first"), pytest.param("", id="empty"),
    pytest.param("GH/1", id="a slash"), pytest.param("GH#1", id="a number sign"), pytest.param("GH:1", id="a colon"),
    pytest.param("GH+1", id="a plus sign"),
    pytest.param(7, id="a number"), pytest.param(["GH-1"], id="a list"), pytest.param({"id": "GH-1"}, id="an object"),
    pytest.param(None, id="null"),
    pytest.param("GH-1\rmore", id="a carriage return"), pytest.param("GH-1\tmore", id="a tab"),
    *[pytest.param(f"GH{chr(code)}1", id=f"the ASCII character {code} inside") for code in range(128)
      if not re.fullmatch("[A-Za-z0-9_.-]", chr(code))],
    *[pytest.param(f"{chr(code)}GH", id=f"the ASCII character {code} first") for code in range(128)
      if not re.fullmatch("[A-Za-z0-9_]", chr(code))],
])
def test_an_item_whose_id_is_not_of_the_form_that_the_runner_takes_gets_no_card(crew, item_id):
    """Section 3.6. An id of the runner's form has no line break, no white space and no character that the server
    could change, so it comes back from the server as it went in. Another id could get a new card at each run. The
    form is a letter, a digit or an underscore first, and then these, a dot and a dash. So the rows hold each other
    ASCII character, inside an id and as its first character."""
    with pytest.raises(ValueError) as raised:
        crew.card(item(item_id))
    assert str(raised.value) == "the item id is not of the form that the runner takes"


@pytest.mark.parametrize("fields", [
    pytest.param({"title": None}, id="a title that is null"), pytest.param({"issue_url": 7}, id="an issue that is 7"),
    pytest.param({"pr_url": 7}, id="a pull request that is 7"), pytest.param({"route": "human"}, id="a route text"),
    pytest.param({"metrics": None}, id="metrics that are null"),
    pytest.param({"title": 7}, id="a title that is 7"), pytest.param({"issue_url": None}, id="an issue that is null"),
    pytest.param({"metrics": "x"}, id="metrics that are a text"),
    pytest.param({"metrics": []}, id="metrics that are a list"),
])
def test_an_item_with_a_field_of_another_type_than_the_record_has_gets_no_card(crew, fields):
    """Section 3.6. The loader of the model checks no type, so a record that a person edited can hold such an
    item. The card of such an item would hold a text that nobody wrote."""
    with pytest.raises(ValueError) as raised:
        crew.card(item("GH-1", **fields))
    assert str(raised.value) == "the item has a field of the wrong type"


@pytest.mark.parametrize("item_id", ["CON", "GH-1.", "a", "_", "9.x-y_Z"])
def test_an_id_of_the_form_gets_a_card_also_where_the_runner_refuses_it(crew, item_id):
    """Section 3.6. The runner refuses a device name and an id that ends with a dot. The card program takes them:
    they are safe as a first line."""
    card = crew.card(item(item_id))
    assert (card.title, card.body) == (f"{item_id} Fix the price", f"item: {item_id}\n{LAST}")
    assert (card.labels, card.state) == (("stage/intake",), "open")


def test_a_run_counts_an_item_with_no_card_as_failed_with_no_call_and_goes_on_with_the_next_item(w):
    """Sections 3.6 and 4.2. Each of the two kinds of item with no card fails alone: the run sends no call for it,
    names it in one line also when its id has a line break, and gives the next item its card."""
    write(w, as_json(item("GH-1\nmore"), item("GH-2", title=None), item("GH-3")))
    assert run(w) == ("3 items: 1 made, 0 changed, 0 as they were, 2 failed: "
                      "GH-1 more (the item id is not of the form that the runner takes), "
                      "GH-2 (the item has a field of the wrong type)", 1)
    assert sent(w) == [get(1), create("GH-3 Fix the price", body("GH-3")), add(1, "stage/intake")]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200",
                      "failed for GH-1 more: the item id is not of the form that the runner takes",
                      "failed for GH-2: the item has a field of the wrong type",
                      f"POST {BASE}/issues 201 for GH-3", f"POST {BASE}/issues/1/labels 200 for GH-3",
                      "run: 3 items: 1 made, 0 changed, 0 as they were, 2 failed: "
                      "GH-1 more (the item id is not of the form that the runner takes), "
                      "GH-2 (the item has a field of the wrong type)"]


def test_card_of_a_full_item_reads_no_file(crew, monkeypatch):
    """Section 3. card() takes the item and nothing else and reads no file, so it returns the card while
    builtins.open is refused. The test refuses io.open, through which pathlib opens a file, and os.open too."""
    full = item("GH-7", *upto("approve"), ("approve", "waiting"), issue_url=URL, pr_url=PULL,
                route={"lane": "proof"}, metrics={"verified_sha": "0123abc"})

    def refused(*args, **kwargs):
        raise AssertionError("card() opened a file")

    with monkeypatch.context() as patch:
        for module in (builtins, io, os):
            patch.setattr(module, "open", refused)
        card = crew.card(full)
    assert card == ("GH-7 Fix the price", body("GH-7", f"GitHub issue: {URL}", f"GitHub pull request: {PULL}",
                                               "verified head: 0123abc"), ("stage/approve", "needs/person"), "open")
    assert (card.title, card.body, card.labels, card.state) == tuple(card) and type(card) is crew.Card


# design 9.3, test 45, for an item that gets no card


@pytest.mark.parametrize("fields", [
    pytest.param({"route": []}, id="a route that is an empty list"),
    pytest.param({"pr_url": 0}, id="a pull request that is the number 0"),
])
def test_a_field_of_another_type_whose_value_counts_as_false_gets_no_card(crew, fields):
    """Section 3.6. The check is for the type of a field and not for its truth. A route that is an empty list is no
    object and not null, and a pr_url that is the number 0 is no text and not null, so neither item gets a card."""
    with pytest.raises(ValueError) as raised:
        crew.card(item("GH-1", **fields))
    assert str(raised.value) == "the item has a field of the wrong type"


# design 9.2, test 8


def test_a_bend_item_gets_a_card_as_each_other_item_of_the_record(w, command):
    """Section 4. A Bend item is an item of the run record as each other, so it gets a card. The config of the
    checkout lists the id of the item under [pdd] bend_items. The run goes through the command line, which loads
    that config: the card program reads the record and not the list. A Bend item waits at decide until the
    operator approves its law pins, so its card carries needs/person there."""
    record(w, item("SALE", *upto("decide"), ("decide", "waiting"), issue_url=URL), item("GH-7", *upto("plan")))
    assert command(KEY + '\n[pdd]\nbend_items = ["SALE"]\n') == (0, "2 items: 2 made, 0 changed, 0 as they were\n", "")
    assert sent(w) == [get(1), create("SALE Fix the price", body("SALE", f"GitHub issue: {URL}")),
                       add(1, "stage/decide", "needs/person"),
                       create("GH-7 Fix the price", body("GH-7")), add(2, "stage/plan")]
    assert cards(w) == [
        ("SALE Fix the price", body("SALE", f"GitHub issue: {URL}"), "open", ["needs/person", "stage/decide"]),
        ("GH-7 Fix the price", body("GH-7"), "open", ["stage/plan"])]


# design 9.1, case 2


def test_one_item_gets_one_card_and_a_second_run_with_no_change_in_the_record_sends_no_write(w):
    """Section 5. A new card costs a create call with the title and the body, and one label call. A card that
    equals the computed card costs no call, so the second run sends the two calls of the list and nothing else."""
    record(w, item("GH-1", *upto("plan"), issue_url=URL))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1", f"GitHub issue: {URL}")),
                       add(1, "stage/plan")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1", f"GitHub issue: {URL}"), "open", ["stage/plan"])]
    assert run(w) == ("1 items: 0 made, 0 changed, 1 as they were", 0)
    assert sent(w) == [get(1), get(2)] and len(w.board.issues) == 1


# design 9.1, case 3


def test_after_a_restart_from_an_earlier_stage_the_next_run_moves_the_card_back(w):
    """Sections 3.3 and 5. A restart drops the records of the stages from its stage on, so the item stands at an
    earlier stage. The POST of that stage label takes the old one off, because the stage labels are exclusive."""
    made(w, item("GH-1", *upto("verify")))
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/verify"])]
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/plan")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]


# design 9.1, case 4


def test_a_waiting_approve_a_failed_stage_and_a_human_lane_item_carry_needs_person_and_a_waiting_ci_does_not(w):
    """Section 3.4, through a run: the label call of each card names the stage label first and then needs/person.
    A ci stage waits for a check and not for a person."""
    record(w, item("GH-1", *upto("approve"), ("approve", "waiting")),
           item("GH-2", *upto("implement"), ("implement", "failed")),
           item("GH-3", *passed("intake", "route"), route={"lane": "human"}),
           item("GH-4", *upto("ci"), ("ci", "waiting")))
    assert run(w) == ("4 items: 4 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1),
                       create("GH-1 Fix the price", body("GH-1")), add(1, "stage/approve", "needs/person"),
                       create("GH-2 Fix the price", body("GH-2")), add(2, "stage/implement", "needs/person"),
                       create("GH-3 Fix the price", body("GH-3")), add(3, "stage/route", "needs/person"),
                       create("GH-4 Fix the price", body("GH-4")), add(4, "stage/ci")]
    assert [names(issue) for issue in w.board.issues] == [
        ["needs/person", "stage/approve"], ["needs/person", "stage/implement"], ["needs/person", "stage/route"],
        ["stage/ci"]]


# design 9.1, case 5


@pytest.mark.parametrize("refused, said", [
    pytest.param(".*", f"the list of cards failed: GET {LIST} page 1: not status 200 with a list (status 403): "
                 "no write", id="each call"),
    pytest.param("(POST|PATCH|DELETE) .*", "2 items: 0 made, 0 changed, 0 as they were, 2 failed: "
                 f"GH-1 (POST {BASE}/issues/1/labels: status 403), GH-2 (POST {BASE}/issues: status 403)",
                 id="each write"),
])
def test_with_a_server_that_refuses_each_call_a_run_changes_no_byte_of_the_record_or_of_the_factory_log(
        w, refused, said):
    """Section 4. A run writes one file, its log. It writes nothing in the clone, in the run record or in the
    factory log, also when each call fails."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")), item("GH-2"))
    (w.repo / runner_mod.RECORD_FILE).with_name(runner_mod.LOG_FILE).write_bytes(b'{"item": "GH-1", "kind": "end"}\n')
    before = files(w.repo)
    w.board.give(refused, 403)
    assert run(w) == (said, 1)
    assert files(w.repo) == before and sorted(before) == ["factory-runs/attempts.jsonl", "factory-runs/lifecycle.json"]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]


# design 9.1, case 6


def test_on_a_new_board_with_the_labels_of_the_setup_tool_a_run_writes_each_card_again_and_no_item_has_two_cards(
        w, monkeypatch):
    """Sections 4, 8 and 11. The program keeps no state file and finds each card by the first line of its body, so
    after a new volume and a setup run one run writes each card again. The new board has no label and no issue,
    and it knows other tokens than the first one. The test runs the two steps of the setup tool whose results the
    program reads, and no other step: the tool's save() writes the token file of crew-board, the token and one
    line feed, and its label step makes the 13 labels with the admin client. That step sends one GET and 13 POST
    calls, each POST with the name, the color and the exclusive value of its label (section 8, step 3). The first
    run then sends the calls of the run on the first board again, and the second run writes nothing. The runs pass
    only with the token of the new file."""
    record(w, item("GH-1", *upto("plan"), issue_url=URL), item("GH-2", *passed(*STAGES)),
           item("GH-3", *upto("approve"), ("approve", "waiting")))
    calls = [get(1), create("GH-1 Fix the price", body("GH-1", f"GitHub issue: {URL}")), add(1, "stage/plan"),
             create("GH-2 Fix the price", body("GH-2")), add(2, "stage/smoke"), edit(2, state="closed"),
             create("GH-3 Fix the price", body("GH-3")), add(3, "stage/approve", "needs/person")]
    written = [("GH-1 Fix the price", body("GH-1", f"GitHub issue: {URL}"), "open", ["stage/plan"]),
               ("GH-2 Fix the price", body("GH-2"), "closed", ["stage/smoke"]),
               ("GH-3 Fix the price", body("GH-3"), "open", ["needs/person", "stage/approve"])]
    assert run(w) == ("3 items: 3 made, 0 changed, 0 as they were", 0)
    assert sent(w) == calls and cards(w) == written
    w.board = FakeBoard("widgets", SECOND, ADMIN)
    monkeypatch.setattr(gitea, "_OPEN", w.board)
    monkeypatch.setattr(sys, "path", sys.path.copy())  # the tool puts the src folder of its checkout on the path
    tool = load_tool()
    tool.save(config_mod.GITEA_DIR / "crew-board.token", SECOND + "\n")
    assert (w.folder / "crew-board.token").read_bytes() == f"{SECOND}\n".encode()
    tool.labels(gitea.Gitea(ADMIN), "widgets")
    assert tool.said == ["labels of the board: 13 made, 0 there"]
    assert [request["body"] for request in w.board.requests] == [None, *(
        {"name": name, "color": "#d93f0b" if name == "needs/person" else "#1d76db", "exclusive": name != "needs/person"}
        for name in gitea.LABELS)]
    assert [(method, path) for method, path, _ in sent(w)] == [
        ("GET", f"{BASE}/labels?limit=50&page=1"), *[("POST", f"{BASE}/labels")] * 13]
    assert [(label["name"], label["exclusive"]) for label in w.board.labels] == [
        (name, name != "needs/person") for name in gitea.LABELS]
    assert run(w) == ("3 items: 3 made, 0 changed, 0 as they were", 0)
    assert sent(w) == calls and cards(w) == written
    assert run(w) == ("3 items: 0 made, 0 changed, 3 as they were", 0)
    assert sent(w) == [get(1), get(2)] and cards(w) == written and w.board.unknown == []


# design 9.1, case 7


def test_a_run_that_finds_the_stop_file_sends_no_call(w):
    """Section 4, step 4. While the STOP file exists the program sends no call. That is no failure: the code is 0,
    and the log has the run line."""
    record(w, item("GH-1"))
    runner_mod.STOP_FILE.write_text("stop\n")
    assert run(w) == ("STOP is set: no call", 0)
    assert sent(w) == [] and log(w) == ["run: STOP is set: no call"]


def test_a_run_that_finds_the_shift_lease_taken_sends_no_call(w):
    """Section 4, step 5. A pass of the shift or a drill turn holds the lease, and the card program does not run
    beside it. The code is 0, and the log has the run line."""
    record(w, item("GH-1"))
    with shift_mod.lease() as held:
        assert held and run(w) == ("the shift lease is taken: no call", 0)
    assert sent(w) == [] and log(w) == ["run: the shift lease is taken: no call"]


def test_a_run_that_finds_the_checkout_lease_taken_sends_no_call(w):
    """Section 4, step 6. A run of the factory holds the checkout lease while it writes the run record, so the
    card program does not read the record then. The code is 0, and the log has the run line."""
    record(w, item("GH-1"))
    with checkout_lease(w.repo):
        assert run(w) == ("the checkout lease is taken: no call", 0)
    assert sent(w) == [] and log(w) == ["run: the checkout lease is taken: no call"]


# design 9.1, case 8


def test_a_list_of_120_cards_is_read_in_pages_of_50_up_to_an_empty_page(w):
    """Section 4, step 8. The run reads the list with pages() of the client: 50 rows for each page, up to the
    first empty page. The path has state=all, so a closed card is found, and type=issues, so a pull request is no
    card."""
    made(w, *(item(f"GH-{number}", *upto("plan")) for number in range(1, 121)))
    w.board.issue("a pull request", "item: GH-500", labels=("stage/plan",), pull=True)
    assert run(w) == ("120 items: 0 made, 0 changed, 120 as they were", 0)
    assert [(method, path) for method, path, _ in sent(w)] == [
        ("GET", f"/repos/ontofactory/widgets/issues?state=all&type=issues&limit=50&page={page}")
        for page in (1, 2, 3, 4)]


# design 9.1, case 9


def test_a_decide_stage_that_waits_again_with_a_failed_stage_after_it_carries_stage_decide_and_needs_person(w):
    """Sections 3.3 and 3.4, through a run. After a blocked agent the decide stage waits again, and the record of
    the later stage that failed is still there. The card stands at decide, where a person must act."""
    record(w, item("GH-1", *upto("decide"), ("decide", "waiting"), ("implement", "failed")))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/decide", "needs/person")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["needs/person", "stage/decide"])]


# design 9.1, case 10


def test_the_closed_card_of_a_restarted_item_is_opened_again_and_no_second_card_is_made(w):
    """Sections 3.5 and 5. The list holds the closed cards too, so the run finds the card of an item that was done.
    A restart drops stage records, so the card is open again, and the state edit to open is the first call."""
    made(w, item("GH-1", *passed(*STAGES)))
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "closed", ["stage/smoke"])]
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, state="open"), add(1, "stage/plan")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]


# design 9.1, case 11


def test_a_human_lane_card_and_the_card_of_a_failed_last_stage_stay_open_and_the_card_of_a_done_item_is_closed(w):
    """Section 3.5, through a run. The card of a done item gets its state edit to closed as the last call. A
    human-lane card and the card of an item whose last stage failed get no state call: they need a person."""
    record(w, item("GH-1", *passed(*STAGES), route={"lane": "human"}), item("GH-2", *passed(*STAGES)),
           item("GH-3", *upto("smoke"), ("smoke", "failed")))
    assert run(w) == ("3 items: 3 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1),
                       create("GH-1 Fix the price", body("GH-1")), add(1, "stage/route", "needs/person"),
                       create("GH-2 Fix the price", body("GH-2")), add(2, "stage/smoke"), edit(2, state="closed"),
                       create("GH-3 Fix the price", body("GH-3")), add(3, "stage/smoke", "needs/person")]
    assert [state for _, _, state, _ in cards(w)] == ["open", "closed", "open"]
    assert run(w) == ("3 items: 0 made, 0 changed, 3 as they were", 0)
    assert sent(w) == [get(1), get(2)]


# design 9.1, case 13


def test_a_403_for_the_first_of_three_writes_of_a_card_fails_the_item_and_the_next_item_gets_its_calls(w):
    """Section 4.2. A refused call ends the work on that item for this run, and the run goes on with the next
    item. The server answers 403 also where the cause is one card, so a 403 does not end the run."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide"), title="Fix the tax", pr_url=PULL), item("GH-2"))
    text = body("GH-1", f"GitHub pull request: {PULL}")
    w.board.give(f"PATCH {BASE}/issues/1", 403)
    assert run(w) == (f"2 items: 1 made, 0 changed, 0 as they were, 1 failed: GH-1 (PATCH {BASE}/issues/1: "
                      "status 403)", 1)
    assert sent(w) == [get(1), get(2), edit(1, body=text, content_version=0),
                       create("GH-2 Fix the price", body("GH-2")), add(2, "stage/intake")]
    assert cards(w)[0] == ("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])
    w.board.given.clear()
    assert run(w) == ("2 items: 0 made, 1 changed, 1 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, body=text, content_version=0), edit(1, title="GH-1 Fix the tax"),
                       add(1, "stage/decide")]


# design 9.3, test 9


def test_an_empty_crew_repository_raises_and_sends_no_call(w):
    """Section 4, step 1. With the key empty the card program is off. The command line prints the text and exits
    with 2. No call goes out and no log line is written."""
    with pytest.raises(ValueError) as raised:
        w.crew.run(w.repo, from_dict({"engine": {"cell": True}}), clock=lambda: w.now)
    assert str(raised.value) == "[crew] repository is empty: the card program is off"
    assert sent(w) == [] and not (w.folder / "crew.log").exists()


TOKEN_FILES = [  # what is at the path of the token file: nothing, a folder, or a file with these bytes
    pytest.param(None, id="no file"), pytest.param("a folder", id="a folder at its path"),
    pytest.param(f"{TOKEN}0\n".encode(), id="41 hex characters"),
    pytest.param(f"{TOKEN.upper()}\n".encode(), id="upper-case letters"),
    pytest.param(f"the secret is {TOKEN}\n".encode(), id="a text before the token"),
    pytest.param(f"{TOKEN[:39]}g\n".encode(), id="a letter that is no hex digit"),
    pytest.param(b"\xff\xfe" + TOKEN.encode(), id="bytes that are no UTF-8"),
]


@pytest.mark.parametrize("content", TOKEN_FILES)
def test_a_token_file_that_is_missing_or_wrong_raises_with_no_part_of_its_text_and_sends_no_call(w, content):
    """Section 4, step 2. The text of the error names the folder and the setup tool. It never holds the value or
    a part of it: the command line prints it, and the shift writes it to its log. No call goes out, and the run
    writes no log line, because with no token there may be no folder. The text is fixed but for the folder, so the
    first assertion holds that rule. The last one states the rule in the words of the design, no 8 characters in a
    row of the file's text: after the first one it can fail only for the path of the folder."""
    path = w.folder / "crew-board.token"
    path.unlink()
    if content == "a folder":
        path.mkdir()
    elif content is not None:
        path.write_bytes(content)
    with pytest.raises(ValueError) as raised:
        run(w)
    assert str(raised.value) == f"no token of crew-board in {w.folder}: run tools/gitea_setup.py"
    assert sent(w) == [] and not (w.folder / "crew.log").exists()
    assert not isinstance(content, bytes) or not shares(str(raised.value), content.decode("latin-1"))


@pytest.mark.parametrize("content", TOKEN_FILES)
def test_through_the_command_line_a_token_file_that_is_missing_or_wrong_gives_the_code_2_and_the_text_on_stderr(
        w, command, content):
    """Section 4, step 2. cli.main prints the text of the error to stderr, after the name of the command, and exits
    with 2. Nothing goes to stdout, no call goes out and no log line is written. The last assertion states the rule
    in the words of the design, no 8 characters in a row of the file's text on either stream: after the ones before
    it, it can fail only for the path of the folder."""
    path = w.folder / "crew-board.token"
    path.unlink()
    if content == "a folder":
        path.mkdir()
    elif content is not None:
        path.write_bytes(content)
    code, out, err = command()
    assert (code, out) == (2, "")
    assert err == f"ontofactory crew: no token of crew-board in {w.folder}: run tools/gitea_setup.py\n"
    assert sent(w) == [] and not (w.folder / "crew.log").exists()
    assert not isinstance(content, bytes) or not shares(out + err, content.decode("latin-1"))


@pytest.mark.parametrize("content", [
    pytest.param(f"{TOKEN}\r\n", id="a carriage return and a line feed at its end"),
    pytest.param(f" \t{TOKEN}\t \n", id="a space and a tab at both ends"),
])
def test_a_token_file_with_white_space_at_its_ends_is_read(w, content):
    """Section 4, step 2. The program cuts the white space at the ends of the file's text, so a file that an editor
    on Windows saved still gives the token. Each request carries it in the token header."""
    (w.folder / "crew-board.token").write_bytes(content.encode())
    assert run(w) == ("0 items: 0 made, 0 changed, 0 as they were", 0)
    assert [request["authorization"] for request in w.board.requests] == [f"token {TOKEN}"]


# design section 4, step 1, for the command line: no entry of section 9 holds it


def test_through_the_command_line_an_empty_crew_repository_gives_the_code_2_and_the_text_on_stderr(w, command):
    """Section 4, step 1. cli.main prints the text to stderr, after the name of the command, and exits with 2. The
    config file of the checkout is empty here, so the key has its default. Nothing goes to stdout, no call goes
    out and no log line is written."""
    assert command("") == (2, "", "ontofactory crew: [crew] repository is empty: the card program is off\n")
    assert sent(w) == [] and not (w.folder / "crew.log").exists()


# design section 4, steps 2 and 3, for the folder in the two texts: no entry of section 9 holds it


def test_the_text_of_a_missing_token_and_of_a_log_that_cannot_be_opened_names_the_folder_as_it_is(
        w, monkeypatch, tmp_path):
    """Section 4, steps 2 and 3. The two texts name the folder as it is and with no cut, so that a person finds it.
    The folder does not go through the rule of a part of a line: here its path has two spaces in a row and more
    than 200 characters, and both come back."""
    folder = tmp_path / ("gitea  " + "x" * max(0, 197 - len(str(tmp_path))))
    folder.mkdir()
    monkeypatch.setattr(config_mod, "GITEA_DIR", folder)
    assert len(str(folder)) > 200
    with pytest.raises(ValueError) as raised:
        run(w)
    assert str(raised.value) == f"no token of crew-board in {folder}: run tools/gitea_setup.py"
    (folder / "crew-board.token").write_bytes(f"{TOKEN}\n".encode())
    (folder / "crew.log").mkdir()
    assert run(w) == (f"the log crew.log in {folder} cannot be opened: no call", 1)
    assert sent(w) == []


# design section 4.4, for the folder that the program does not make: no entry of section 9 holds it


def test_a_run_with_no_token_folder_raises_the_text_of_a_missing_token_and_does_not_make_the_folder(w):
    """Section 4.4. The program does not make the folder of its log: the setup tool makes it, with its access
    rules. With no folder there is no token file, so the run raises the text of step 2, and the folder is not
    there after the run."""
    (w.folder / "crew-board.token").unlink()
    w.folder.rmdir()
    with pytest.raises(ValueError) as raised:
        run(w)
    assert str(raised.value) == f"no token of crew-board in {w.folder}: run tools/gitea_setup.py"
    assert sent(w) == [] and not w.folder.exists()


# design 9.3, test 10


def test_a_log_that_cannot_be_opened_ends_the_run_with_no_call(w):
    """Section 4, step 3. The log is opened before the first call, so that no call goes out without its line. The
    line of this run is on the screen only."""
    record(w, item("GH-1"))
    (w.folder / "crew.log").mkdir()
    assert run(w) == (f"the log crew.log in {w.folder} cannot be opened: no call", 1)
    assert sent(w) == [] and free(w)


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="this system has no /dev/full")
def test_a_log_on_a_full_disk_ends_the_run_after_its_first_call(w):
    """Section 4.4. An error from the write of a call line is an error that no rule names: the run sends no further
    call. A write to /dev/full fails as a write to a full disk does."""
    made(w, item("GH-1", *upto("plan")))
    (w.folder / "crew.log").unlink()
    (w.folder / "crew.log").symlink_to("/dev/full")
    record(w, item("GH-1", *upto("decide")))
    assert run(w) == ("the run failed: OSError", 1)
    assert sent(w) == [get(1)] and free(w)
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]


def test_a_second_run_adds_its_lines_after_those_of_the_first_run(w):
    """Section 4.4. The log is opened for append, so it keeps the lines of each run."""
    record(w, item("GH-1", *upto("plan")))
    run(w)
    first = [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
             f"POST {BASE}/issues/1/labels 200 for GH-1", "run: 1 items: 1 made, 0 changed, 0 as they were"]
    assert log(w) == first
    run(w)
    assert log(w) == [*first, f"GET {LIST}&limit=50&page=1 200", f"GET {LIST}&limit=50&page=2 200",
                      "run: 1 items: 0 made, 0 changed, 1 as they were"]


# design section 4.4, for an error from the write of a line of an item: test 10 of 9.3 has the first write only


@pytest.mark.parametrize("first, calls", [
    pytest.param("GH-1", [create("GH-1 Fix the price", body("GH-1"))], id="at the line of a call of an item"),
    pytest.param("GH 1", [], id="at the line of a failed item"),
])
def test_an_error_from_the_write_of_a_line_of_an_item_ends_the_run_with_no_further_call(w, monkeypatch, first, calls):
    """Section 4.4. An error from the write of a call line or of a `failed for` line is an error that no rule
    names: the run sends no further call and gives the type of the error. The write of the run line fails here
    too, and it changes neither the line nor the code. A stand-in for open(), at builtins.open and at io.open,
    through which pathlib opens a file, gives the log a write that takes one line, the one of the list call, and
    raises OSError for each later line, as a write to a full disk does. So this test runs on each system."""
    real, lines = builtins.open, []

    def opened(file, *args, **kwargs):
        stream = real(file, *args, **kwargs)
        if str(file) != str(w.folder / "crew.log"):
            return stream

        def write(text):
            if lines:
                raise OSError("the disk is full")
            lines.append(stream.write(text))

        return SimpleNamespace(write=write, flush=stream.flush, close=stream.close)

    record(w, item(first), item("GH-2"))
    with monkeypatch.context() as patch:
        for module in (builtins, io):
            patch.setattr(module, "open", opened)
        assert run(w) == ("the run failed: OSError", 1)
    assert sent(w) == [get(1), *calls] and free(w)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200"]


# design 9.3, test 45, for an error from the write of the run line alone and from the close of the log


@pytest.mark.parametrize("raises, last", [
    pytest.param("write", [], id="the write of the run line"),
    pytest.param("close", ["run: 1 items: 1 made, 0 changed, 0 as they were"], id="the close of the log"),
])
def test_an_error_from_the_write_of_the_run_line_alone_or_from_the_close_of_the_log_changes_no_line_and_no_code(
        w, monkeypatch, raises, last):
    """Section 4.4. An error from the write of the run line, or from the close of the log, changes neither the
    returned line nor the code. Here the run is a full run with the code 0, and each line of a call is written.
    One thing alone raises OSError: the write of the run line, or the close of the log, which closes the file
    first. A stand-in for open(), at builtins.open and at io.open, gives the log that write and that close. It
    keeps each try of the write of the run line and of the close, and each error that it raises. So the test
    shows that the run reached the error: it tried the write of the run line one time and then the close one
    time, the one that the case names raised, and the real file of the log is closed after the run."""
    real, streams, tried, raised = builtins.open, [], [], []

    def opened(file, *args, **kwargs):
        stream = real(file, *args, **kwargs)
        if str(file) != str(w.folder / "crew.log"):
            return stream
        streams.append(stream)

        def write(text):
            if " run: " in text:
                tried.append("write")
                if raises == "write":
                    raised.append("write")
                    raise OSError("the disk is full")
            stream.write(text)

        def close():
            tried.append("close")
            stream.close()
            if raises == "close":
                raised.append("close")
                raise OSError("the disk is full")

        return SimpleNamespace(write=write, flush=stream.flush, close=close)

    record(w, item("GH-1"))
    with monkeypatch.context() as patch:
        for module in (builtins, io):
            patch.setattr(module, "open", opened)
        assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                      f"POST {BASE}/issues/1/labels 200 for GH-1", *last]
    assert (tried, raised, [stream.closed for stream in streams]) == (["write", "close"], [raises], [True])


# design 9.3, test 46, for a log whose first write fails


def test_a_log_whose_first_write_fails_ends_the_run_with_the_type_of_the_error_and_no_further_call(w, monkeypatch):
    """Section 4.4. An error from the write of a call line is an error that no rule names, also at a call of the
    list: the run sends no further call, and its line has the type of the error and no text of it. So the list
    does not fail with the text of the error. A stand-in for open(), at builtins.open and at io.open, gives the log
    a write that raises OSError for each line, as a write to a full disk does. The test of entry 10 for the first
    write needs /dev/full, and this one runs on each system."""
    real = builtins.open

    def opened(file, *args, **kwargs):
        stream = real(file, *args, **kwargs)
        if str(file) != str(w.folder / "crew.log"):
            return stream

        def write(text):
            raise OSError("the disk is full")

        return SimpleNamespace(write=write, flush=stream.flush, close=stream.close)

    record(w, item("GH-1"))
    with monkeypatch.context() as patch:
        for module in (builtins, io):
            patch.setattr(module, "open", opened)
        assert run(w) == ("the run failed: OSError", 1)
    assert sent(w) == [get(1)] and log(w) == [] and free(w)


# design 9.3, test 11


def test_a_run_ends_at_the_first_step_that_ends_it_so_with_both_leases_taken_it_names_the_shift_lease(w):
    """Section 4: the steps of a run come in one order. Here each of the steps 1 to 7 would end the run, and the
    test takes the causes away one by one. So an empty key comes before the token, the token before the log, the
    log before STOP, STOP before the leases and the shift lease before the checkout lease. The record is read
    last, with both leases held: before that, a run of the factory can be in the middle of its write."""
    write(w, "not json")
    (w.folder / "crew-board.token").unlink()
    (w.folder / "crew.log").mkdir()
    runner_mod.STOP_FILE.write_text("stop\n")
    with checkout_lease(w.repo):
        with shift_mod.lease() as held:
            with pytest.raises(ValueError, match="the card program is off"):
                w.crew.run(w.repo, from_dict({"engine": {"cell": True}}), clock=lambda: w.now)
            with pytest.raises(ValueError, match="no token of crew-board"):
                run(w)
            (w.folder / "crew-board.token").write_bytes(f"{TOKEN}\n".encode())
            assert held and run(w) == (f"the log crew.log in {w.folder} cannot be opened: no call", 1)
            (w.folder / "crew.log").rmdir()
            assert run(w) == ("STOP is set: no call", 0)
            runner_mod.STOP_FILE.unlink()
            assert run(w) == ("the shift lease is taken: no call", 0)
        assert run(w) == ("the checkout lease is taken: no call", 0)
    assert run(w) == ("the run record cannot be read: JSONDecodeError: Expecting value: line 1 column 1 (char 0): "
                      "no call", 1)
    assert sent(w) == []


def test_a_run_holds_both_leases_during_each_call(w):
    """Section 4, step 6. The run holds both leases until its work on the items ends, so no pass of the shift and
    no run of the factory starts on this checkout while a call is in progress. A hook of the fake cannot take
    either one."""
    seen = []

    def take(request):
        with shift_mod.lease() as held:
            seen.append(held)
        try:
            with checkout_lease(w.repo):
                seen.append("taken")
        except CheckoutBusy:
            seen.append("busy")

    w.board.hook(".*", take)
    record(w, item("GH-1"))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert seen == [False, "busy"] * 3 and len(sent(w)) == 3
    assert free(w)


def test_each_way_out_of_a_run_gives_both_leases_back(w):
    """Section 4, step 6. Each way out gives both leases back: a failed list, an early end, a taken checkout lease
    and a full run. A lease that a run kept would hold each later pass of the shift."""
    record(w, item("GH-1"))
    w.board.give("GET .*", 500)
    assert run(w) == (f"the list of cards failed: GET {LIST} page 1: not status 200 with a list (status 500): "
                      "no write", 1)
    assert free(w)
    w.board.given[:] = [(f"POST {BASE}/issues", 401, None)]
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: the server refused the token "
                      "(status 401); 1 items not done", 1)
    assert free(w)
    w.board.given.clear()
    with checkout_lease(w.repo):
        assert run(w) == ("the checkout lease is taken: no call", 0)
    assert free(w)
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert free(w)


def test_a_repository_folder_that_does_not_exist_ends_the_run_and_gives_the_shift_lease_back(w):
    """Section 4. The checkout lease raises for a folder that does not exist. That is an error that no rule names,
    so the run line has the type of the error and no text of it, and the shift lease is free again."""
    assert w.crew.run(w.repo / "missing", w.config, clock=lambda: w.now) == ("the run failed: FileNotFoundError", 1)
    assert sent(w) == [] and log(w, "missing") == ["run: the run failed: FileNotFoundError"]
    with shift_mod.lease() as held:
        assert held


# design 9.3, test 46, for the leases at the write of the run line


def test_a_run_holds_no_lease_while_it_writes_its_run_line(w, monkeypatch):
    """Section 4, steps 6 and 11. The run gives both leases back and writes its run line after that, so no pass of
    the shift and no run of the factory waits for that write. A stand-in for open(), at builtins.open and at
    io.open, gives the log a write that takes both leases when the run line comes, and gives them back. It gets
    both, and the run line is written."""
    real, seen = builtins.open, []

    def opened(file, *args, **kwargs):
        stream = real(file, *args, **kwargs)
        if str(file) != str(w.folder / "crew.log"):
            return stream

        def write(text):
            if " run: " in text:
                seen.append(free(w))
            stream.write(text)

        return SimpleNamespace(write=write, flush=stream.flush, close=stream.close)

    record(w, item("GH-1"))
    with monkeypatch.context() as patch:
        for module in (builtins, io):
            patch.setattr(module, "open", opened)
        assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert seen == [True]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                      f"POST {BASE}/issues/1/labels 200 for GH-1", "run: 1 items: 1 made, 0 changed, 0 as they were"]


# design 9.3, test 12


def test_with_no_record_file_a_run_has_no_item_and_sends_the_calls_of_the_list_only(w):
    """Section 4, step 7. A record file that does not exist is a record with no item."""
    w.board.issue("a note of a person")
    assert run(w) == ("0 items: 0 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2)]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"GET {LIST}&limit=50&page=2 200",
                      "run: 0 items: 0 made, 0 changed, 0 as they were"]


@pytest.mark.parametrize("text, said", [
    pytest.param("not json", "JSONDecodeError: Expecting value: line 1 column 1 (char 0)", id="no JSON"),
    pytest.param(as_json(item("GH-1"), version=2), "ValueError: lifecycle.json version 2 is not 1",
                 id="another version"),
    pytest.param("[]", "AttributeError: 'list' object has no attribute 'get'", id="a list at the top level"),
    pytest.param('{"version": 1, "items": null}', "TypeError: 'NoneType' object is not iterable", id="items null"),
    pytest.param(as_json({"id": "GH-1", "stages": [{"name": "review", "status": "passed"}]}),
                 "ValueError: unknown stage 'review'", id="an unknown stage name"),
    pytest.param(as_json(item("GH-1"), item("GH-2"), item("GH-1", *upto("plan"))), "two items have the id GH-1",
                 id="two items with one id"),
])
def test_a_record_that_cannot_be_read_ends_the_run_with_no_call(w, text, said):
    """Section 4, step 7. The run reads the record with the loader of the runner. A record that the loader cannot
    read, and a record with two items of one id, end the run before the first call: the code is 1 and the log has
    the run line. Two cards for one id could not both be the card of the item."""
    write(w, text)
    assert run(w) == (f"the run record cannot be read: {said}: no call", 1)
    assert sent(w) == [] and log(w) == [f"run: the run record cannot be read: {said}: no call"] and free(w)


def test_a_folder_at_the_path_of_the_record_ends_the_run_with_no_call(w):
    """Section 4, step 7. The text of this error is the system's, so the test takes it from the loader itself. It
    goes through the rule of a part of a line, so the test does the same to it. This text can be short and of one
    line: the test after this one holds that rule."""
    path = w.repo / runner_mod.RECORD_FILE
    path.mkdir(parents=True)
    with pytest.raises(OSError) as raised:
        load(path)
    text = " ".join(str(raised.value).split())[:200]
    said = f"the run record cannot be read: {type(raised.value).__name__}: {text}: no call"
    assert run(w) == (said, 1)
    assert sent(w) == [] and log(w) == [f"run: {said}"]


def test_the_text_of_an_error_of_the_loader_is_one_line_with_single_spaces_cut_at_200(w):
    """Sections 4, step 7, and 4.3. The text of an error is a part of a line: each run of white space is one space
    and the cut is at 200 characters. The loader's text for this record holds the name of a key that no item has,
    with a line break, a run of spaces and more than 200 characters. The text is Python's, so the test takes it
    from the loader itself."""
    write(w, as_json({"id": "GH-1", "a\nb" + " " * 10 + "c" * 300: 1}))
    with pytest.raises(ValueError) as raised:
        load(w.repo / runner_mod.RECORD_FILE)
    text = str(raised.value)
    assert "\n" in text and " " * 10 in text and len(text) > 200
    said = f"the run record cannot be read: ValueError: {' '.join(text.split())[:200]}: no call"
    assert run(w) == (said, 1)
    assert sent(w) == [] and log(w) == [f"run: {said}"]


def test_two_items_with_the_same_id_of_a_wrong_form_fail_alone_and_the_run_goes_on(w):
    """Section 4, step 7. The check for two items with one id reads only the ids of the runner's form. An item
    with another id gets no card, so two of them cannot share one."""
    write(w, as_json(item("a b"), item("a b"), item("GH-3")))
    assert run(w) == ("3 items: 1 made, 0 changed, 0 as they were, 2 failed: "
                      "a b (the item id is not of the form that the runner takes), "
                      "a b (the item id is not of the form that the runner takes)", 1)
    assert sent(w) == [get(1), create("GH-3 Fix the price", body("GH-3")), add(1, "stage/intake")]


# design 9.3, test 45, for the id in the line of two items with one id


def test_two_items_that_share_an_id_of_more_than_80_characters_give_the_line_with_the_id_cut_to_80(w):
    """Sections 4, step 7, and 4.3. The id in the line of two items with one id is the name of an item, so it is
    cut to 80 characters as each name of an item is, and not to the 200 of each other part."""
    long = "GH-" + "a" * 97
    write(w, as_json(item(long), item(long)))
    said = f"the run record cannot be read: two items have the id {long[:80]}: no call"
    assert run(w) == (said, 1)
    assert sent(w) == [] and log(w) == [f"run: {said}"]


# design 9.3, test 46, for a record that is nested too deep


def test_a_record_that_is_nested_too_deep_ends_the_run_with_no_call_and_the_line_names_recursion_error(w):
    """Section 4, step 7. The JSON reader raises RecursionError for a record that is nested too deep, and the run
    takes each Exception of the load as a record that cannot be read. The items of this record are 200,000 lists,
    one inside the other. The text of the error is Python's, so the test holds the start and the end of the run
    line and not the whole of it."""
    write(w, '{"version": 1, "repo": "", "items": ' + "[" * 200000 + "]" * 200000 + "}")
    said, code = run(w)
    assert said.startswith("the run record cannot be read: RecursionError: ") and said.endswith(": no call")
    assert code == 1 and sent(w) == [] and log(w) == [f"run: {said}"] and free(w)


# design 9.3, test 13


@pytest.mark.parametrize("bad, what", [
    pytest.param(lambda row: "a text", "a row of the list is no object", id="a text"),
    pytest.param(lambda row: without(row, "number"), "a row of the list has no usable number", id="no number"),
    pytest.param(lambda row: row | {"number": True}, "a row of the list has no usable number", id="a boolean number"),
    pytest.param(lambda row: row | {"number": "1"}, "a row of the list has no usable number",
                 id="a number that is a text"),
    pytest.param(lambda row: without(row, "title"), "a row of the list has no usable title", id="no title"),
    pytest.param(lambda row: row | {"title": 7}, "a row of the list has no usable title", id="a title that is 7"),
    pytest.param(lambda row: without(row, "body"), "a row of the list has no usable body", id="no body key"),
    pytest.param(lambda row: row | {"body": 7}, "a row of the list has no usable body", id="a body that is 7"),
    pytest.param(lambda row: row | {"state": ""}, "a row of the list has no usable state", id="an empty state"),
    pytest.param(lambda row: row | {"state": "merged"}, "a row of the list has no usable state",
                 id="a state that is neither open nor closed"),
    pytest.param(lambda row: without(row, "content_version"), "a row of the list has no usable content_version",
                 id="no version"),
    pytest.param(lambda row: row | {"content_version": "0"}, "a row of the list has no usable content_version",
                 id="a version that is a text"),
    pytest.param(lambda row: row | {"content_version": False}, "a row of the list has no usable content_version",
                 id="a version that is a boolean"),
    pytest.param(lambda row: row | {"labels": {}}, "a row of the list has no usable labels", id="labels, no list"),
    pytest.param(lambda row: row | {"labels": ["stage/plan"]}, "a row of the list has no usable labels",
                 id="a label that is a text"),
    pytest.param(lambda row: row | {"labels": [without(row["labels"][0], "id")]},
                 "a row of the list has no usable labels", id="a label with no id"),
    pytest.param(lambda row: row | {"labels": [row["labels"][0] | {"id": "3"}]},
                 "a row of the list has no usable labels", id="a label whose id is a text"),
    pytest.param(lambda row: row | {"labels": [row["labels"][0] | {"id": True}]},
                 "a row of the list has no usable labels", id="a label whose id is a boolean"),
    pytest.param(lambda row: row | {"labels": [row["labels"][0] | {"name": 7}]},
                 "a row of the list has no usable labels", id="a label whose name is 7"),
    pytest.param(lambda row: row | {"number": 1.5}, "a row of the list has no usable number",
                 id="a number with a fraction"),
    pytest.param(lambda row: row | {"title": None}, "a row of the list has no usable title",
                 id="a title that is null"),
    pytest.param(lambda row: row | {"body": 0}, "a row of the list has no usable body", id="a body that is 0"),
    pytest.param(lambda row: row | {"content_version": 1.5}, "a row of the list has no usable content_version",
                 id="a version with a fraction"),
    pytest.param(lambda row: row | {"labels": [row["labels"][0] | {"id": 1.5}]},
                 "a row of the list has no usable labels", id="a label whose id has a fraction"),
])
def test_a_row_of_the_list_that_is_not_in_the_form_fails_the_list_with_no_write(w, bad, what):
    """Section 4, step 8. The run compares each card with its row, so a row that it cannot read in full fails the
    list, and a failed list ends the run with no write. The line names the first field that is wrong."""
    record(w, item("GH-1"))
    w.board.issue("a title", "a body", labels=("stage/plan",))
    w.board.change("GET .*page=1", lambda rows: [bad(rows[0])])
    assert run(w) == (f"the list of cards failed: {what}: no write", 1)
    assert sent(w) == [get(1), get(2)]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"GET {LIST}&limit=50&page=2 200",
                      f"run: the list of cards failed: {what}: no write"]


@pytest.mark.parametrize("first", range(len(FIELDS)))
def test_a_row_with_more_than_one_wrong_field_names_the_first_of_the_order(w, first):
    """Section 4, step 8. The run checks the fields of a row in one order: the number, the title, the body, the
    state, the version, the labels. The line names the first one of that order that is wrong."""
    w.board.issue("a title", "a body", labels=("stage/plan",))
    w.board.change("GET .*page=1", lambda rows: [{key: value for key, value in rows[0].items()
                                                  if key not in FIELDS[first:]}])
    assert run(w) == (f"the list of cards failed: a row of the list has no usable {FIELDS[first]}: no write", 1)


def test_a_bad_row_on_the_second_page_fails_the_list_too(w):
    """Section 4, step 8. The check is for each row of each page."""
    record(w, item("GH-1"))
    for number in range(51):
        w.board.issue(f"a note {number}")
    w.board.change("GET .*page=2", lambda rows: ["a text"])
    assert run(w) == ("the list of cards failed: a row of the list is no object: no write", 1)
    assert sent(w) == [get(1), get(2), get(3)]


def test_a_row_with_a_body_of_null_is_read_as_a_card_with_an_empty_body(w):
    """Section 4, step 8. A body of null counts as an empty text. Such a row does not fail the list: it is no card
    of an item, and the run line names it only when it carries a stage label."""
    w.board.issue("a card with a stage label", labels=("stage/plan",))
    w.board.issue("a note of a person")
    w.board.change("GET .*page=1", lambda rows: [row | {"body": None} for row in rows])
    assert run(w) == ("0 items: 0 made, 0 changed, 0 as they were; open cards with no item: #1", 0)
    assert sent(w) == [get(1), get(2)]


def test_a_row_that_is_on_two_pages_counts_once_and_the_first_one_read_counts(w):
    """Section 4, step 9. An issue that a person makes while the run reads the pages moves each row down by one,
    so the last row of a page is the first row of the next one. Here two new issues put the two last rows of page
    1 on page 2 again. The card with no item is named once. The card of the item counts as the run read it first,
    so the title that a person gave it between the two pages costs no call in this run."""
    made(w, item("GH-1", *upto("plan")))
    w.board.issue("a card of no item", labels=("stage/plan",))
    for number in range(48):
        w.board.issue(f"a note {number}")

    def person(request):
        w.board.issue("a new note")
        w.board.issue("a second new note")
        w.board.issues[0]["title"] = "GH-1 a title of a person"

    w.board.hook("GET .*page=2", person)
    assert run(w) == ("1 items: 0 made, 0 changed, 1 as they were; open cards with no item: #2", 0)
    assert sent(w) == [get(1), get(2), get(3)]
    assert w.board.issues[0]["title"] == "GH-1 a title of a person" and len(w.board.issues) == 52


def test_a_page_that_equals_the_page_before_it_fails_the_list(w):
    """Section 4, step 8. The rule is the client's: a route that does not read `page` would never send an empty
    page. The text of the client's error is in the line."""
    record(w, item("GH-1"))
    w.board.issue("a note of a person")
    w.board.change("GET .*", lambda rows: [w.board.row(w.board.issues[0])])
    assert run(w) == (f"the list of cards failed: GET {LIST} page 2: the same rows as page 1: no write", 1)
    assert sent(w) == [get(1), get(2)]


def test_a_repository_named_statuses_fails_the_list_with_a_run_line_and_no_line_of_a_call(w, monkeypatch):
    """Section 4, step 8. The config takes the word as a repository name, and the client refuses a path with that
    part before it sends anything. So the run has no call and no line of a call, and the list fails with the text
    of the client."""
    fake = FakeBoard("statuses", TOKEN)
    monkeypatch.setattr(gitea, "_OPEN", fake)
    w.config = from_dict({"crew": {"repository": "statuses"}, "engine": {"cell": True}})
    record(w, item("GH-1"))
    said = ("the list of cards failed: GET /repos/ontofactory/statuses/issues?state=all&type=issues&limit=50&page=1: "
            "this client sends no merge call and no status call: no write")
    assert run(w) == (said, 1)
    assert fake.requests == [] and log(w) == [f"run: {said}"]


def test_a_value_error_of_the_opener_at_the_list_is_no_refusal_and_the_call_has_its_line_with_a_dash(w):
    """Sections 4.1 and 4.4. A refusal is a ValueError of the client that left no record in its list of calls. A
    ValueError that the opener raises comes after the client recorded the call, so the call went out and has its
    line, with a dash for the status. The error is one that no rule names: the run line has the name of its type
    and no text of it. The list does not fail with the text of the error, as it does after a refusal."""
    def broken(request):
        raise ValueError("the text of this error")

    record(w, item("GH-1"))
    w.board.hook("GET .*", broken)
    assert run(w) == ("the run failed: ValueError", 1)
    assert sent(w) == [get(1)]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 -", "run: the run failed: ValueError"] and free(w)


# design section 4, step 8, for a ValueError that is not the client's: no entry of section 9 holds it


def test_a_value_error_that_is_not_of_the_client_ends_the_run_in_the_list_with_the_type_of_the_error(w):
    """Section 4, step 8. A refusal of the client fails the list. Each other error that no rule names ends the
    run with the name of its type and no text of it, also a ValueError: here the clock of the run raises one
    before the call of the second page."""
    def clock():
        if w.board.requests:
            raise ValueError("the text of this error")
        return w.now

    w.board.issue("a note of a person")
    assert w.crew.run(w.repo, w.config, clock=clock) == ("the run failed: ValueError", 1)
    assert sent(w) == [get(1)]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", "run: the run failed: ValueError"] and free(w)


# design 9.3, test 14


@pytest.mark.parametrize("order", [pytest.param(1, id="the newest row first"), pytest.param(-1, id="the oldest first")])
def test_of_two_cards_with_one_first_line_the_lowest_number_is_the_card_and_the_other_is_named(w, order):
    """Section 4, step 9. The card with the lowest number is the card of the item, in each order of the rows. The
    run line names the other one while it is open, also when it has no label: it is the second card of an item."""
    made(w, item("GH-1", *upto("plan")))
    second = w.board.issue("a second card", body("GH-1"))
    w.board.change("GET .*page=1", lambda rows: rows[::order])
    assert run(w) == ("1 items: 0 made, 0 changed, 1 as they were; open cards with no item: #2", 0)
    assert sent(w) == [get(1), get(2)]
    second["state"] = "closed"
    assert run(w) == ("1 items: 0 made, 0 changed, 1 as they were", 0)
    assert sent(w) == [get(1), get(2)]


def test_of_two_cards_with_one_first_line_the_lowest_number_is_the_card_also_when_it_is_closed(w):
    """Section 4, step 9. The card with the lowest number is the card of the item, also when it is closed and the
    other one is open. So the run opens the closed card of a restarted item again, and it names the other."""
    made(w, item("GH-1", *passed(*STAGES)))
    w.board.issue("a second card", body("GH-1"), labels=("stage/plan",))
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were; open cards with no item: #2", 0)
    assert sent(w) == [get(1), get(2), edit(1, state="open"), add(1, "stage/plan")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"]),
                        ("a second card", body("GH-1"), "open", ["stage/plan"])]


def test_an_open_issue_with_a_stage_label_or_an_item_line_and_no_item_is_named(w):
    """Section 4.3. An open card with no item is an open issue of the list that is the card of no item of the
    record and that has a stage label or an item line. A closed one is not named, and neither is an issue of a
    person with no stage label and no item line. A stage label is each label whose name starts with stage/, also
    one that is not of the 12 of the board, and no label with another start."""
    made(w, item("GH-1", *upto("plan")))
    w.board.issue("a stage label and no item line", "a note", labels=("stage/plan",))
    w.board.issue("a closed one", "a note", state="closed", labels=("stage/plan",))
    w.board.issue("a note of a person", "a note\nitem: GH-9")
    w.board.issue("the card of an item that the record no longer holds", body("GH-9"))
    w.board.issue("a person label alone", "a note", labels=("needs/person",))
    w.board.issue("a closed card of no item", body("GH-8"), state="closed")
    w.board.label("stage/other")
    w.board.label("staged/once")
    w.board.issue("a stage label that is not of the board", "a note", labels=("stage/other",))
    w.board.issue("a label with a name close to those", "a note", labels=("staged/once",))
    assert run(w) == ("1 items: 0 made, 0 changed, 1 as they were; open cards with no item: #2, #5, #8", 0)
    assert sent(w) == [get(1), get(2)]


def test_five_open_cards_with_no_item_give_the_three_lowest_numbers_in_order_and_the_count_of_the_rest(w):
    """Section 4.3. The run line names three numbers at most, the lowest first, in each order of the rows."""
    for number in range(5):
        w.board.issue(f"a card {number}", labels=("stage/plan",))
    w.board.change("GET .*page=1", lambda rows: [rows[at] for at in (2, 4, 0, 3, 1)])
    assert run(w) == ("0 items: 0 made, 0 changed, 0 as they were; open cards with no item: #1, #2, #3 and 2 more", 0)


# design 9.3, test 15


def test_the_cards_are_written_in_the_order_of_the_run_record(w):
    """Section 4, step 10. The run goes through the items in the order of the record."""
    record(w, item("GH-3"), item("GH-1"), item("GH-2"))
    assert run(w) == ("3 items: 3 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-3 Fix the price", body("GH-3")), add(1, "stage/intake"),
                       create("GH-1 Fix the price", body("GH-1")), add(2, "stage/intake"),
                       create("GH-2 Fix the price", body("GH-2")), add(3, "stage/intake")]


# design 9.3, test 16


def test_stop_that_appears_during_the_pages_of_the_list_ends_the_run_with_no_write(w):
    """Section 4.1. The client of the run looks for the STOP file before each call. With STOP set it sends nothing
    and the run ends. That is no failure, so the code is 0, and the log has no line for the call that was held
    back."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")))
    w.board.hook("GET .*page=1", lambda request: runner_mod.STOP_FILE.write_text("stop\n"))
    assert run(w) == ("the list of cards ended: STOP is set: no write", 0)
    assert sent(w) == [get(1)]
    assert log(w)[-2:] == [f"GET {LIST}&limit=50&page=1 200", "run: the list of cards ended: STOP is set: no write"]


def test_stop_that_appears_between_two_writes_of_a_card_ends_the_run_and_the_next_run_sends_the_rest(w):
    """Sections 4.1 and 4.3. The item at which the run ended counts as not done, also when the run made its card.
    The next run finds the card by its first line, sends what is left and makes no second card."""
    record(w, item("GH-1", *upto("plan")))
    w.board.hook(f"POST {BASE}/issues", lambda request: runner_mod.STOP_FILE.write_text("stop\n"))
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: STOP is set; 1 items not done", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                      "run: 1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: STOP is set; "
                      "1 items not done"]
    runner_mod.STOP_FILE.unlink()
    w.board.hooks.clear()
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/plan")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]


def test_with_stop_set_and_the_clock_at_90_s_before_a_call_the_run_ends_for_stop(w):
    """Section 4.1. Before a call the client of the run looks for the STOP file first and reads the clock then. So
    with both, the run ends for STOP, which is no failure: the code is 0."""
    def both(request):
        runner_mod.STOP_FILE.write_text("stop\n")
        w.now = 1090.0

    w.board.issue("a note of a person")
    w.board.hook("GET .*page=1", both)
    assert run(w) == ("the list of cards ended: STOP is set: no write", 0)
    assert sent(w) == [get(1)]


# design 9.3, test 17


def test_a_clock_that_reaches_90_s_in_the_list_ends_the_run_with_no_further_page_and_no_write(w):
    """Sections 4.1 and 4.5. The client of the run reads the clock before each call. At 90 s after the start of
    the run it sends nothing, and the run ends with the code 1."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")))
    w.board.hook("GET .*page=1", lambda request: setattr(w, "now", 1090.0))
    assert run(w) == ("the list of cards ended: the limit of 90 s: no write", 1)
    assert sent(w) == [get(1)]
    assert log(w)[-2:] == [f"GET {LIST}&limit=50&page=1 200",
                           "run: the list of cards ended: the limit of 90 s: no write"]


def test_with_a_clock_at_89_9_s_before_a_call_the_call_goes_out(w):
    """Section 4.5. The limit counts from the start of the run, and a call that starts before it goes out."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")), item("GH-2"))
    w.board.hook("GET .*page=1", lambda request: setattr(w, "now", 1089.9))
    assert run(w) == ("2 items: 1 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/decide"), create("GH-2 Fix the price", body("GH-2")),
                       add(2, "stage/intake")]


@pytest.mark.parametrize("second", [
    pytest.param(True, id="the next item needs no call"), pytest.param(False, id="the next item needs its card")])
def test_a_clock_at_exactly_90_s_between_two_items_ends_the_run_at_the_next_item(w, second):
    """Section 4.5. The run reads the clock before each item too. At 90 s it starts no item, also one that needs
    no call, so the item counts as not done and the code is 1."""
    if second:
        made(w, item("GH-2", *upto("plan")))
    record(w, item("GH-1"), item("GH-2", *upto("plan")))
    number = 2 if second else 1
    w.board.hook(f"POST {BASE}/issues/{number}/labels", lambda request: setattr(w, "now", 1090.0))
    assert run(w) == ("2 items: 1 made, 0 changed, 0 as they were; ended at GH-2: the limit of 90 s; "
                      "1 items not done", 1)
    assert sent(w) == [get(1), *([get(2)] if second else []), create("GH-1 Fix the price", body("GH-1")),
                       add(number, "stage/intake")]


def test_a_clock_at_90_s_before_an_item_that_gets_no_card_ends_the_run_and_the_item_counts_as_not_done(w):
    """Section 4, step 10. For each item the run reads the clock first and computes the card then. At 90 s it
    starts no item, so an item that would get no card counts as not done. It is not failed, and the log has no
    failed line for it."""
    write(w, as_json(item("GH-1"), item("GH-2", title=None)))
    w.board.hook(f"POST {BASE}/issues/1/labels", lambda request: setattr(w, "now", 1090.0))
    said = "2 items: 1 made, 0 changed, 0 as they were; ended at GH-2: the limit of 90 s; 1 items not done"
    assert run(w) == (said, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                      f"POST {BASE}/issues/1/labels 200 for GH-1", f"run: {said}"]


def test_a_call_that_is_in_progress_when_the_clock_passes_90_s_is_not_ended(w):
    """Section 4.5. The clock is read before a call and not during it. A call that is in progress gets its answer,
    and the run counts it. The run then starts no further call."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")))
    w.board.hook(f"POST {BASE}/issues/1/labels", lambda request: setattr(w, "now", 1095.0))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/decide")] and names(w.board.issues[0]) == ["stage/decide"]
    w.now = 1000.0
    record(w, item("GH-1", *upto("decide")), item("GH-2"))
    w.board.hooks[:] = [(f"POST {BASE}/issues", lambda request: setattr(w, "now", 1095.0))]
    assert run(w) == ("2 items: 0 made, 0 changed, 1 as they were; ended at GH-2: the limit of 90 s; "
                      "1 items not done", 1)
    assert sent(w) == [get(1), get(2), create("GH-2 Fix the price", body("GH-2"))]
    assert log(w)[-2:] == [f"POST {BASE}/issues 201 for GH-2",
                           "run: 2 items: 0 made, 0 changed, 1 as they were; ended at GH-2: the limit of 90 s; "
                           "1 items not done"]
    assert cards(w)[1] == ("GH-2 Fix the price", body("GH-2"), "open", [])


# design 9.3, test 45, for the clock read from which the 90 s count


def test_the_90_s_of_a_run_count_from_its_first_clock_read_also_when_that_read_is_not_0(w):
    """Section 4.5. The clock is read once at the start of the run, and the 90 s count from that read. The clock of
    this test gives 1000 s until the log file of the run is there and 1090 s from then on. The run reads it at its
    start, before it opens its log, so the run is at its limit before the first call of the list and sends none. A
    count that started at a later read, such as one before the list, would let the calls go out."""
    def clock():
        return 1090.0 if (w.folder / "crew.log").exists() else 1000.0

    record(w, item("GH-1"))
    said = "the list of cards ended: the limit of 90 s: no write"
    assert w.crew.run(w.repo, w.config, clock=clock) == (said, 1)
    assert sent(w) == [] and log(w) == [f"run: {said}"]


# design 9.3, test 46, for the first clock read of a run and the read of the token file


def test_the_first_clock_read_of_a_run_comes_before_the_read_of_the_token_file(w, monkeypatch):
    """Section 4.5. The clock is read once at the start of a run, before the token file is read, and the 90 s count
    from that read. A stand-in at builtins.open, at io.open, through which pathlib opens a file, and at os.open
    does two things at each open of the token file: it keeps the count of the clock reads of the run up to then,
    and it moves the clock of the test on by 90 s. The run opens the token file one time, and at that open the
    clock was read one time. So the run is at its limit before the first call of the list and sends none. A count
    that started at a read after the read of the token file would let the calls go out. The test before this one
    passes on such a run."""
    reads, seen = [], []

    def clock():
        reads.append(w.now)
        return w.now

    def watch(real):
        def opened(file, *args, **kwargs):
            if not isinstance(file, int) and os.path.basename(os.fsdecode(file)) == "crew-board.token":
                seen.append(len(reads))
                w.now += 90.0
            return real(file, *args, **kwargs)
        return opened

    record(w, item("GH-1"))
    said = "the list of cards ended: the limit of 90 s: no write"
    with monkeypatch.context() as patch:
        for module in (builtins, io, os):
            patch.setattr(module, "open", watch(module.open))
        assert w.crew.run(w.repo, w.config, clock=clock) == (said, 1)
    assert seen == [1]
    assert sent(w) == [] and log(w) == [f"run: {said}"]


# design 9.3, test 18


def test_each_request_of_a_run_reaches_the_opener_with_the_time_limit_of_10_s(w):
    """Sections 4.1 and 4.5. The client of the run sets the time limit of each socket operation to 10 s, for the
    pages of the list and for each write. The setup tool keeps its 60 s."""
    made(w, item("GH-1", *upto("plan")))
    card = w.board.issues[0]
    card["title"] = "GH-1 a title of a person"
    card["labels"].append(w.board.named("needs/person"))
    record(w, item("GH-1", *upto("plan")), item("GH-2", *passed(*STAGES)))
    assert run(w) == ("2 items: 1 made, 1 changed, 0 as they were", 0)
    assert [(request["timeout"], request["authorization"]) for request in w.board.requests] == [
        (10, f"token {TOKEN}")] * 7
    assert sent(w) == [get(1), get(2), edit(1, title="GH-1 Fix the price"), drop(1, 13),
                       create("GH-2 Fix the price", body("GH-2")), add(2, "stage/smoke"), edit(2, state="closed")]


def late(request):
    raise TimeoutError("timed out")


def test_a_socket_operation_that_takes_longer_than_the_limit_at_the_list_fails_the_list(w):
    """Section 4.2. The opener raises TimeoutError for a socket operation that takes longer than the time limit.
    The client makes a call with no answer of it. At the list that is a failed list: the code is 1, and the log
    has the line of the call with a dash for the status."""
    record(w, item("GH-1"))
    w.board.hook("GET .*", late)
    said = f"the list of cards failed: GET /api/v1{LIST}&limit=50&page=1: {DOWN}: timed out: no write"
    assert run(w) == (said, 1)
    assert sent(w) == [get(1)] and log(w) == [f"GET {LIST}&limit=50&page=1 -", f"run: {said}"]


def test_a_socket_operation_that_takes_longer_than_the_limit_at_a_write_ends_the_run(w):
    """Section 4.2. At a call of an item, a call with no answer ends the run at that item. The server can be down,
    and each further call would wait for its limit."""
    record(w, item("GH-1"), item("GH-2"))
    w.board.hook("POST .*", late)
    said = (f"2 items: 0 made, 0 changed, 0 as they were; ended at GH-1: POST /api/v1{BASE}/issues: {DOWN}: "
            "timed out; 2 items not done")
    assert run(w) == (said, 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues - for GH-1", f"run: {said}"]


# design 9.3, test 19


def down(request):
    raise OSError("the board is down")


def test_a_call_with_no_answer_at_the_list_costs_one_call(w):
    """Section 4.2. A call with no answer at the list is a failed list. The run does not send the call again."""
    record(w, item("GH-1"))
    w.board.hook("GET .*", down)
    said = f"the list of cards failed: GET /api/v1{LIST}&limit=50&page=1: {DOWN}: the board is down: no write"
    assert run(w) == (said, 1)
    assert sent(w) == [get(1)] and log(w) == [f"GET {LIST}&limit=50&page=1 -", f"run: {said}"]


def test_a_401_at_the_list_ends_the_run(w):
    """Section 4.2. The server answers 401 to a token that it does not know. At the list that is a failed list,
    with the text of the client's error."""
    record(w, item("GH-1"))
    w.board.tokens.clear()
    said = f"the list of cards failed: GET {LIST} page 1: not status 200 with a list (status 401): no write"
    assert run(w) == (said, 1)
    assert sent(w) == [get(1)] and log(w) == [f"GET {LIST}&limit=50&page=1 401", f"run: {said}"]


def test_a_401_at_a_write_of_the_first_of_three_items_ends_the_run(w):
    """Section 4.2. A token that the server does not know fails each call, so the run ends at the first 401. The
    item at which it ended counts as not done and not as failed, and the two other items get no call."""
    record(w, item("GH-1"), item("GH-2"), item("GH-3"))
    w.board.give(f"POST {BASE}/issues", 401)
    said = ("3 items: 0 made, 0 changed, 0 as they were; ended at GH-1: the server refused the token (status 401); "
            "3 items not done")
    assert run(w) == (said, 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 401 for GH-1", f"run: {said}"]


@pytest.mark.parametrize("path, calls", [
    pytest.param(f"{BASE}/issues", [], id="at the create call"),
    pytest.param(f"{BASE}/issues/1/labels", [add(1, "stage/intake")], id="at the label call after a create"),
])
def test_a_call_with_no_answer_at_a_write_of_the_first_of_three_items_ends_the_run(w, path, calls):
    """Section 4.2. The run ends at the item of the call. That item counts as not done and not as failed, also
    when the run made its card, so the counts add up to the count of the items and the log has no failed line."""
    record(w, item("GH-1"), item("GH-2"), item("GH-3"))
    w.board.hook(f"POST {path}", down)
    said = (f"3 items: 0 made, 0 changed, 0 as they were; ended at GH-1: POST /api/v1{path}: {DOWN}: "
            "the board is down; 3 items not done")
    assert run(w) == (said, 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), *calls]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200",
                      *([f"POST {BASE}/issues 201 for GH-1"] if calls else []), f"POST {path} - for GH-1",
                      f"run: {said}"]


@pytest.mark.parametrize("status", [404, 500])
def test_a_404_and_a_500_for_one_card_fail_that_item_only(w, status):
    """Section 4.2. Each answer that is not the wanted status, but for 401, fails the item of the call and no
    other item. A failed item counts as failed only, also when the run made its card."""
    record(w, item("GH-1"), item("GH-2"), item("GH-3"))
    w.board.give(f"POST {BASE}/issues/1/labels", status)
    said = (f"3 items: 2 made, 0 changed, 0 as they were, 1 failed: GH-1 (POST {BASE}/issues/1/labels: "
            f"status {status})")
    assert run(w) == (said, 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/intake"),
                       create("GH-2 Fix the price", body("GH-2")), add(2, "stage/intake"),
                       create("GH-3 Fix the price", body("GH-3")), add(3, "stage/intake")]
    assert log(w)[1:4] == [f"POST {BASE}/issues 201 for GH-1", f"POST {BASE}/issues/1/labels {status} for GH-1",
                           f"failed for GH-1: POST {BASE}/issues/1/labels: status {status}"]


# design 9.3, test 45, for a 401 at a later call of an item


def test_a_401_at_the_label_post_after_a_create_that_passed_ends_the_run_and_the_item_counts_as_not_done(w):
    """Section 4.2. The status 401 ends the run at each call of an item, and not at the create call alone. The item
    at which the run ended counts as not done and not as failed, also when the run made its card: the log has no
    failed line for it, and the two other items get no call."""
    record(w, item("GH-1"), item("GH-2"), item("GH-3"))
    w.board.give(f"POST {BASE}/issues/1/labels", 401)
    said = ("3 items: 0 made, 0 changed, 0 as they were; ended at GH-1: the server refused the token (status 401); "
            "3 items not done")
    assert run(w) == (said, 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/intake")]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                      f"POST {BASE}/issues/1/labels 401 for GH-1", f"run: {said}"]


# design 9.3, test 20


def test_a_409_on_a_body_edit_fails_the_item_and_the_next_run_repairs_it(w):
    """Section 5, step 3. A body edit carries the version of the card that the run read. A 409 says that the card
    changed since the read, so the item fails for this run, and the next run reads the card again."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("plan"), pr_url=PULL))
    text = body("GH-1", f"GitHub pull request: {PULL}")

    def person(request):
        w.board.issues[0].update(body=body("GH-1") + "\na note of a person", content_version=1)

    w.board.hook(f"PATCH {BASE}/issues/1", person)
    assert run(w) == (f"1 items: 0 made, 0 changed, 0 as they were, 1 failed: GH-1 (PATCH {BASE}/issues/1: "
                      "status 409)", 1)
    assert sent(w) == [get(1), get(2), edit(1, body=text, content_version=0)]
    w.board.hooks.clear()
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, body=text, content_version=1)]
    assert (w.board.issues[0]["body"], w.board.issues[0]["content_version"]) == (text, 2)


# design 9.3, test 21


@pytest.mark.parametrize("answer, what", [
    pytest.param(lambda row: "a text", f"the answer to POST {BASE}/issues is no object", id="a text"),
    pytest.param(lambda row: without(row, "number"), f"the answer to POST {BASE}/issues has no usable number",
                 id="no number"),
    pytest.param(lambda row: without(row, "title"), f"the answer to POST {BASE}/issues has no usable title",
                 id="no title"),
    pytest.param(lambda row: row | {"body": 7}, f"the answer to POST {BASE}/issues has no usable body",
                 id="a body that is 7"),
    pytest.param(lambda row: row | {"state": ""}, f"the answer to POST {BASE}/issues has no usable state",
                 id="an empty state"),
    pytest.param(lambda row: without(row, "content_version"),
                 f"the answer to POST {BASE}/issues has no usable content_version", id="no version"),
    pytest.param(lambda row: row | {"labels": {}}, f"the answer to POST {BASE}/issues has no usable labels",
                 id="labels, no list"),
    pytest.param(lambda row: row | {"number": "1"}, f"the answer to POST {BASE}/issues has no usable number",
                 id="a number that is a text"),
    pytest.param(lambda row: row | {"title": 7}, f"the answer to POST {BASE}/issues has no usable title",
                 id="a title that is 7"),
    pytest.param(lambda row: row | {"content_version": "0"},
                 f"the answer to POST {BASE}/issues has no usable content_version", id="a version that is a text"),
])
def test_an_answer_to_a_create_call_that_is_not_in_the_form_fails_the_item(w, answer, what):
    """Section 4.2. The steps after a create call go on with its answer, so the answer is checked as a row of the
    list is, in each field. The item fails before a further call. The card is there, so the next run finds it and
    makes no second one."""
    record(w, item("GH-1"), item("GH-2"))
    w.board.change(f"POST {BASE}/issues", lambda row: answer(row) if row["number"] == 1 else row)
    assert run(w) == (f"2 items: 1 made, 0 changed, 0 as they were, 1 failed: GH-1 ({what})", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")),
                       create("GH-2 Fix the price", body("GH-2")), add(2, "stage/intake")]
    assert log(w)[1:3] == [f"POST {BASE}/issues 201 for GH-1", f"failed for GH-1: {what}"]
    w.board.changes.clear()
    assert run(w) == ("2 items: 0 made, 1 changed, 1 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/intake")] and len(w.board.issues) == 2


@pytest.mark.parametrize("answer, what", [
    pytest.param(lambda rows: {"labels": rows}, f"the answer to POST {BASE}/issues/1/labels is no list",
                 id="no list"),
    pytest.param(lambda rows: [without(rows[0], "id"), *rows[1:]],
                 f"the answer to POST {BASE}/issues/1/labels has no usable labels", id="an entry with no id"),
    pytest.param(lambda rows: [*rows[:-1], "stage/decide"],
                 f"the answer to POST {BASE}/issues/1/labels has no usable labels", id="an entry that is a text"),
    pytest.param(lambda rows: [rows[0] | {"name": 7}, *rows[1:]],
                 f"the answer to POST {BASE}/issues/1/labels has no usable labels", id="an entry whose name is 7"),
    pytest.param(lambda rows: [rows[0] | {"id": "13"}, *rows[1:]],
                 f"the answer to POST {BASE}/issues/1/labels has no usable labels", id="an entry whose id is a text"),
])
def test_an_answer_to_a_label_call_that_is_not_in_the_form_fails_the_item_before_a_delete(w, answer, what):
    """Section 4.2. After a label POST the labels of the card are those of the answer, and the DELETE step reads
    their ids. So an answer that is no list of labels fails the item before a DELETE."""
    made(w, item("GH-1", *upto("plan"), ("plan", "failed")))
    record(w, item("GH-1", *upto("decide")), item("GH-2"))
    w.board.change(f"POST {BASE}/issues/1/labels", answer)
    assert run(w) == (f"2 items: 1 made, 0 changed, 0 as they were, 1 failed: GH-1 ({what})", 1)
    assert sent(w) == [get(1), get(2), add(1, "stage/decide"), create("GH-2 Fix the price", body("GH-2")),
                       add(2, "stage/intake")]
    w.board.changes.clear()
    assert run(w) == ("2 items: 0 made, 1 changed, 1 as they were", 0)
    assert sent(w) == [get(1), get(2), drop(1, 13)] and len(w.board.issues) == 2


# design 9.3, test 22


def test_the_run_line_counts_the_cards_that_the_run_made_and_changed_and_those_that_were_as_they_are(w):
    """Section 4.3. The line has the count of the items and then the three counts. A run with no failed item and
    no early end has the code 0."""
    made(w, item("GH-1", *upto("plan")), item("GH-2", *upto("plan")))
    record(w, item("GH-1", *upto("plan")), item("GH-2", *upto("decide")), item("GH-3"))
    assert run(w) == ("3 items: 1 made, 1 changed, 1 as they were", 0)
    assert run(w) == ("3 items: 0 made, 0 changed, 3 as they were", 0)


def test_the_run_line_names_a_failed_item_with_what_failed(w):
    """Section 4.3. A refused call is named by its method, its path and its status. A failed item gives the code
    1."""
    record(w, item("GH-1"))
    w.board.give(f"POST {BASE}/issues", 403)
    assert run(w) == (f"1 items: 0 made, 0 changed, 0 as they were, 1 failed: GH-1 (POST {BASE}/issues: status 403)",
                      1)


def test_the_run_line_names_the_first_three_failed_items_and_the_count_of_the_rest(w):
    """Section 4.3. The line names three failed items at most, the first three in the order of the record, which
    is here not the order of the ids. The log names each one."""
    made(w, item("GH-0"))
    record(w, item("GH-0"), *(item(f"GH-{number}") for number in (5, 1, 4, 2, 3)))
    w.board.give(f"POST {BASE}/issues", 403)
    what = f"POST {BASE}/issues: status 403"
    assert run(w) == (f"6 items: 0 made, 0 changed, 1 as they were, 5 failed: GH-5 ({what}), GH-1 ({what}), "
                      f"GH-4 ({what}) and 2 more", 1)
    assert [line for line in log(w) if line.startswith("failed for ")] == [
        f"failed for GH-{number}: {what}" for number in (5, 1, 4, 2, 3)]


def test_three_failed_items_and_three_open_cards_with_no_item_are_each_named_with_no_count_of_the_rest(w):
    """Section 4.3. The line names three failed items and three open cards with no item at most. With exactly
    three of each it names each one, and it has no count of the rest."""
    for number in range(3):
        w.board.issue(f"a card {number}", labels=("stage/plan",))
    record(w, item("GH-1"), item("GH-2"), item("GH-3"))
    w.board.give(f"POST {BASE}/issues", 403)
    what = f"POST {BASE}/issues: status 403"
    assert run(w) == (f"3 items: 0 made, 0 changed, 0 as they were, 3 failed: GH-1 ({what}), GH-2 ({what}), "
                      f"GH-3 ({what}); open cards with no item: #1, #2, #3", 1)


def test_an_item_whose_create_passed_and_whose_label_call_failed_counts_as_failed_only(w):
    """Section 4.3. A failed item counts as failed only, also when the run created its card."""
    record(w, item("GH-1"))
    w.board.give(f"POST {BASE}/issues/1/labels", 500)
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were, 1 failed: "
                      f"GH-1 (POST {BASE}/issues/1/labels: status 500)", 1)
    assert len(w.board.issues) == 1


def test_an_early_end_counts_the_item_at_which_the_run_ended_as_not_done(w):
    """Section 4.3. The count of the items that are not done holds the item at which the run ended and each item
    after it, so the five counts add up to the count of the items."""
    record(w, item("GH-1"), item("GH-2"), item("GH-3"))
    give(w, create("GH-2 Fix the price", body("GH-2")), 401)
    assert run(w) == ("3 items: 1 made, 0 changed, 0 as they were; ended at GH-2: the server refused the token "
                      "(status 401); 2 items not done", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/intake"),
                       create("GH-2 Fix the price", body("GH-2"))]


def test_stop_before_the_one_write_of_the_one_item_of_a_record_gives_the_early_end_and_the_code_0(w):
    """Section 4.3. STOP is no failure: a run with no failed item that ended for STOP has the code 0."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")))
    w.board.hook("GET .*page=2", lambda request: runner_mod.STOP_FILE.write_text("stop\n"))
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: STOP is set; 1 items not done", 0)
    assert sent(w) == [get(1), get(2)]


def test_stop_after_a_failed_item_gives_the_code_1_and_the_parts_of_the_line_in_their_order(w):
    """Section 4.3. A failed item gives the code 1, also when the run then ended for STOP. The parts of the line
    come in one order: the failed items, the early end, the open cards with no item."""
    w.board.issue("a card of no item", labels=("stage/plan",))
    record(w, item("GH-1"), item("GH-2"))
    w.board.give(f"POST {BASE}/issues", 403)
    w.board.hook(f"POST {BASE}/issues", lambda request: runner_mod.STOP_FILE.write_text("stop\n"))
    assert run(w) == (f"2 items: 0 made, 0 changed, 0 as they were, 1 failed: GH-1 (POST {BASE}/issues: status 403)"
                      "; ended at GH-2: STOP is set; 1 items not done; open cards with no item: #1", 1)
    assert sent(w) == [get(1), get(2), create("GH-1 Fix the price", body("GH-1"))]


def test_a_record_with_no_item_and_a_failed_list_gives_the_code_1(w):
    """Section 4.3. A failed list has the code 1, also when the record has no item to write."""
    w.board.give("GET .*", 500)
    assert run(w) == (f"the list of cards failed: GET {LIST} page 1: not status 200 with a list (status 500): "
                      "no write", 1)
    assert sent(w) == [get(1)]


# design 9.3, test 23


def test_the_log_has_one_line_for_each_call_one_for_each_failed_item_and_the_run_line(w):
    """Section 4.4. A call of the list has its method, its path with the query and its status. A call of an item
    has the item after that. A failed item has a line when it fails, and the run has its line at the end. The file
    is UTF-8, so the name of an item with a letter that is not ASCII comes back as it is."""
    made(w, item("GH-1", *upto("plan"), ("plan", "failed")))
    (w.folder / "crew.log").write_bytes(b"")
    record(w, item("GH-1", *passed(*STAGES), title="Fix the tax", pr_url=PULL), item("GH-2"), item("GH-\u00e9"))
    w.board.give(f"POST {BASE}/issues", 403)
    said = (f"3 items: 0 made, 1 changed, 0 as they were, 2 failed: GH-2 (POST {BASE}/issues: status 403), "
            "GH-\u00e9 (the item id is not of the form that the runner takes)")
    assert run(w) == (said, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"GET {LIST}&limit=50&page=2 200",
                      f"PATCH {BASE}/issues/1 201 for GH-1", f"PATCH {BASE}/issues/1 201 for GH-1",
                      f"POST {BASE}/issues/1/labels 200 for GH-1", f"DELETE {BASE}/issues/1/labels/13 204 for GH-1",
                      f"PATCH {BASE}/issues/1 201 for GH-1", f"POST {BASE}/issues 403 for GH-2",
                      f"failed for GH-2: POST {BASE}/issues: status 403",
                      "failed for GH-\u00e9: the item id is not of the form that the runner takes", f"run: {said}"]


def test_the_line_of_a_call_is_in_the_log_before_the_next_call_starts(w):
    """Section 4.4. Each line is written and flushed when its event ends, so a run that the shift kills leaves the
    lines of its calls. A hook of the fake reads the file while a call is in progress."""
    seen = []
    w.board.hook(".*", lambda request: seen.append(log(w)))
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    lines = [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
             f"POST {BASE}/issues/1/labels 200 for GH-1"]
    assert seen == [[], lines[:1], lines[:2]]
    assert log(w) == [*lines, "run: 1 items: 1 made, 0 changed, 0 as they were"]


def test_the_time_of_each_line_of_the_log_is_utc_to_the_second_and_lies_between_two_clock_reads_of_the_test(w):
    """Section 4.4. The time of a line is UTC with seconds, in the form of the shift log. The test shows this of
    each line: the time parses with the offset +00:00 and with no part of a second, and read as UTC it lies between
    a clock read before the run and one after it, each cut to the second as the time of a line is. It does not
    show that a line has the time of its own write, and on a machine whose local time is UTC it does not tell UTC
    from local time. The log here has a line of each of the four kinds. This test reads the clock of the system,
    because the program reads no other clock for its log."""
    record(w, item("GH-1"), item("GH 2"))
    said = ("2 items: 1 made, 0 changed, 0 as they were, 1 failed: "
            "GH 2 (the item id is not of the form that the runner takes)")
    before = datetime.now(timezone.utc).replace(microsecond=0)
    assert run(w) == (said, 1)
    after = datetime.now(timezone.utc).replace(microsecond=0)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                      f"POST {BASE}/issues/1/labels 200 for GH-1",
                      "failed for GH 2: the item id is not of the form that the runner takes", f"run: {said}"]
    stamps = [line.split(" ", 1)[0] for line in (w.folder / "crew.log").read_text(encoding="utf-8").splitlines()]
    times = [datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S+00:00").replace(tzinfo=timezone.utc) for stamp in stamps]
    assert len(times) == 5 and all(before <= at <= after for at in times)


# design 9.3, test 46, for an interrupt at a write call


def test_an_interrupt_at_a_write_call_comes_out_of_the_run_with_no_line_for_that_call_and_no_run_line(w):
    """Section 4.4. An interrupt is no Exception, so the run does not catch it: it comes out of the run as it is.
    The call in progress gets no line and the run writes no run line, so the log holds the line of the earlier
    call and no other line. Both leases are free after it. A hook of the fake raises the interrupt at the create
    call, as a person's interrupt key does while a call waits for its answer."""
    def interrupt(request):
        raise KeyboardInterrupt

    record(w, item("GH-1"))
    w.board.hook(f"POST {BASE}/issues", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(w)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200"] and free(w)


# design section 4.4, for a character of the log that UTF-8 cannot hold: no entry of section 9 holds it. The name of
# the checkout folder is in a line by the sentence "But for the mask, `repo.name` goes into a line as it is"


def test_a_checkout_folder_whose_name_utf8_cannot_hold_has_a_question_mark_for_that_character_in_the_log(w):
    """Section 4.4. The log is opened with errors="replace", so a line with a character that UTF-8 cannot hold is
    written with a question mark for it. Without this a run on such a folder would fail at its first line. The
    name of the checkout folder is in each line. The design text says: "But for the mask, `repo.name` goes into a
    line as it is, as in the shift log". So the name does not go through the rule of a part of a line, and the two
    spaces in this name stay."""
    odd = w.repo.with_name("check\udc80  out")
    try:
        (odd / ".git").mkdir(parents=True)
    except OSError:
        pytest.skip("this system cannot make a folder with such a name")
    assert w.crew.run(odd, w.config, clock=lambda: w.now) == ("0 items: 0 made, 0 changed, 0 as they were", 0)
    assert log(w, "check?  out") == [f"GET {LIST}&limit=50&page=1 200",
                                     "run: 0 items: 0 made, 0 changed, 0 as they were"]


# design 9.3, test 24


def test_a_reason_of_a_call_with_no_answer_that_holds_the_token_or_its_basic_pair_comes_back_masked(w):
    """Section 4.3. The reason of a call with no answer can hold text that the server sent. Each part of a line
    that is not fixed text has the token and its Basic pair replaced, so the line and the log hold neither."""
    def echo(request):
        raise OSError(f"the server sent {TOKEN} and {BASIC}")

    record(w, item("GH-1"))
    w.board.hook("GET .*", echo)
    said = f"the list of cards failed: GET /api/v1{LIST}&limit=50&page=1: {DOWN}: the server sent *** and ***: no write"
    assert run(w) == (said, 1)
    w.board.hooks[:] = [(f"POST {BASE}/issues", echo)]
    ended = (f"1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: POST /api/v1{BASE}/issues: {DOWN}: "
             "the server sent *** and ***; 1 items not done")
    assert run(w) == (ended, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 -", f"run: {said}", f"GET {LIST}&limit=50&page=1 200",
                      f"POST {BASE}/issues - for GH-1", f"run: {ended}"]
    assert no_secret(w, said, ended)


def test_an_item_that_has_the_token_or_its_basic_pair_as_its_id_is_named_with_the_mask(w):
    """Sections 4.3 and 12. The name of an item goes through the mask, so no line holds a token that the run
    record holds. The mask is for the lines of the program: the card of such an item holds what the record
    holds."""
    write(w, as_json(item(TOKEN), item(BASIC)))
    w.board.give(f"POST {BASE}/issues", 403)
    said = (f"2 items: 0 made, 0 changed, 0 as they were, 2 failed: *** (POST {BASE}/issues: status 403), "
            "*** (the item id is not of the form that the runner takes)")
    assert run(w) == (said, 1)
    assert sent(w) == [get(1), create(f"{TOKEN} Fix the price", body(TOKEN))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 403 for ***",
                      f"failed for ***: POST {BASE}/issues: status 403",
                      "failed for ***: the item id is not of the form that the runner takes", f"run: {said}"]
    assert no_secret(w, said)


@pytest.mark.parametrize("text, said", [
    pytest.param(as_json(version=f"{TOKEN} {BASIC} {TOKEN} {BASIC}"),
                 "ValueError: lifecycle.json version '*** *** *** ***' is not 1",
                 id="the text of the error of the loader, with each secret two times"),
    pytest.param(as_json(item(TOKEN), item(TOKEN)), "two items have the id ***", id="two items with one id"),
])
def test_a_record_that_cannot_be_read_and_holds_the_token_gives_a_line_with_the_mask(w, text, said):
    """Section 4.3. The text of an error of the loader can hold a value of the record, and so can the id of two
    items. Both go through the mask, which replaces each occurrence."""
    write(w, text)
    assert run(w) == (f"the run record cannot be read: {said}: no call", 1)
    assert log(w) == [f"run: the run record cannot be read: {said}: no call"] and no_secret(w)


def test_after_runs_with_each_kind_of_failure_the_log_and_the_lines_hold_no_token_and_no_basic_pair(w):
    """Section 4.3. No line holds a header or the body of an answer, so no kind of failure puts the token or its
    Basic pair into the log or into a returned line."""
    def broken(request):
        raise RuntimeError(f"an error with {TOKEN} and {BASIC} in its text")

    record(w, item("GH-1"), item("GH-2"))
    lines = []
    w.board.tokens.clear()
    lines.append(run(w))
    w.board.tokens.append(TOKEN)
    for pattern, status in ((f"POST {BASE}/issues", 403), (f"POST {BASE}/issues", 401), ("GET .*", 500)):
        w.board.given[:] = [(pattern, status, None)]
        lines.append(run(w))
    w.board.given.clear()
    w.board.hook(f"POST {BASE}/issues", broken)
    lines.append(run(w))
    w.board.hooks.clear()
    lines.append(run(w))
    assert [code for _, code in lines] == [1, 1, 1, 1, 1, 0] and lines[4] == ("the run failed: RuntimeError", 1)
    assert lines[5] == ("2 items: 2 made, 0 changed, 0 as they were", 0)
    assert no_secret(w, *(said for said, _ in lines))
    assert {request["authorization"] for request in w.board.requests} == {f"token {TOKEN}"}


def test_a_repository_name_that_equals_the_token_has_the_mask_in_the_path_of_each_line_of_the_log(w, monkeypatch):
    """Sections 4.3 and 4.4. The path of a call does not go through the rule of a part of a line, and the config
    takes 40 hex characters as a repository name. Each whole line of the log goes through the mask before it is
    written, so the path has *** for the token in the line of a call of the list, of a call of an item and of a
    call with no answer. The requests themselves go to the path with the name."""
    def down_at_the_second(request):
        if request["body"]["title"].startswith("GH-2"):
            raise OSError("the board is down")

    base, masked = f"/repos/ontofactory/{TOKEN}", "/repos/ontofactory/***"
    w.board = FakeBoard(TOKEN, TOKEN)
    monkeypatch.setattr(gitea, "_OPEN", w.board)
    w.config = from_dict({"crew": {"repository": TOKEN}, "engine": {"cell": True}})
    w.board.give(f"POST {base}/issues/1/labels", 403)
    w.board.hook(f"POST {base}/issues", down_at_the_second)
    record(w, item("GH-1"), item("GH-2"))
    said = (f"2 items: 0 made, 0 changed, 0 as they were, 1 failed: GH-1 (POST {masked}/issues/1/labels: status 403)"
            f"; ended at GH-2: POST /api/v1{masked}/issues: {DOWN}: the board is down; 1 items not done")
    assert run(w) == (said, 1)
    assert sent(w) == [("GET", f"{base}/issues?state=all&type=issues&limit=50&page=1", None),
                       ("POST", f"{base}/issues", {"title": "GH-1 Fix the price", "body": body("GH-1")}),
                       ("POST", f"{base}/issues/1/labels", {"labels": ["stage/intake"]}),
                       ("POST", f"{base}/issues", {"title": "GH-2 Fix the price", "body": body("GH-2")})]
    assert log(w) == [f"GET {masked}/issues?state=all&type=issues&limit=50&page=1 200",
                      f"POST {masked}/issues 201 for GH-1", f"POST {masked}/issues/1/labels 403 for GH-1",
                      f"failed for GH-1: POST {masked}/issues/1/labels: status 403",
                      f"POST {masked}/issues - for GH-2", f"run: {said}"]
    assert no_secret(w, said) and w.board.unknown == []


@pytest.mark.parametrize("name, masked", [
    pytest.param(f"{TOKEN}-{TOKEN}", "***-***", id="the token two times"),
    pytest.param(f"checkout-{BASIC}", "checkout-***", id="the Basic pair"),
])
def test_a_checkout_folder_whose_name_holds_the_token_has_the_mask_for_it_in_each_line_of_the_log(w, name, masked):
    """Section 4.4. The name of the checkout folder is in each line of the log, and it does not go through the rule
    of a part of a line. Each whole line goes through the mask before it is written, so each occurrence of the
    token and of its Basic pair in that name is ***, in a line of each of the four kinds."""
    w.repo = w.repo.with_name(name)
    (w.repo / ".git").mkdir(parents=True)
    record(w, item("GH-1"), item("GH 2"))
    said = ("2 items: 1 made, 0 changed, 0 as they were, 1 failed: "
            "GH 2 (the item id is not of the form that the runner takes)")
    assert run(w) == (said, 1)
    assert log(w, masked) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                              f"POST {BASE}/issues/1/labels 200 for GH-1",
                              "failed for GH 2: the item id is not of the form that the runner takes", f"run: {said}"]
    assert no_secret(w)


# design 9.3, test 45, for a token that crosses the cut of a part of a line


def test_a_token_that_crosses_the_cut_of_the_name_of_an_item_is_masked_whole(w):
    """Section 4.3. The function masks a part of a line before it cuts it. The token starts at character 71 of this
    id, so a cut to 80 characters before the mask would leave the first 10 characters of the token in each line
    that names the item. Each such line has the 70 characters before the token and then the mask."""
    name = "a" * 70 + "***"
    record(w, item("a" * 70 + TOKEN))
    w.board.give(f"POST {BASE}/issues", 403)
    said = f"1 items: 0 made, 0 changed, 0 as they were, 1 failed: {name} (POST {BASE}/issues: status 403)"
    assert run(w) == (said, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 403 for {name}",
                      f"failed for {name}: POST {BASE}/issues: status 403", f"run: {said}"]


# design 9.3, test 46, for a token that crosses the cut of the id in the line of two items with one id


def test_a_token_that_crosses_the_cut_of_the_id_in_the_line_of_two_items_with_one_id_is_masked_whole(w):
    """Sections 4, step 7, and 4.3. The id in the line of two items with one id goes through the rule of a part of
    a line, which masks before it cuts. The two items of this record share one id: 70 letters and then the token,
    so the token crosses the cut at 80 characters. A cut before the mask would leave the first 10 characters of
    the token in the line. The line has the 70 letters and then the mask, with no character of the token after
    them."""
    write(w, as_json(item("a" * 70 + TOKEN), item("a" * 70 + TOKEN)))
    said = f"the run record cannot be read: two items have the id {'a' * 70}***: no call"
    assert run(w) == (said, 1)
    assert sent(w) == [] and log(w) == [f"run: {said}"]


# design 9.3, test 25


def test_a_successful_run_changes_no_file_of_the_clone_and_makes_no_file_in_the_token_folder_but_its_log(w, tmp_path):
    """Section 4. A run writes one file, its log, and keeps no state file. Taking the shift lease can make the
    lease file of the shift, as each holder of that lease does."""
    record(w, item("GH-1", *upto("plan")), item("GH-2", *passed(*STAGES)))
    (w.repo / runner_mod.RECORD_FILE).with_name(runner_mod.LOG_FILE).write_bytes(b'{"item": "GH-1", "kind": "end"}\n')
    (w.repo / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    (w.repo / "ontofactory.toml").write_bytes(b'[crew]\nrepository = "widgets"\n')
    before = files(w.repo)
    assert run(w) == ("2 items: 2 made, 0 changed, 0 as they were", 0)
    assert files(w.repo) == before and sorted(before) == [
        ".git/HEAD", "factory-runs/attempts.jsonl", "factory-runs/lifecycle.json", "ontofactory.toml"]
    assert sorted(path.name for path in w.folder.iterdir()) == ["crew-board.token", "crew.log"]
    assert (w.folder / "crew-board.token").read_bytes() == f"{TOKEN}\n".encode()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["checkout", "gitea", "shift.lease"]
    assert sorted(path.name for path in w.repo.iterdir()) == [".git", "factory-runs", "ontofactory.toml"]


# design 9.3, test 45, for the factory log, which the program does not read


def test_with_an_end_line_as_the_last_line_of_the_item_in_the_factory_log_the_card_of_a_failed_stage_stays_open(
        w, monkeypatch):
    """Sections 3.5 and 11. The runner writes an end line after each run in which the last stage failed, so a card
    that such a line closed would be the card of an item that needs a person. The program does not read the
    factory log. Here the last line of the item in that log is an end line, and the card of the item, whose verify
    stage failed, is open and carries needs/person: the run sends no state edit. The run does not open that log
    either: a stand-in at builtins.open, at io.open, through which pathlib opens a file, and at os.open keeps each
    open of a file with the name of the factory log, and it keeps none."""
    opens = []

    def watch(real):
        def opened(file, *args, **kwargs):
            if not isinstance(file, int) and os.path.basename(os.fsdecode(file)) == runner_mod.LOG_FILE:
                opens.append(file)
            return real(file, *args, **kwargs)
        return opened

    record(w, item("GH-1", *upto("verify"), ("verify", "failed")))
    (w.repo / runner_mod.RECORD_FILE).with_name(runner_mod.LOG_FILE).write_bytes(
        b'{"item": "GH-1", "kind": "stage", "stage": "verify", "status": "failed"}\n'
        b'{"item": "GH-1", "kind": "end", "outcome": "stopped"}\n')
    with monkeypatch.context() as patch:
        for module in (builtins, io, os):
            patch.setattr(module, "open", watch(module.open))
        assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert opens == []
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/verify", "needs/person")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["needs/person", "stage/verify"])]


def test_a_run_passes_with_a_folder_at_the_path_of_the_factory_log(w, monkeypatch):
    """Section 4, step 7. The program does not read the factory log. A folder at the path of that log cannot be
    read as a file, and the run writes its card as it does with no log. The factory reads its log with
    attempts.read, which gives no line for a path that is no file, so a program that called it would give the same
    run line and the same calls. A stand-in at attempts.read keeps each call, and the run makes none. The test
    shows these two things and no more. A program that holds that function under a name of its own, or that looks
    first whether the path is a file, would pass here. For a log that is a file, the test before this one keeps
    each open of it."""
    reads = []
    monkeypatch.setattr(attempts, "read", lambda path: reads.append(path) or [])
    record(w, item("GH-1", *upto("plan")))
    (w.repo / runner_mod.RECORD_FILE).with_name(runner_mod.LOG_FILE).mkdir()
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/plan")]
    assert reads == []


# design 9.3, test 26


def test_the_command_prints_the_run_line_and_returns_the_code_of_the_run(w, command):
    """Sections 4 and 4.4. cli.cmd_crew prints the line that the run returned, to stdout, and the code of the run is
    the exit code of the command: 0 for a run with no failed item and 1 for a run with one. Nothing goes to stderr.
    A run that an operator starts by hand writes the same line to the log of the program."""
    record(w, item("GH-1", *upto("plan")))
    assert command() == (0, "1 items: 1 made, 0 changed, 0 as they were\n", "")
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/plan")]
    record(w, item("GH-1", *upto("decide")))
    w.board.give(f"POST {BASE}/issues/1/labels", 403)
    said = f"1 items: 0 made, 0 changed, 0 as they were, 1 failed: GH-1 (POST {BASE}/issues/1/labels: status 403)"
    assert command() == (1, said + "\n", "")
    assert sent(w) == [get(1), get(2), add(1, "stage/decide")]
    assert [line for line in log(w) if line.startswith("run: ")] == [
        "run: 1 items: 1 made, 0 changed, 0 as they were", f"run: {said}"]


# design 9.3, test 27 (tests/test_lifecycle_shift.py holds the figure of the shift)


def test_the_limit_of_a_call_is_10_s_and_the_limit_of_a_run_is_90_s(crew):
    """Section 4.5. The limit of a call is 10 s, for each socket operation and not for a whole call, and the limit
    of a run is 90 s. The shift ends the child at 120 s, and the test after this one compares the three."""
    assert (crew.CALL_LIMIT_S, crew.RUN_LIMIT_S) == (10, 90)


def test_the_limit_of_a_run_and_the_limit_of_a_call_are_together_less_than_the_limit_of_the_shift_for_its_child(crew):
    """Section 4.5. The shift kills the child at shift.CREW_LIMIT_S. The limit of a run and the limit of one socket
    operation of a call are together less than that. The limit of a call is for each socket operation and not for
    a whole call (section 12), so the test does not show when a run ends. The test reads the three names and no
    figure."""
    assert crew.RUN_LIMIT_S + crew.CALL_LIMIT_S < shift_mod.CREW_LIMIT_S


# design 9.3, test 46, for the default clock of a run


def test_the_default_clock_of_a_run_is_time_monotonic(crew):
    """Sections 4 and 4.5. cli.cmd_crew gives a run no clock, so a run from the command line has the default one,
    and its limit of 90 s counts on that clock. time.monotonic does not go back and does not jump when a person
    sets the clock of the system. A test through the command line ends long before 90 s, so it cannot show which
    clock the default is. This test reads the default of the parameter itself."""
    assert inspect.signature(crew.run).parameters["clock"].default is time.monotonic


# design 9.3, test 28


def test_an_error_that_no_rule_names_inside_the_work_of_an_item_ends_the_run_with_the_type_of_the_error(w):
    """Sections 4 and 4.1. The run line has the name of the type of the error and no text of it, because the
    program does not know what the text holds. The run sends no further call. The log has the run line, and the
    line of the call that the error came from: the call went out, so it has its line before the error goes on,
    with a dash for the status, as a call with no answer has it. The whole log is here, so no line has the text
    of the error."""
    def broken(request):
        raise RuntimeError("the text of this error")

    record(w, item("GH-1"), item("GH-2"))
    w.board.hook(f"POST {BASE}/issues", broken)
    assert run(w) == ("the run failed: RuntimeError", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues - for GH-1",
                      "run: the run failed: RuntimeError"] and free(w)


def test_a_checkout_busy_error_from_inside_the_work_is_no_taken_lease(w):
    """Section 4, step 6. Only the taking of the lease gives the line of a taken lease. A CheckoutBusy that comes
    from inside the work is an error that no rule names. The client turns each OSError of the opener into a call
    with no answer, and CheckoutBusy is one, so this test raises it from the clock of the run, which the run reads
    before the call after the create call."""
    def clock():
        if w.board.issues:
            raise CheckoutBusy("another writer holds the checkout lease")
        return w.now

    record(w, item("GH-1"))
    assert w.crew.run(w.repo, w.config, clock=clock) == ("the run failed: CheckoutBusy", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 201 for GH-1",
                      "run: the run failed: CheckoutBusy"] and free(w)


def test_a_value_error_of_the_opener_inside_a_call_of_an_item_is_no_refusal_and_the_call_has_its_line_with_a_dash(w):
    """Sections 4.1 and 4.4. The client recorded the call before the opener raised, so the error is no refusal. It
    is an error that no rule names: the run line has the type ValueError, the call has its line with a dash for
    the status, and the run sends no further call. A refusal has no line of a call."""
    def broken(request):
        raise ValueError("the text of this error")

    record(w, item("GH-1"), item("GH-2"))
    w.board.hook(f"POST {BASE}/issues", broken)
    assert run(w) == ("the run failed: ValueError", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues - for GH-1",
                      "run: the run failed: ValueError"] and free(w)


# design 9.3, test 44


def test_an_item_name_of_more_than_80_characters_is_cut_to_80(w):
    """Section 4.3. The name of an item in a line is cut to 80 characters, so one long id does not fill the line."""
    long = "GH-" + "a" * 97
    record(w, item(long))
    w.board.give(f"POST {BASE}/issues", 403)
    said = f"1 items: 0 made, 0 changed, 0 as they were, 1 failed: {long[:80]} (POST {BASE}/issues: status 403)"
    assert run(w) == (said, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues 403 for {long[:80]}",
                      f"failed for {long[:80]}: POST {BASE}/issues: status 403", f"run: {said}"]
    assert sent(w) == [get(1), create(f"{long} Fix the price", body(long))]


def test_a_what_and_a_reason_of_more_than_200_characters_are_cut_to_200(w):
    """Section 4.3. Each part of a line that is not fixed text and is no item name is cut to 200 characters. The
    cut counts characters and not bytes: the letter of this text has two bytes in UTF-8."""
    def long(request):
        raise OSError("\u00e9" * 300)

    record(w, item("GH-1"))
    w.board.hook("GET .*", long)
    what = (f"GET /api/v1{LIST}&limit=50&page=1: {DOWN}: " + "\u00e9" * 300)[:200]
    assert len(what) == 200 and run(w) == (f"the list of cards failed: {what}: no write", 1)
    w.board.hooks[:] = [(f"POST {BASE}/issues", long)]
    reason = (f"POST /api/v1{BASE}/issues: {DOWN}: " + "\u00e9" * 300)[:200]
    assert len(reason) == 200 and run(w) == (
        f"1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: {reason}; 1 items not done", 1)


def test_a_reason_of_a_call_with_no_answer_that_holds_a_line_break_gives_one_line(w):
    """Section 4.3. Each run of white space in a part of a line is one space, so a line is one line that each
    stream can print."""
    def broken(request):
        raise OSError("a first line\r\n\tand a second\x00one ")

    record(w, item("GH-1"))
    w.board.hook(f"POST {BASE}/issues", broken)
    said = (f"1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: POST /api/v1{BASE}/issues: {DOWN}: "
            "a first line and a second one; 1 items not done")
    assert run(w) == (said, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"POST {BASE}/issues - for GH-1", f"run: {said}"]


def test_an_item_whose_id_is_empty_or_no_text_is_named_by_its_place_in_the_record(w):
    """Section 4.3. An item whose id is empty or no text is named `item <k>`, where k is its place in the record,
    from 1."""
    write(w, as_json(item(""), item("GH-2"), item(7), item(["GH-1"]), item(None)))
    what = "the item id is not of the form that the runner takes"
    said = (f"5 items: 1 made, 0 changed, 0 as they were, 4 failed: item 1 ({what}), item 3 ({what}), "
            f"item 4 ({what}) and 1 more")
    assert run(w) == (said, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"failed for item 1: {what}",
                      f"POST {BASE}/issues 201 for GH-2", f"POST {BASE}/issues/1/labels 200 for GH-2",
                      f"failed for item 3: {what}", f"failed for item 4: {what}", f"failed for item 5: {what}",
                      f"run: {said}"]


def test_an_id_with_a_lone_surrogate_fails_alone_and_is_named_with_a_question_mark(w):
    """Section 4.3. A character that UTF-8 cannot hold is a question mark in a line, so the line can be written
    and printed. The record holds the id as an escape."""
    text = as_json(item("GH-\ud800"), item("GH-2"))
    assert "GH-\\ud800" in text
    write(w, text)
    what = "the item id is not of the form that the runner takes"
    said = f"2 items: 1 made, 0 changed, 0 as they were, 1 failed: GH-? ({what})"
    assert run(w) == (said, 1)
    assert log(w) == [f"GET {LIST}&limit=50&page=1 200", f"failed for GH-?: {what}",
                      f"POST {BASE}/issues 201 for GH-2", f"POST {BASE}/issues/1/labels 200 for GH-2", f"run: {said}"]


# design section 4.3, for the order of the plain text and the cut: no entry of section 9 holds it


def test_a_run_of_white_space_in_a_part_of_a_line_is_one_space_before_the_cut(w):
    """Section 4.3. The function makes the text plain and then cuts it, so a long run of white space takes one
    character of the 80 of an item name and one of the 200 of a reason."""
    def spaced(request):
        raise OSError("a" + " " * 300 + "b" * 300)

    record(w, item("GH-1" + " " * 100 + "c" * 100))
    name = "GH-1 " + "c" * 75
    what = "the item id is not of the form that the runner takes"
    assert len(name) == 80 and run(w) == (f"1 items: 0 made, 0 changed, 0 as they were, 1 failed: {name} ({what})", 1)
    record(w, item("GH-1"))
    w.board.hook(f"POST {BASE}/issues", spaced)
    reason = (f"POST /api/v1{BASE}/issues: {DOWN}: a " + "b" * 300)[:200]
    assert len(reason) == 200 and run(w) == (
        f"1 items: 0 made, 0 changed, 0 as they were; ended at GH-1: {reason}; 1 items not done", 1)


# design section 4.3, for an id that is empty as a part of a line, by the sentence "So is an item whose id is empty
# after the function of the next paragraph, such as an id of white space only or of a NUL only."


@pytest.mark.parametrize("item_id", [
    pytest.param(" \t\r\n", id="only white space"), pytest.param("\x00", id="only a NUL")])
def test_an_item_whose_id_is_empty_as_a_part_of_a_line_is_named_by_its_place_in_the_record(w, item_id):
    """Section 4.3. The name of an item goes through the rule of a part of a line, and an id of white space only
    or of a NUL only is an empty text after it. The design text says of the name `item <k>`: "So is an item whose
    id is empty after the function of the next paragraph, such as an id of white space only or of a NUL only." So
    such an item is named by its place too, and each line names the item."""
    write(w, as_json(item("GH-1"), item(item_id)))
    what = "the item id is not of the form that the runner takes"
    said = f"2 items: 1 made, 0 changed, 0 as they were, 1 failed: item 2 ({what})"
    assert run(w) == (said, 1)
    assert log(w)[-2:] == [f"failed for item 2: {what}", f"run: {said}"]


# design 9.4, test 29, and the second sentence of test 32


def test_an_open_card_of_a_done_item_gets_each_edit_in_a_call_of_its_own_and_the_state_edit_to_closed_last(w):
    """Section 5. Each write is a call of its own. A body edit carries the body and the version of the card that
    the run read, and no other field. A title edit, a label call and a state edit carry no version. The state edit
    to closed is the last call, so the program edits an open card."""
    made(w, item("GH-1", *upto("ci"), ("ci", "failed")))
    w.board.issues[0].update(title="GH-1 a title of a person", content_version=3)
    record(w, item("GH-1", *passed(*STAGES), pr_url=PULL))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2),
                       edit(1, body=body("GH-1", f"GitHub pull request: {PULL}"), content_version=3),
                       edit(1, title="GH-1 Fix the price"), add(1, "stage/smoke"), drop(1, 13),
                       edit(1, state="closed")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1", f"GitHub pull request: {PULL}"), "closed",
                         ["stage/smoke"])]
    assert w.board.issues[0]["content_version"] == 4


# design 9.4, test 30


@pytest.mark.parametrize("person, call", [
    pytest.param({"title": "a title of a person"}, edit(1, title="GH-1 Fix the price"), id="the title"),
    pytest.param({"title": "GH-1 Fix the price "}, edit(1, title="GH-1 Fix the price"),
                 id="a space at the end of the title"),
    pytest.param({"body": body("GH-1") + "\na note of a person", "content_version": 1},
                 edit(1, body=body("GH-1"), content_version=1), id="the body"),
    pytest.param({"body": body("GH-1") + "\n", "content_version": 1},
                 edit(1, body=body("GH-1"), content_version=1), id="a line feed after the last line of the body"),
    pytest.param({"body": body("GH-1").replace("\n", "\r\n"), "content_version": 1},
                 edit(1, body=body("GH-1"), content_version=1), id="the body with the line ends of a browser"),
    pytest.param({"state": "closed"}, edit(1, state="open"), id="the state"),
    pytest.param({"labels": []}, add(1, "stage/plan"), id="a missing stage label"),
    pytest.param({"labels": ["stage/plan", "needs/person"]}, drop(1, 13), id="needs/person to take off"),
])
def test_one_field_of_a_card_that_differs_costs_one_call(w, person, call):
    """Section 5. The program writes what differs and nothing else. After the one call the card equals the
    computed card again, and the next run sends no write. The compare of a body is exact. So is the compare of a
    title: the server keeps the white space at the ends of a title that a person edits (section 3.1), and a title
    with a space at its end differs. A card is found by the first line of its body, also after a person left other
    line ends there, and also after a person gave it a title with no item id in it, so no second card is made."""
    made(w, item("GH-1", *upto("plan")))
    if "labels" in person:
        person = {"labels": [w.board.named(name) for name in person["labels"]]}
    w.board.issues[0].update(person)
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), call]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]
    assert run(w) == ("1 items: 0 made, 0 changed, 1 as they were", 0)
    assert sent(w) == [get(1), get(2)]


def test_a_card_of_a_done_item_that_a_person_opened_again_costs_one_state_edit(w):
    """Sections 5 and 12. The program writes the state that it computes, so a card that a person opened again is
    closed at the next run, with one call."""
    made(w, item("GH-1", *passed(*STAGES)))
    w.board.issues[0]["state"] = "open"
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, state="closed")]


# design 9.4, test 31


def test_an_item_with_each_stage_done_that_has_no_card_costs_a_create_a_label_call_and_a_state_call(w):
    """Section 5. The server makes each card open and with no label, so a done item gets its card, then its stage
    label, then the state edit to closed."""
    record(w, item("GH-1", *passed(*STAGES)))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/smoke"),
                       edit(1, state="closed")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "closed", ["stage/smoke"])]


def test_the_steps_after_a_create_call_use_the_number_the_version_the_labels_and_the_state_of_its_answer(w):
    """Section 5, step 1. The answer to a create call is the card, and the later steps go on with it as with a
    card of the list. Here the answer is a card of number 8 that is closed, has another body with the version 5,
    and carries the stage label and needs/person. So the run opens it, edits the body with that version, sends no
    label POST and takes needs/person off."""
    for number in range(7):
        w.board.issue(f"a note {number}")

    def other(row):
        w.board.issues[-1].update(state="closed", body=body("GH-1") + "\nanother line", content_version=5,
                                  labels=[w.board.named("stage/plan"), w.board.named("needs/person")])
        return w.board.row(w.board.issues[-1])

    w.board.change(f"POST {BASE}/issues", other)
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), create("GH-1 Fix the price", body("GH-1")), edit(8, state="open"),
                       edit(8, body=body("GH-1"), content_version=5), drop(8, 13)]
    assert cards(w)[7] == ("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])


# design 9.3, test 45, for the title of the answer to a create call


def test_a_create_answer_with_another_title_than_the_sent_one_costs_one_title_edit(w):
    """Section 5, steps 1 and 4. The steps after a create call go on with its answer as with a card of the list, and
    the title is a part of it. Here the board stores another title than the one that the create call sent, and it
    answers with that title: the run sends one title edit, after the create call and before the label call."""
    def other(row):
        w.board.issues[-1]["title"] = "GH-1 another title"
        return w.board.row(w.board.issues[-1])

    w.board.change(f"POST {BASE}/issues", other)
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), edit(1, title="GH-1 Fix the price"),
                       add(1, "stage/plan")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]


# design 9.3, test 46, for the state of the answer to a create call


def test_for_an_item_that_is_done_a_create_answer_that_is_a_closed_card_costs_no_state_edit(w):
    """Section 5, steps 1 and 6. The steps after a create call go on with its answer as with a card of the list, and
    the state is a part of it. Here the item is done, and the board answers the create call with a card that is
    closed and carries the stage label. The computed card is closed too, so the run sends no call after the create
    call. A run that took each card that it made as open would send a state edit to closed to a closed card."""
    def other(row):
        w.board.issues[-1].update(state="closed", labels=[w.board.named("stage/smoke")])
        return w.board.row(w.board.issues[-1])

    w.board.change(f"POST {BASE}/issues", other)
    record(w, item("GH-1", *passed(*STAGES)))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1"))]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "closed", ["stage/smoke"])]


# design 9.4, test 32


def test_a_closed_card_of_a_restarted_item_gets_the_state_edit_to_open_first_and_each_delete_by_the_lowest_id(w):
    """Section 5. The order of the calls of one card: the state edit to open, the body edit, the title edit, the
    label POST, then one DELETE for each label that the program does not want, the lowest id first. The two
    labels that a person made are not exclusive, and their ids are not in the order of their names."""
    w.board.label("stage/zeta")
    w.board.label("stage/alpha")
    made(w, item("GH-1", *passed(*STAGES)))
    card = w.board.issues[0]
    card.update(title="GH-1 a title of a person", body=body("GH-1") + "\na note of a person", content_version=3)
    card["labels"] += [w.board.named(name) for name in ("needs/person", "stage/zeta", "stage/alpha")]
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, state="open"), edit(1, body=body("GH-1"), content_version=3),
                       edit(1, title="GH-1 Fix the price"), add(1, "stage/plan"), drop(1, 13), drop(1, 14),
                       drop(1, 15)]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/plan"])]


def test_after_a_500_for_the_body_edit_of_a_closed_card_the_next_run_sends_the_rest_and_no_state_edit(w):
    """Section 5. The state edit to open comes first, so a later call that fails leaves the card of a restarted
    item open. The next run compares again and sends what is left: the body edit, the title edit and the label
    calls."""
    made(w, item("GH-1", *passed(*STAGES)))
    card = w.board.issues[0]
    card["title"] = "GH-1 a title of a person"
    card["labels"].append(w.board.named("needs/person"))
    record(w, item("GH-1", *upto("plan"), pr_url=PULL))
    text = body("GH-1", f"GitHub pull request: {PULL}")
    give(w, edit(1, body=text, content_version=0), 500)
    assert run(w) == (f"1 items: 0 made, 0 changed, 0 as they were, 1 failed: GH-1 (PATCH {BASE}/issues/1: "
                      "status 500)", 1)
    assert sent(w) == [get(1), get(2), edit(1, state="open"), edit(1, body=text, content_version=0)]
    w.board.given.clear()
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, body=text, content_version=0), edit(1, title="GH-1 Fix the price"),
                       add(1, "stage/plan"), drop(1, 13)]
    assert cards(w) == [("GH-1 Fix the price", text, "open", ["stage/plan"])]


def test_a_closed_card_of_a_done_item_whose_body_a_person_changed_costs_one_body_edit_and_no_state_edit(w):
    """Section 5. This is the one case in which the program edits a closed card: the item is done, so the card
    stays closed, and the body edit carries the version that the run read."""
    made(w, item("GH-1", *passed(*STAGES)))
    w.board.issues[0].update(body=body("GH-1") + "\na note of a person", content_version=4)
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, body=body("GH-1"), content_version=4)]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "closed", ["stage/smoke"])]


# design 9.3, test 45, for the title and the labels of a closed card of an item that is done


def test_a_closed_card_of_a_done_item_whose_title_and_labels_a_person_changed_costs_a_title_edit_and_label_calls(w):
    """Section 5. The item is done, so its card stays closed, and the program edits the title and the labels of
    the closed card as it edits its body. A person gave the card another title, took the stage label off and put
    needs/person on: the run sends one title edit, one label POST and one DELETE, and no state edit."""
    made(w, item("GH-1", *passed(*STAGES)))
    w.board.issues[0].update(title="GH-1 a title of a person", labels=[w.board.named("needs/person")])
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), edit(1, title="GH-1 Fix the price"), add(1, "stage/smoke"), drop(1, 13)]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "closed", ["stage/smoke"])]


# design 9.4, test 33


@pytest.mark.parametrize("place, status", [
    pytest.param(0, 200, id="a 200 for a state edit to open"), pytest.param(1, 200, id="a 200 for a body edit"),
    pytest.param(2, 200, id="a 200 for a title edit"), pytest.param(3, 201, id="a 201 for a label POST"),
    pytest.param(4, 200, id="a 200 for a label DELETE"), pytest.param(4, 404, id="a 404 for a label DELETE"),
])
def test_another_status_than_the_wanted_one_fails_the_item_at_that_call_and_the_next_item_gets_its_calls(
        w, place, status):
    """Section 5. Each call has one wanted status: 201 for an edit, 200 for a label POST and 204 for a label
    DELETE. Each other answer ends the work on the item, which gets no further call, and the run goes on."""
    made(w, item("GH-1", *passed(*STAGES)))
    card = w.board.issues[0]
    card.update(title="GH-1 a title of a person", body=body("GH-1") + "\na note of a person")
    card["labels"] += [w.board.named("needs/person"), w.board.label("stage/loose")]
    record(w, item("GH-1", *upto("plan")), item("GH-2"))
    calls = [edit(1, state="open"), edit(1, body=body("GH-1"), content_version=0),
             edit(1, title="GH-1 Fix the price"), add(1, "stage/plan"), drop(1, 13), drop(1, 14)]
    give(w, calls[place], status)
    method, path, _ = calls[place]
    assert run(w) == (f"2 items: 1 made, 0 changed, 0 as they were, 1 failed: GH-1 ({method} {path}: "
                      f"status {status})", 1)
    assert sent(w) == [get(1), get(2), *calls[:place + 1], create("GH-2 Fix the price", body("GH-2")),
                       add(2, "stage/intake")]


@pytest.mark.parametrize("place", [pytest.param(0, id="a create"), pytest.param(2, id="a state edit to closed")])
def test_a_200_for_a_create_call_and_for_a_state_edit_to_closed_fails_the_item(w, place):
    """Section 5. The wanted status of a create call and of a state edit is 201. A 200 fails the item: after a
    create call with another status the run has no card to go on with."""
    record(w, item("GH-1", *passed(*STAGES)), item("GH-2"))
    calls = [create("GH-1 Fix the price", body("GH-1")), add(1, "stage/smoke"), edit(1, state="closed")]
    give(w, calls[place], 200)
    method, path, _ = calls[place]
    second = 2 if place else 1  # a create call that the board answered with a given status made no card
    assert run(w) == (f"2 items: 1 made, 0 changed, 0 as they were, 1 failed: GH-1 ({method} {path}: status 200)",
                      1)
    assert sent(w) == [get(1), *calls[:place + 1], create("GH-2 Fix the price", body("GH-2")),
                       add(second, "stage/intake")]


# design 9.4, test 34


def test_with_exclusive_stage_labels_a_move_to_the_next_stage_costs_one_post_and_no_delete(w):
    """Section 5. The POST of the new stage label takes the old one off, and the program reads the answer, so a
    move of the stage label alone costs one call."""
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/decide")] and names(w.board.issues[0]) == ["stage/decide"]


def test_with_stage_labels_that_are_not_exclusive_a_move_costs_one_post_and_one_delete(w):
    """Section 5. With labels that a person made without the exclusive mark the server takes nothing off, so the
    program takes the old stage label off itself. The card has one stage label at the end."""
    for label in w.board.labels:
        label["exclusive"] = False
    made(w, item("GH-1", *upto("plan")))
    record(w, item("GH-1", *upto("decide")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/decide"), drop(1, 3)]
    assert names(w.board.issues[0]) == ["stage/decide"]


def test_a_failed_item_that_passes_its_stage_and_moves_on_costs_one_post_and_one_delete_of_needs_person(w):
    """Section 5. needs/person is not exclusive, so the program takes an old one off with a DELETE by its id."""
    made(w, item("GH-1", *upto("plan"), ("plan", "failed")))
    assert names(w.board.issues[0]) == ["needs/person", "stage/plan"]
    record(w, item("GH-1", *upto("decide")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/decide"), drop(1, 13)]
    assert names(w.board.issues[0]) == ["stage/decide"]


def test_a_card_that_needs_both_labels_gets_them_in_one_post_with_the_stage_label_first(w):
    """Section 5, step 5. One POST carries each wanted name that the card lacks, the stage label first. A card
    that lacks one of the two gets that one alone."""
    record(w, item("GH-1", ("intake", "failed")))
    assert run(w) == ("1 items: 1 made, 0 changed, 0 as they were", 0)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/intake", "needs/person")]
    w.board.issues[0]["labels"] = []
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/intake", "needs/person")]
    w.board.issues[0]["labels"] = [w.board.named("stage/intake")]
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "needs/person")]
    assert names(w.board.issues[0]) == ["needs/person", "stage/intake"]


# design 9.4, test 35


def test_a_label_of_a_person_with_another_name_stays(w):
    """Section 5. The names that start with stage/ and the name needs/person are the program's. Each other label
    of a card stays, also one whose name is close to those."""
    made(w, item("GH-1", *upto("plan")))
    w.board.issues[0]["labels"] += [w.board.label(name) for name in ("bug", "needs/review", "staged/once", "stage")]
    assert run(w) == ("1 items: 0 made, 0 changed, 1 as they were", 0)
    assert sent(w) == [get(1), get(2)]
    assert names(w.board.issues[0]) == ["bug", "needs/review", "stage", "stage/plan", "staged/once"]


@pytest.mark.parametrize("exclusive, call", [
    pytest.param(True, add(1, "stage/plan"), id="an exclusive one"),
    pytest.param(False, drop(1, 14), id="one that is not exclusive"),
])
def test_a_label_stage_custom_that_a_person_puts_on_a_card_goes_at_the_next_run(w, exclusive, call):
    """Section 5. A person who puts another stage label on a card loses it at the next run. An exclusive one took
    the program's label off, so the program adds its own again and the server takes the other off. The program
    takes the other kind off itself."""
    w.board.label("stage/custom", exclusive)
    made(w, item("GH-1", *upto("plan")))
    assert gitea.Gitea(TOKEN).call("POST", f"{BASE}/issues/1/labels", {"labels": ["stage/custom"]})[0] == 200
    assert names(w.board.issues[0]) == (["stage/custom"] if exclusive else ["stage/custom", "stage/plan"])
    w.board.requests.clear()
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), call] and names(w.board.issues[0]) == ["stage/plan"]


def test_an_old_needs_person_goes(w):
    """Section 5. A card whose item no longer needs a person loses the label, by the id of the label."""
    made(w, item("GH-1", *upto("decide"), ("decide", "waiting")))
    record(w, item("GH-1", *upto("decide"), ("decide", "skipped"), ("implement", "waiting")))
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, "stage/implement"), drop(1, 13)]
    assert names(w.board.issues[0]) == ["stage/implement"]


@pytest.mark.parametrize("order", [
    pytest.param(1, id="the lowest id first in the row"), pytest.param(-1, id="the lowest id last in the row")])
@pytest.mark.parametrize("name", ["stage/plan", "needs/person"])
def test_a_card_that_carries_a_wanted_name_under_two_ids_keeps_the_one_with_the_lowest_id(w, name, order):
    """Section 5. The server has no check against a second label with a name that exists. Of two labels with a
    wanted name the one with the lowest id stays, for the stage name and for needs/person, in each order of the
    labels in the row. The second label is made after the card got its labels, so no label call names it."""
    made(w, item("GH-1", *upto("plan"), ("plan", "failed")))
    w.board.issues[0]["labels"].append(w.board.label(name))
    w.board.change("GET .*page=1", lambda rows: [rows[0] | {"labels": rows[0]["labels"][::order]}])
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), drop(1, 14)]
    assert [label["id"] for label in w.board.issues[0]["labels"]] == [3, 13]


# design 9.4, test 36


def test_a_label_that_the_server_lacks_fails_the_item_with_the_text_that_names_the_setup_tool(w):
    """Section 5, step 5. The server drops a name that it does not know and still answers 200, so the program
    reads the answer. The text tells a person what to run. No DELETE follows, so the card keeps its old labels."""
    made(w, item("GH-1", ("intake", "failed")))
    w.board.labels.remove(w.board.named("stage/plan"))
    record(w, item("GH-1", *upto("plan")))
    said = ("1 items: 0 made, 0 changed, 0 as they were, 1 failed: "
            "GH-1 (the server has no label stage/plan: run tools/gitea_setup.py)")
    assert run(w) == (said, 1)
    assert sent(w) == [get(1), get(2), add(1, "stage/plan")]
    assert names(w.board.issues[0]) == ["needs/person", "stage/intake"]
    assert log(w)[-2:] == ["failed for GH-1: the server has no label stage/plan: run tools/gitea_setup.py",
                           f"run: {said}"]


def test_with_both_wanted_names_missing_the_text_names_the_stage_label(w):
    """Section 5, step 5. The text names the first name that the POST sent and that is not in the answer, and the
    stage label is the first of them."""
    w.board.labels.clear()
    record(w, item("GH-1", ("intake", "failed")))
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were, 1 failed: "
                      "GH-1 (the server has no label stage/intake: run tools/gitea_setup.py)", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/intake", "needs/person")]


def test_a_label_post_whose_answer_holds_one_of_the_two_names_that_it_sent_fails_the_item(w):
    """Section 5, step 5. Each name that the POST sent must be in the answer to it."""
    w.board.labels.remove(w.board.named("needs/person"))
    record(w, item("GH-1", ("intake", "failed")))
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were, 1 failed: "
                      "GH-1 (the server has no label needs/person: run tools/gitea_setup.py)", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/intake", "needs/person")]
    assert names(w.board.issues[0]) == ["stage/intake"]


@pytest.mark.parametrize("before, after, taken, left", [
    pytest.param(item("GH-1", *upto("plan"), ("plan", "failed")), item("GH-1", *upto("decide"), ("decide", "waiting")),
                 "needs/person", "stage/decide", id="needs/person, at the POST of the stage label"),
    pytest.param(item("GH-1", *upto("plan")), item("GH-1", *upto("plan"), ("plan", "failed")),
                 "stage/plan", "needs/person", id="the stage label, at the POST of needs/person"),
])
def test_a_wanted_label_that_a_person_takes_off_between_the_list_and_the_label_post_fails_no_item(
        w, before, after, taken, left):
    """Section 5, step 5. The card carried a wanted name at the list, so the POST does not send that name, and the
    answer does not hold it, because a person took it off in between. That is no label that the server lacks. The
    run reads only the names that the POST sent: the item counts as changed, with no second POST and no DELETE,
    and the next run adds the label again. A hook of the board plays the person, one time: it runs before the
    answer to the POST, and before the board adds the label of the POST."""
    def person(request):
        w.board.issues[0]["labels"].remove(w.board.named(taken))
        w.board.hooks.clear()

    made(w, before)
    record(w, after)
    w.board.hook(f"POST {BASE}/issues/1/labels", person)
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, left)] and names(w.board.issues[0]) == [left]
    assert run(w) == ("1 items: 0 made, 1 changed, 0 as they were", 0)
    assert sent(w) == [get(1), get(2), add(1, taken)] and names(w.board.issues[0]) == sorted([taken, left])


def test_a_label_post_that_the_server_refuses_with_422_fails_the_item(w):
    """Section 4.2. A refused label call fails the item as each other refused call does."""
    record(w, item("GH-1"))
    w.board.give(f"POST {BASE}/issues/1/labels", 422)
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were, 1 failed: "
                      f"GH-1 (POST {BASE}/issues/1/labels: status 422)", 1)
    assert sent(w) == [get(1), create("GH-1 Fix the price", body("GH-1")), add(1, "stage/intake")]


def test_with_a_missing_label_the_card_of_a_restarted_item_is_open_after_the_run(w):
    """Section 5. The state edit to open comes before the label call, so a label that the server lacks does not
    keep the card of a restarted item closed."""
    made(w, item("GH-1", *passed(*STAGES)))
    w.board.labels.remove(w.board.named("stage/plan"))
    record(w, item("GH-1", *upto("plan")))
    assert run(w) == ("1 items: 0 made, 0 changed, 0 as they were, 1 failed: "
                      "GH-1 (the server has no label stage/plan: run tools/gitea_setup.py)", 1)
    assert sent(w) == [get(1), get(2), edit(1, state="open"), add(1, "stage/plan")]
    assert cards(w) == [("GH-1 Fix the price", body("GH-1"), "open", ["stage/smoke"])]
