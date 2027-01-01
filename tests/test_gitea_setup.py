"""The setup tool for the local Gitea server (tools/gitea_setup.py). A first run makes the container, the accounts,
the token files, the organization, the repository, the teams, the rule and the first push, in the plan's order, with
the 13 labels of the board after the rule, and a second run makes nothing that exists. No token, password or key
reaches the screen, an argument list or a call record, and each run deletes its admin token at its end, also after a
failure. --check makes nothing of the kept setup, and each of its 15 checks passes on the answers of a real server
and fails on a wrong one.

No test starts docker or a network connection, and one test starts git: it makes the commits of the scratch clone
under a private home folder. FakeDocker stands in for the tool's docker helper, FakeServer and Script for the client's
opener, and World holds the fakes for git, the push, the port test and the pause. Where a server of the pinned release
was asked on 2026-12-29, the fakes give what the records of that day hold: the statuses, the output of the account
commands and of the token commands with --raw, and the messages of a refused review, of a refused merge call, of a
token route with no Basic header, of a deleted token and of a missing account, and the seven lines that git printed
for a refused push (REFUSAL, with the repository and the commit of that day). One form is made up: the message
`The target couldn't be found.` of a 404 for a thing that is no account. The label routes of FakeServer rest on two
other sources. A label row holds four of the seven fields that the board test of 2026-12-25 recorded for the answer
to a label POST, and its color has no # there. The label list, sorted by name and cut into pages, and a second label
under a name that is there are read from the server's source. One answer of those routes rests on neither: the 403
with no body for the one label that a test has the fake refuse.
"""

import ast
import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

import pytest

from ontofactory import config
from ontofactory.engine import claude, gitea

ROOT = Path(__file__).resolve().parents[1]
CONTAINER = "ontofactory-gitea"
IMAGE = "gitea/gitea@sha256:619803f3608fee9d3689e7747343f09ca341230a0c32122740802609b097fa3d"
IN = ["exec", "-u", "git", CONTAINER]
KEY = "GITEA__security__SECRET_KEY"
# the fourteen settings of docker run, in the plan's order: the key by its name only, each other one with its value
SETTINGS = [KEY, "GITEA__security__INSTALL_LOCK=true", "GITEA__service__DISABLE_REGISTRATION=true",
            "GITEA__service__REQUIRE_SIGNIN_VIEW=true", "GITEA__server__DISABLE_SSH=true",
            "GITEA__security__EGRESS_MODE=strict", "GITEA__security__ALLOWED_HOST_LIST=loopback",
            "GITEA__actions__ENABLED=false", "GITEA__migrations__EGRESS_MODE=strict",
            "GITEA__migrations__ALLOWED_HOST_LIST=loopback", "GITEA__server__ROOT_URL=http://127.0.0.1:3900/",
            "GITEA__server__HTTP_PORT=3000", "GITEA__database__DB_TYPE=sqlite3", "GITEA__log__LEVEL=Info"]
ADMIN, OWNER = "crew-admin", "crew-owner"
BOARD, SYNC, AUTHOR, REVIEW = ROLES = ("crew-board", "crew-sync", "crew-author", "crew-review-diff")
# the plan's access rows: one team for each role account and one for crew-owner, with the name of its one member
ROWS = {BOARD: {"repo.code": "read", "repo.issues": "write", "repo.pulls": "read"},
        SYNC: {"repo.code": "write"},
        AUTHOR: {"repo.code": "read", "repo.issues": "write", "repo.pulls": "read"},
        REVIEW: {"repo.code": "read", "repo.issues": "write", "repo.pulls": "read"},
        OWNER: {"repo.code": "read", "repo.issues": "read", "repo.pulls": "read"}}
# the tested rule: the 12 fields that the plan's board test sent to a real server and read back
TESTED = {"approvals_whitelist_username": ["bot-reviewer"], "block_admin_merge_override": True,
          "block_on_rejected_reviews": True, "dismiss_stale_approvals": True, "enable_approvals_whitelist": True,
          "enable_merge_whitelist": True, "enable_push": False, "enable_status_check": True,
          "merge_whitelist_usernames": ["bot-gate"], "required_approvals": 1, "rule_name": "main",
          "status_check_contexts": ["factory-ci"]}
RULE = {**TESTED, "enable_push": True, "approvals_whitelist_username": [REVIEW], "merge_whitelist_usernames": [ADMIN],
        "enable_force_push": False}
REPO = "demo"
ITEM, S = f"/repos/ontofactory/{REPO}", "/repos/ontofactory/SCRATCH"  # the item repository and the scratch one
PAGE, PAGE_2 = "?limit=50&page=1", "?limit=50&page=2"
A_REVIEWS, B_REVIEWS, MERGE = f"{S}/pulls/1/reviews", f"{S}/pulls/2/reviews", f"{S}/pulls/1/merge"
NAMES = ("origin", "c0", "c1", "x1", "a1", "a2", "b1", "b2", "b3")  # the commits that fake_git knows
A, B = ("topic=check-a", "title=check-a"), ("topic=check-b", "title=check-b")
# the pushes that the server takes, as (account, refspec, options). It refuses each other push with code 1
PUSHES = {(SYNC, "origin:refs/heads/main", ()): 0, (SYNC, "c0:refs/heads/main", ()): 0,
          (SYNC, "c1:refs/heads/main", ()): 0, (AUTHOR, "a1:refs/for/main", A): 0, (AUTHOR, "b1:refs/for/main", B): 0,
          (AUTHOR, "a2:refs/for/main", A): 0, (AUTHOR, "b2:refs/for/main", B): 0,
          (AUTHOR, "b3:refs/for/main", (*B, "force-push")): 0}
REFUSAL = ("remote: \nremote: error:        \nremote: error: User permission denied for writing.        \n"
           "remote: error:        \nTo http://127.0.0.1:3900/ontofactory/probe.git\n"
           " ! [remote rejected] 10340aadefe3f1670a0cf648df1a86ca41ed8373 -> main (pre-receive hook declined)\n"
           "error: failed to push some refs to 'http://127.0.0.1:3900/ontofactory/probe.git'\n")
ONE_LINE = " ".join(REFUSAL.splitlines())  # what say() prints of it
MERGE_LIST = {"message": "User not allowed to merge PR"}
REJECTION = {"state": "REQUEST_CHANGES", "official": True}  # the row of a rejection by crew-review-diff
# what the tool sends for each of the 13 labels of the board, in the order of gitea.LABELS: a stage label is exclusive
# and has the color that ran in the board test, and needs/person is not exclusive and has another color
LABELS = [*({"name": f"stage/{name}", "color": "#1d76db", "exclusive": True} for name in (
    "intake", "route", "plan", "decide", "implement", "verify", "pr", "ci", "approve", "merge", "deploy", "smoke")),
    {"name": "needs/person", "color": "#d93f0b", "exclusive": False}]


def commit(name):
    """The id that fake_git gives the commit with this message: 40 hex characters, built from the name."""
    return (name.encode().hex() * 10)[:40]


def named(text):
    """text with the name of each commit in place of its id, and SCRATCH in place of the scratch repository."""
    for name in NAMES:
        text = text.replace(commit(name), name)
    return re.sub("crew-check-[0-9a-f]{8}", "SCRATCH", text)


def take(answers):
    """The next answer of a list: each one in order, and the last one again after that."""
    return answers.pop(0) if len(answers) > 1 else answers[0]


def basic(token):
    return base64.b64encode(f"x-access-token:{token}".encode()).decode()


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def refuse(*args, **kwargs):
    raise AssertionError("a test started a process or opened a connection")


class FakeReply:
    """One answer as the opener hands it back."""

    def __init__(self, status, body):
        self.status, self.body = status, body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def reply(status, data=None):
    """What the opener gives for an answer: a reply for a 2xx status, and for each other status the error that urllib
    raises, a redirect included. A status that is an error is raised as it is."""
    if isinstance(status, BaseException):
        raise status
    body = b"" if data is None else json.dumps(data).encode("utf-8")
    if 200 <= status < 300:
        return FakeReply(status, body)
    raise urllib.error.HTTPError(gitea.URL, status, "refused", {}, io.BytesIO(body))


class FakeDocker:
    """Stands in for the tool's docker helper. It records each argument list with the names of the variables in env,
    and plays ps, inspect, pull, run, start, port, image inspect and exec. An account command makes the account on
    the FakeServer and puts a password line on stdout where the real command does, a delete command takes the
    account away, and a token command returns a new token. wordy names an account whose token command makes its
    token and prints it after a text. force holds answers to give for a command in place of the played one. With
    stdout=False the caller gets no stdout, as from the real helper."""

    def __init__(self, world):
        self.world, self.calls, self.force = world, [], {}
        self.running = None  # None: no container
        self.variables = {}  # each -e variable of docker run, the key with its value from env
        self.passwords = {}
        self.wordy = None  # an account whose token command prints its token after a text, as without --raw
        self.internal = "internal-" + digest("the second secret of the settings file")

    def __call__(self, args, env=None, timeout=180, stdout=True):
        key = self.key(args)
        self.calls.append({"key": key, "args": list(args), "env": sorted(env or {}), "timeout": timeout,
                           "stdout": stdout})
        self.world.events.append(("docker", key))
        code, out, err = take(self.force[key]) if key in self.force else self.play(key, args, env or {})
        return code, out if stdout else "", err

    def key(self, args):
        """A short name for a command: what an exec runs and for which account, else the first word."""
        if args[:4] == IN:
            kind = next((kind for kind in ("create", "delete") if kind in args), "token")
            return "settings" if args[4] == "sh" else f"{kind} {args[args.index('--username') + 1]}"
        if args[0] == "inspect":
            return "running" if "{{.State.Running}}" in args else "image id"
        return args[0]

    def play(self, key, args, env):
        if key == "ps":
            names = ["ontofactory-gitea-old", *([CONTAINER] if self.running is not None else [])]
            return 0, "".join(f"{name}\n" for name in names), ""
        if key == "run":
            self.running = True
            for flag, setting in zip(args, args[1:]):
                if flag == "-e":
                    name, given, value = setting.partition("=")
                    self.variables[name] = value if given else env[name]
        if key == "start":
            self.running = True
        if key in ("pull", "run", "start"):
            return 0, "", ""
        if key in ("running", "image id", "image", "port", "settings"):
            return 0, {"running": f"{str(self.running).lower()}\n", "image id": "sha256:" + "ab" * 32 + "\n",
                       "image": json.dumps([IMAGE]) + "\n", "port": "3000/tcp -> 127.0.0.1:3900\n",
                       "settings": self.settings()}[key], ""
        kind, account = key.split()
        accounts = self.world.server.accounts
        if kind == "create":
            if account in accounts:
                return 1, "", f"Command error: CreateUser: user already exists [name: {account}]\n"
            bot = "--user-type" in args and args[args.index("--user-type") + 1] == "bot"
            accounts[account] = {"type": "Bot" if bot else "User", "admin": "--admin" in args}
            line = ""
            if "--random-password" in args:  # 12 characters with a quote among them, new in each command
                self.passwords[account] = "Aa1'" + digest(f"{account} {len(self.calls)}")[:8]
                line = f"generated random password is '{self.passwords[account]}'\n"
            return 0, f"{line}New user '{account}' has been successfully created!\n", ""
        if account not in accounts:  # the stderr of a token command, and the last stderr line of a delete command
            return 1, "", f"Command error: user does not exist [uid: 0, name: {account}]\n"
        if kind == "delete":
            del accounts[account]
            return 0, "", ""
        name = args[args.index("--token-name") + 1]
        if any(row["account"] == account and row["name"] == name and row["live"] for row in self.world.tokens.values()):
            return 1, "", "Command error: access token name has been used already\n"
        token = self.world.token(account, name, args[args.index("--scopes") + 1].split(","))
        raw = "--raw" in args and account != self.wordy
        return 0, f"{token}\n" if raw else f"Access token was successfully created: {token}\n", ""

    def settings(self):
        """The settings file of the container: keys before the first section, the image's own keys with a second
        secret among them, and each variable of docker run in its section, as the image's start script writes it."""
        sections = {"server": {"APP_DATA_PATH": "/data/gitea"}, "security": {"INTERNAL_TOKEN": self.internal}}
        for name, value in self.variables.items():
            _, section, key = name.split("__")
            sections.setdefault(section, {})[key] = value
        return "APP_NAME = Gitea: Git with a cup of tea\nRUN_MODE = prod\n" + "".join(
            f"\n[{section}]\n" + "".join(f"{key} = {value}\n" for key, value in keys.items())
            for section, keys in sections.items())


class FakeServer:
    """Stands in for gitea._OPEN in a setup run. It keeps accounts, the organization, repositories, teams, rules,
    branches and labels in memory, finds the account from the token in the header, in the token form and in the Basic
    form, and records each request. It answers 403 with no header, 401 for a token that was deleted, and a token
    route with a Basic header only. A role account reads a repository only through a team. A new rule loses, with no
    error, each name of its approvals list that cannot read pull requests at that moment, and `drop` names an account
    that it loses anyway. A label list comes sorted by name, in pages of `limit` rows, and a label POST makes a
    label also under a name that is there. `refused` names a label whose POST gets 403 with no body and makes no
    label: it stands for a create that a server refuses. give() sets an answer to give in place of the played one."""

    def __init__(self, world):
        self.world, self.requests, self.given = world, [], []
        self.accounts, self.org, self.repos = {}, None, {}
        self.teams = {1: {"name": "Owners", "units_map": {}, "repos": set(), "members": set()}}
        self.health, self.drop, self.refused = [200], None, None

    def give(self, method, pattern, status, data=None):
        """Answer each request with this method, whose path matches the pattern, with (status, data). A status that
        is an error is raised."""
        self.given.append((method, pattern, status, data))

    def __call__(self, req, timeout=None):
        row, form, method, path, body, api = self.world.read(req)
        who = row["account"] if row else None
        self.requests.append({"account": who, "form": form, "method": method, "path": path, "body": body})
        self.world.events.append((who, method, path))
        if path == "/api/healthz":
            return reply(take(self.health))
        for given, pattern, status, data in self.given:
            if given == method and re.fullmatch(pattern, path):
                return reply(status, data)
        if not api:
            return reply(404)
        if not form:
            return reply(403, {"message": "Only signed in user is allowed to call APIs."})
        if not row or not row["live"]:
            return reply(401, {"message": "invalid username, password or token"})
        return reply(*self.play(who, form, method, path, body))

    def team(self, number):
        return {"id": number, "name": self.teams[number]["name"], "permission": "none",
                "units_map": self.teams[number]["units_map"]}

    def team_rows(self):
        return [self.team(number) for number in self.teams]

    def play(self, who, form, method, path, body):
        path, _, query = path.partition("?")
        first = "page=" not in query or "page=1" in query.split("&")
        missing = 404, {"message": "The target couldn't be found."}
        if not self.accounts[who]["admin"]:  # a role account: it reads a repository through a team, and no more
            name = path.removeprefix("/repos/ontofactory/")
            reads = any(who in team["members"] and name in team["repos"] for team in self.teams.values())
            return (200, {"name": name}) if method == "GET" and reads else missing
        if (method, path) == ("GET", "/version"):
            return 200, {"version": "28.5.0"}
        if method == "GET" and (found := re.fullmatch("/users/([^/]+)", path)):
            if found[1] not in self.accounts:
                return 404, {"message": f"user redirect does not exist [name: {found[1]}]"}
            return 200, {"login": found[1], "type": self.accounts[found[1]]["type"],
                         "is_admin": self.accounts[found[1]]["admin"]}
        if found := re.fullmatch("/users/([^/]+)/tokens(?:/([0-9]+))?", path):
            if form != "Basic":
                return 401, {"message": "auth required"}
            if method == "GET" and not found[2]:
                return 200, self.world.token_rows(found[1]) if first else []
            for row in self.world.tokens.values():
                if method == "DELETE" and (row["account"], str(row["id"]), row["live"]) == (found[1], found[2], True):
                    row["live"] = False
                    return 204, None
            return missing
        if (method, path) == ("GET", "/orgs/ontofactory"):
            return (200, {"username": "ontofactory"}) if self.org else missing
        if (method, path) == ("POST", "/orgs"):
            self.org = body
            return 201, body
        if (method, path) == ("POST", "/orgs/ontofactory/repos"):
            self.repos[body["name"]] = {"body": body, "sent": None, "rule": None, "branch": None}
            return 201, {"name": body["name"], "empty": True, "default_branch": body["default_branch"]}
        if (method, path) == ("POST", "/orgs/ontofactory/teams"):
            number = len(self.teams) + 1
            self.teams[number] = {"name": body["name"], "units_map": body["units_map"], "sent": body, "repos": set(),
                                  "members": set()}
            return 201, self.team(number)
        if (method, path) == ("GET", "/orgs/ontofactory/teams"):
            return 200, self.team_rows() if first else []
        if found := re.fullmatch("/teams/([0-9]+)(?:/(repos/ontofactory|members)/([^/]+))?", path):
            team = self.teams.get(int(found[1]))
            if team and method == "GET" and not found[2]:
                return 200, self.team(int(found[1]))
            kind, known = ("members", self.accounts) if found[2] == "members" else ("repos", self.repos)
            if team and method == "PUT" and found[3] in known:
                team[kind].add(found[3])
                return 204, None
        if found := re.fullmatch("/repos/ontofactory/([^/]+)(/.*)?", path):
            repo, rest = self.repos.get(found[1]), found[2] or ""
            if repo and (method, rest) == ("GET", ""):
                # the real answer leaves default_target_branch out when it is not set
                target = {key: value for key, value in repo["body"].items()
                          if key == "default_target_branch" and value}
                return 200, {"name": found[1], "empty": repo["branch"] is None, "private": repo["body"]["private"],
                             "default_branch": repo["body"].get("default_branch"), **target}
            if repo and (method, rest) == ("GET", "/branches/main") and repo["branch"]:
                return 200, {"name": "main", "commit": {"id": repo["branch"]}}
            if repo and (method, rest) == ("GET", "/branch_protections/main") and repo["rule"]:
                return 200, repo["rule"]
            if repo and (method, rest) == ("POST", "/branch_protections"):
                reads = {member for team in self.teams.values()
                         if found[1] in team["repos"] and "repo.pulls" in team["units_map"]
                         for member in team["members"]}
                kept = [name for name in body["approvals_whitelist_username"] if name in reads and name != self.drop]
                repo["sent"] = body
                repo["rule"] = {**body, "branch_name": body["rule_name"], "priority": 1,
                                "approvals_whitelist_teams": [], "approvals_whitelist_username": kept}
                return 201, repo["rule"]
            if repo and rest == "/labels" and method in ("GET", "POST"):
                held = repo.setdefault("labels", [])  # a repository that a test planted has no such key
                if method == "POST" and body["name"] == self.refused:
                    return 403, None
                if method == "POST":  # the color comes back with no #
                    held.append(label(max((row["id"] for row in held), default=0) + 1, body["name"],
                                      body.get("exclusive", False), body["color"].lstrip("#")))
                    return 201, held[-1]
                asked = dict(part.split("=") for part in query.split("&"))
                start = (int(asked["page"]) - 1) * int(asked["limit"])
                return 200, sorted(held, key=lambda row: row["name"])[start:start + int(asked["limit"])]
        return missing


class Script:
    """Stands in for gitea._OPEN in a check run: a table from (account, method, path) to a list of (status, data)
    answers. The answers of a key are used in order, and the last one is used again after that. A key with no entry
    gives 404. data can be a function, which is called at the answer. The Script records each request with the form
    of its header and its body."""

    def __init__(self, world, table):
        self.world, self.table, self.requests = world, table, []

    def __call__(self, req, timeout=None):
        row, form, method, path, body, _ = self.world.read(req)
        account = row["account"] if row else None
        self.requests.append({"account": account, "form": form, "method": method, "path": path, "body": body})
        self.world.events.append((account, method, path))
        status, data = take(self.table.get((account, method, path), [(404, {"message": "not found"})]))
        return reply(status, data() if callable(data) else data)


class World:
    """What the fakes share: the checkout, each token that a fake token command made, and one list of events in the
    order in which the tool caused them. It holds the fakes for git, the push, the port test and the pause."""

    def __init__(self, tmp_path, monkeypatch, capsys):
        self.patch, self.capsys, self.repo = monkeypatch, capsys, tmp_path / "checkout"
        self.tokens = {}  # token -> {"id", "account", "name", "scopes", "live"}
        # ("docker", key), ("git", command), ("port", taken), ("pause", seconds), (account, "PUSH", refspec) and
        # (account, method, path), where the account is None for a request with no header
        self.events = []
        self.docker, self.server, self.script, self.tool = FakeDocker(self), FakeServer(self), None, None
        self.port, self.origin, self.lost = False, (0, commit("origin") + "\n", ""), False
        self.push_table = dict(PUSHES)
        self.git_calls, self.pushes, self.clones, self.pauses, self.clients, self.lines = [], [], [], [], [], []
        self.head, self.commits = None, {}  # the clone of a check run: its HEAD, and each commit by its message
        configure(self.repo)

    def token(self, account, name, scopes):
        """A new token of an account, as the token command makes one: 40 hex characters, built from a count."""
        token = hashlib.sha1(f"token {len(self.tokens) + 1}".encode()).hexdigest()
        self.tokens[token] = {"id": len(self.tokens) + 1, "account": account, "name": name, "scopes": scopes,
                              "live": True}
        return token

    def of(self, account):
        """The tokens of an account that the server knows, oldest first."""
        return [token for token, row in self.tokens.items() if row["account"] == account and row["live"]]

    def token_rows(self, account):
        """The rows of an account's token list, newest first, so that the token of the run is the first row. A row
        holds the last 8 characters of its token, as a row of the real server does."""
        return [{"id": row["id"], "name": row["name"], "sha1": "", "token_last_eight": token[-8:],
                 "scopes": row["scopes"], "created_at": "2026-12-29T00:00:00Z", "last_used_at": "2026-12-29T00:00:00Z"}
                for token, row in reversed(self.tokens.items()) if row["account"] == account and row["live"]]

    def read(self, req):
        """What a request holds: (the row of the token in its header or None, the form of the header, the method,
        the path, the body, whether the path is under /api/v1). The path comes without /api/v1, and with names in
        place of the commit ids and of the scratch repository."""
        form, _, value = (req.get_header("Authorization") or "").partition(" ")
        if form == "Basic":
            value = base64.b64decode(value).decode().partition(":")[2]
        path = req.full_url.removeprefix(gitea.URL)
        return (self.tokens.get(value), form, req.get_method(), named(path.removeprefix("/api/v1")),
                json.loads(req.data) if req.data else None, path.startswith("/api/v1/"))

    def fake_push(self, client, clone, repository, refspec, options=()):
        """Stands in for Gitea.push. It finds the account from the client's token, records (account, repository,
        refspec, options) and answers from the push table. After a push to main with code 0 the FakeServer has the
        branch at the commit, so that a read-back sees it, unless `lost` is set."""
        account = self.tokens[client._token]["account"]
        key = (account, named(refspec), tuple(options))
        self.pushes.append((account, named(repository), *key[1:]))
        self.clones.append(str(clone))
        self.events.append((account, "PUSH", key[1]))
        code = self.push_table.get(key, 1)
        if code == 0 and refspec.endswith(":refs/heads/main") and repository in self.server.repos and not self.lost:
            self.server.repos[repository]["branch"] = refspec.partition(":")[0]
        client.calls.append({"method": "PUSH", "path": f"{repository} {refspec}", "status": code})
        return code, "" if code == 0 else REFUSAL

    def fake_git(self, args, cwd):
        """Stands in for the tool's git helper. In the checkout it gives the commit of the origin ref. In the clone
        of a check run it gives each commit an id that is built from its message, and it keeps the parent and the
        files of each commit."""
        self.git_calls.append((list(args), str(cwd)))
        rest = list(args)
        while rest[:1] == ["-c"]:
            rest = rest[2:]
        self.events.append(("git", rest[0]))
        if rest[:3] == ["rev-parse", "--verify", "--quiet"]:
            return self.origin
        if rest[0] == "checkout":
            self.head = rest[-1]
        if rest[0] == "commit":
            files = {path.relative_to(cwd).as_posix(): path.read_text(encoding="utf-8")
                     for path in sorted(Path(cwd).rglob("*")) if path.is_file()}
            self.commits[rest[-1]] = {"parent": named(self.head) if self.head else None, "files": files}
            self.head = commit(rest[-1])
        return 0, f"{self.head}\n" if rest == ["rev-parse", "HEAD"] else "", ""

    def fake_port_taken(self):
        self.events.append(("port", self.port))
        return self.port

    def fake_pause(self, seconds):
        self.pauses.append(seconds)
        self.events.append(("pause", seconds))

    def screen(self):
        """The lines that reached the screen since the last read, without the tool's prefix. The tool prints nothing
        else: no line without the prefix, and nothing on stderr."""
        out, err = self.capsys.readouterr()
        assert err == "" and all(line.startswith("gitea_setup: ") for line in out.splitlines())
        return [line.removeprefix("gitea_setup: ") for line in out.splitlines()]

    def keys(self, start=0):
        """The short name of each docker command from a position on."""
        return [call["key"] for call in self.docker.calls[start:]]


def configure(repo, crew=f'[crew]\nrepository = "{REPO}"\n', branch="main"):
    (repo / ".ontofactory").mkdir(parents=True, exist_ok=True)
    (repo / ".ontofactory" / "config.toml").write_text(
        f'[project]\ndefault_branch = "{branch}"\n\n[engine]\ncell = true\n\n{crew}', encoding="utf-8")


@pytest.fixture
def world(monkeypatch, tmp_path, capsys):
    """A checkout with [crew] repository set, the operator's Gitea folder under tmp_path, and the fakes in place of
    the client's opener and push. A process start or a connection fails the test."""
    monkeypatch.setattr(config, "GITEA_DIR", tmp_path / "gitea")
    monkeypatch.setattr(sys, "path", sys.path.copy())
    for module, name in ((subprocess, "run"), (subprocess, "Popen"), (socket, "create_connection")):
        monkeypatch.setattr(module, name, refuse)
    w = World(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(gitea, "_OPEN", w.server)
    monkeypatch.setattr(gitea.Gitea, "push", lambda client, *args: w.fake_push(client, *args))
    made = gitea.Gitea.__init__

    def recorded(client, token):
        made(client, token)
        w.clients.append(client)

    monkeypatch.setattr(gitea.Gitea, "__init__", recorded)
    return w


def load():
    """tools/gitea_setup.py as a new module, loaded after the fixture set the paths that it reads."""
    spec = importlib.util.spec_from_file_location("gitea_setup", ROOT / "tools" / "gitea_setup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tool(monkeypatch):
    """The tool as a new module, for a test of its own helpers."""
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return load()


def run(world, *args, repo=True):
    """One run of the tool on the fakes, in a newly loaded module, as a new process has it. Returns the exit code,
    or the name KeyboardInterrupt when Ctrl-C leaves main(): outside this helper it would end the whole test run."""
    tool = world.tool = load()
    tool.docker, tool.git, tool.port_taken, tool.pause = (world.docker, world.fake_git, world.fake_port_taken,
                                                          world.fake_pause)
    try:
        return tool.main([*(["--repo", str(world.repo)] if repo else []), *args])
    except SystemExit as exc:
        return exc.code
    except KeyboardInterrupt:
        return "KeyboardInterrupt"
    finally:
        world.lines += tool.said


def pull(number, title, head, **more):
    return {"number": number, "title": title, "state": "open", "merged": False,
            "head": {"sha": commit(head), "ref": f"refs/pull/{number}/head", "label": ""}, **more}


def review(login, **flags):
    """A review row. A row of the real server has the state of the review, and a dismissed approval keeps APPROVED."""
    return {"user": {"login": login}, "state": "APPROVED", "official": False, "stale": False, "dismissed": False,
            **flags}


def main_at(name):
    return 200, {"name": "main", "commit": {"id": commit(name)}}


def label(number, name, exclusive, color="1d76db"):
    """A row of a label list, with four of the fields that the server gives. The color has no #, as in the answer to
    a label POST that the board test recorded."""
    return {"id": number, "name": name, "color": color, "exclusive": exclusive}


def label_posts(world, start=0):
    """The body of each label POST for the item repository, from a position of the requests on."""
    return [request["body"] for request in world.server.requests[start:]
            if (request["method"], request["path"]) == ("POST", f"{ITEM}/labels")]


def own(world):
    """The path of the admin token that the next token command of the fake makes."""
    return f"/users/{ADMIN}/tokens/{len(world.tokens) + 1}"


def expected(world):
    """The Script table of a check run in which each check passes. Each status, and each field that the tool reads,
    is the one that the real server gave."""
    ids = {team["name"]: number for number, team in world.server.teams.items()}
    rule = world.server.repos[REPO]["rule"]
    stale = {"stale": True, "dismissed": True}
    return {
        (None, "GET", "/api/healthz"): [(200, None)],
        (None, "GET", "/explore/repos"): [(303, None)],
        (None, "POST", "/user/sign_up"): [(403, None)],
        (ADMIN, "GET", "/version"): [(200, {"version": "28.5.0"}),
                                     (401, {"message": "invalid username, password or token"})],
        (ADMIN, "POST", "/orgs/ontofactory/repos"): [(201, {"empty": True, "default_branch": "main"})],
        (ADMIN, "GET", "/orgs/ontofactory/teams" + PAGE): [(200, world.server.team_rows())],
        (ADMIN, "GET", "/orgs/ontofactory/teams" + PAGE_2): [(200, [])],
        **{(ADMIN, "PUT", f"/teams/{ids[role]}/repos/ontofactory/SCRATCH"): [(204, None)] for role in ROLES},
        (ADMIN, "POST", f"{S}/branch_protections"): [(201, rule)],
        (ADMIN, "GET", f"{ITEM}/branch_protections/main"): [(200, rule)],
        (ADMIN, "GET", f"{S}/branch_protections/main"): [(200, rule)],
        (ADMIN, "GET", ITEM): [(200, {"name": REPO, "empty": False, "private": True, "default_branch": "main"})],
        (ADMIN, "GET", f"{ITEM}/branches/main"): [main_at("origin")],
        (ADMIN, "GET", f"{S}/branches/main"): [main_at("c1")],
        (AUTHOR, "GET", f"{S}/pulls?state=open&limit=50&page=1"): [
            (200, [pull(1, "check-a", "a1")]), (200, [pull(2, "check-b", "b1"), pull(1, "check-a", "a1")])],
        (AUTHOR, "GET", f"{S}/pulls?state=open&limit=50&page=2"): [(200, [])],
        (AUTHOR, "POST", A_REVIEWS): [(422, {"message": "approve your own pull is not allowed"}),
                                      (422, {"message": "reject your own pull is not allowed"})],
        (AUTHOR, "GET", A_REVIEWS + PAGE): [(200, [])],
        (BOARD, "POST", A_REVIEWS): [(200, review(BOARD))],
        (BOARD, "GET", A_REVIEWS + PAGE): [(200, [review(BOARD)])],
        (BOARD, "GET", A_REVIEWS + PAGE_2): [(200, [])],
        (REVIEW, "POST", A_REVIEWS): [(200, review(REVIEW, official=True))],
        (REVIEW, "POST", B_REVIEWS): [(200, review(REVIEW, **REJECTION))],
        (REVIEW, "GET", A_REVIEWS + PAGE): [(200, [review(BOARD, **stale), review(REVIEW, official=True, **stale)])],
        (REVIEW, "GET", A_REVIEWS + PAGE_2): [(200, [])],
        (REVIEW, "GET", B_REVIEWS + PAGE): [(200, [review(REVIEW, **REJECTION, stale=True)])],
        (REVIEW, "GET", B_REVIEWS + PAGE_2): [(200, [])],
        (AUTHOR, "GET", f"{S}/pulls/2"): [(200, pull(2, "check-b", "b2")), (200, pull(2, "check-b", "b3"))],
        **{(role, "POST", MERGE): [(405, MERGE_LIST)] for role in (BOARD, AUTHOR, REVIEW)},
        (SYNC, "POST", MERGE): [(404, {"message": "The target couldn't be found."})],
        (ADMIN, "GET", f"{S}/pulls/1"): [(200, pull(1, "check-a", "a2")),
                                         (200, pull(1, "check-a", "a2", state="closed"))],
        (ADMIN, "GET", f"{S}/actions/runs"): [(200, {"total_count": 0, "workflow_runs": []})],
        **{(AUTHOR, "GET", f"{S}/commits/{name}/statuses{PAGE}"): [(200, [])] for name in ("c0", "c1", "a2", "b3")},
        (AUTHOR, "POST", f"{S}/issues/1/comments"): [(201, {"id": 1})],
        (AUTHOR, "PATCH", f"{S}/pulls/1"): [(201, pull(1, "check-a", "a2", state="closed"))],
        (ADMIN, "DELETE", S): [(204, None)],
        (ADMIN, "GET", f"/users/{ADMIN}/tokens{PAGE}"): [(200, lambda: world.token_rows(ADMIN))],
        (ADMIN, "GET", f"/users/{ADMIN}/tokens{PAGE_2}"): [(200, [])],
        (ADMIN, "DELETE", own(world)): [(204, None)],
    }


def check_run(world, change=None):
    """A setup run, then a --check run on a Script with the expected answers, which change can edit first. Returns
    the exit code and the lines of the check run."""
    assert run(world) == 0
    world.screen()
    world.script = Script(world, expected(world))
    world.patch.setattr(gitea, "_OPEN", world.script)
    if change:
        change(world, world.script.table)
    return run(world, "--check"), world.screen()


def secrets(world):
    """Each value that no output may hold: each token that a fake command made, with its Basic pair and with its
    last 8 characters, which a token list row holds, each password, the server's key and the second secret of the
    settings file."""
    values = [*world.docker.passwords.values(), world.docker.variables[KEY], world.docker.internal]
    for token in world.tokens:
        values += [token, basic(token), token[-8:]]
    return [value for value in values if value]


@pytest.mark.parametrize("mode", [(), ("--check",)])
def test_an_empty_crew_repository_stops_the_tool(world, mode):
    """Step 1. With no [crew] repository in the checkout's config there is nothing to set up, so the tool stops
    before its first docker command, in both modes. A config that does not load stops it with the config's text."""
    configure(world.repo, crew="")
    assert run(world, *mode) == 1
    assert world.screen() == ["FAIL [crew] repository is empty, so there is nothing to set up"]
    (world.repo / ".ontofactory" / "config.toml").write_text(f'[crew]\nrepository = "{REPO}"\n', encoding="utf-8")
    assert run(world, *mode) == 1
    (line,) = world.screen()
    assert line.startswith("FAIL ") and "[crew] repository needs [engine] cell = true" in line
    assert world.events == [] and not config.GITEA_DIR.exists()


def test_the_checkout_is_the_current_folder_by_default(world, monkeypatch):
    """Section 4.1. Without --repo the checkout is the current folder."""
    monkeypatch.chdir(world.repo)
    assert run(world, repo=False) == 0 and world.clones == ["."]


def test_docker_run_has_the_fourteen_settings_and_one_loopback_port(world):
    """Step 2. With no container, the tool pulls the image by its digest and starts it with one docker run: the
    fourteen settings, one port on 127.0.0.1, no port 22, no [webhook] key and no restart policy. The command line
    names the variable of the generated key only. The value goes through the environment of the docker process, so
    it is in no argument list."""
    assert run(world) == 0
    calls = world.docker.calls
    assert [call["args"] for call in calls[:3]] == [
        ["ps", "-a", "--format", "{{.Names}}"], ["pull", IMAGE],
        ["run", "-d", "--name", CONTAINER, "-p", "127.0.0.1:3900:3000",
         *(part for setting in SETTINGS for part in ("-e", setting)), "-v", "ontofactory-gitea-data:/data", IMAGE]]
    assert calls[1]["timeout"] == 600 and world.events[1] == ("port", False)
    assert not any("webhook" in part.lower() or part.startswith("--restart") for part in calls[2]["args"])
    key = world.docker.variables[KEY]
    assert re.fullmatch("[0-9a-f]{64}", key) and [call["env"] for call in calls if call["env"]] == [[KEY]]
    assert not any(key in part for call in calls for part in call["args"])
    assert key not in "\n".join(world.screen() + world.lines)


def test_the_tool_stops_when_the_port_is_taken_and_no_container_exists(world):
    """Step 2. With no container and the port in use, the tool stops before it pulls the image or starts a
    container. A container with a name that only starts like the tool's is not the tool's container."""
    world.port = True
    assert run(world) == 1
    assert world.screen() == [f"FAIL step 2: no container {CONTAINER} exists and port 3900 on 127.0.0.1 is taken"]
    assert world.keys() == ["ps"] and world.server.requests == []


def test_a_stopped_container_is_started_and_not_made_again(world):
    """Step 2. A container that exists and does not run is started. The tool pulls no image, makes no container and
    no key, and does not ask for the port, which is the container's own."""
    assert run(world) == 0
    world.screen()
    world.docker.running, world.port, before, events = False, True, len(world.docker.calls), len(world.events)
    assert run(world) == 0
    assert [call["args"] for call in world.docker.calls[before:before + 3]] == [
        ["ps", "-a", "--format", "{{.Names}}"], ["inspect", "--format", "{{.State.Running}}", CONTAINER],
        ["start", CONTAINER]]
    assert world.keys(before) == ["ps", "running", "start", f"token {ADMIN}"] and world.docker.running is True
    assert world.screen()[0] == f"container {CONTAINER}: there, started"
    assert ("port", True) not in world.events[events:]


def test_the_tool_waits_for_the_health_route_for_at_most_60_tries(world):
    """Step 2. The server needs some seconds after docker run. The tool asks /api/healthz with no header and with
    2 s between two tries, and a try with no answer counts as one. After 60 tries without status 200 it stops,
    before it makes an admin token."""
    world.server.health = [urllib.error.URLError("refused"), 503, 200]
    assert run(world) == 0 and world.pauses == [2, 2]
    asked = [request for request in world.server.requests if request["path"] == "/api/healthz"]
    assert [(request["method"], request["form"]) for request in asked] == [("GET", "")] * 3
    world.screen()
    world.server.health, before = [503], len(world.docker.calls)
    del world.pauses[:]
    assert run(world) == 1 and world.pauses == [2] * 59
    assert world.screen()[-1] == "FAIL step 2: http://127.0.0.1:3900/api/healthz did not give status 200 in 60 tries"
    assert world.keys(before) == ["ps", "running"]


def test_an_admin_token_command_that_fails_twice_stops_the_tool(world):
    """Step 3. When the token command fails, the admin account can be missing, so the tool makes it and runs the
    token command once more. A second failure stops the tool, with the exit code and stderr of the command."""
    world.docker.force[f"token {ADMIN}"] = [(1, "", "Command error: the database is locked\n")]
    assert run(world) == 1
    assert world.screen() == [
        f"container {CONTAINER}: made", f"account {ADMIN}: made",
        f"FAIL step 3: the token command for {ADMIN} failed (exit 1): Command error: the database is locked"]
    assert world.keys()[-3:] == [f"token {ADMIN}", f"create {ADMIN}", f"token {ADMIN}"]


def test_a_failed_admin_token_command_is_reported_with_the_failed_account_command(world):
    """Step 3. On a complete setup the admin account exists, so a token command that fails has another cause. The
    account command then fails with `user already exists`. The FAIL line holds the exit code and stderr of both
    commands, the token command first, and the token command does not run again."""
    assert run(world) == 0
    world.screen()
    world.docker.force[f"token {ADMIN}"] = [(2, "", "Command error: database is locked")]  # the other gives code 1
    before = len(world.docker.calls)
    assert run(world) == 1
    assert world.screen() == [
        f"container {CONTAINER}: there",
        f"FAIL step 3: the token command for {ADMIN} failed (exit 2): Command error: database is locked; then the "
        f"account command for {ADMIN} failed (exit 1): Command error: CreateUser: user already exists [name: {ADMIN}]"]
    assert world.keys(before) == ["ps", "running", f"token {ADMIN}", f"create {ADMIN}"]


@pytest.mark.parametrize("method, path, status, text", [
    ("GET", "/version", 403, "step 3: GET /version with the new admin token gave status 403, want 200"),
    ("GET", f"/users/{BOARD}", 500, f"step 4: GET /users/{BOARD} gave status 500, want 200"),
    ("GET", f"/users/{OWNER}", 500, f"GET /users/{OWNER} gave status 500, want 200 or 404"),
    ("GET", "/orgs/ontofactory", urllib.error.URLError("refused"),
     "GET /api/v1/orgs/ontofactory: no answer from http://127.0.0.1:3900: refused"),
    ("POST", "/orgs/ontofactory/repos", 409, "POST /orgs/ontofactory/repos gave status 409, want 201"),
    ("PUT", f"/teams/2/members/{BOARD}", 404,
     f"step 10: PUT of the member of the team {BOARD} gave status 404, want 204"),
    ("GET", rf"{ITEM}/labels\?.*", 500, f"GET {ITEM}/labels page 1: not status 200 with a list (status 500)"),
    ("POST", f"{ITEM}/labels", 403, f"POST {ITEM}/labels gave status 403, want 201"),
    ("POST", f"{ITEM}/labels", 200, f"POST {ITEM}/labels gave status 200, want 201"),
    ("GET", f"{ITEM}/branches/main", 500, f"GET {ITEM}/branches/main gave status 500, want 200 or 404")])
def test_an_answer_that_no_step_expects_stops_the_tool(world, method, path, status, text):
    """Section 4.3. Each step names the statuses that it takes. Another status, or no answer, stops the tool with
    the call and the status, before the first push, and the admin token is still deleted. The label step is one of
    them: a label list that fails and a label POST that the server refuses each stop the tool. A label POST takes
    201 only, so one that gets 200 stops the tool too. The tool stops at that call: here the server gives the
    status to each label POST, and the tool sends one. The line of the label step comes after the last label POST,
    so it is not on the screen before this stop."""
    world.server.give(method, path, status)
    assert run(world) == 1
    lines = world.screen()
    assert lines[-2:] == [f"FAIL {text}", "admin tokens: 1 found, 1 deleted"] and world.pushes == []
    if path == f"{ITEM}/labels":  # the two cases of a label POST
        assert len(label_posts(world)) == 1 and not any(line.startswith("labels of the board:") for line in lines)


def test_a_first_run_works_in_the_plans_order(world):
    """A first run makes each thing once, in the plan's order: the repository, the teams, the rule, then the first
    push of main by crew-sync. The 13 labels of the board, a step with no number in the plan, come after the rule.
    By the server's source, a rule that is made before the teams loses crew-review-diff from its approvals list. On
    a first run no role account has an old token, so the only calls with a Basic header are the three that end the
    admin token."""
    assert run(world) == 0
    folder = config.GITEA_DIR
    assert world.screen() == [
        f"container {CONTAINER}: made", f"account {ADMIN}: made", "Gitea 28.5.0 answers on http://127.0.0.1:3900",
        *(f"account {role}: made" for role in ROLES), f"account {OWNER}: made",
        f"the first password of {OWNER} is in {folder / 'crew-owner.password'}. Delete the file after the first "
        "sign-in",
        *(f"token of {role}: written to {folder / f'{role}.token'}" for role in ROLES),
        f"token digests: written to {folder / 'token-digests'}",
        "organization ontofactory: made", f"repository ontofactory/{REPO}: made",
        *(f"team {name}: made" for name in ROWS), "rule on main: made, 13 of 13 fields equal",
        "labels of the board: 13 made, 0 there",
        f"role tokens: each of the 4 reads ontofactory/{REPO}", f"main: pushed {commit('origin')[:12]}",
        "admin tokens: 1 found, 1 deleted", "done"]
    assert [event for event in world.events if event[1] in ("POST", "PUT", "PUSH", "DELETE")] == [
        (ADMIN, "POST", "/orgs"), (ADMIN, "POST", "/orgs/ontofactory/repos"),
        *(event for number, name in enumerate(ROWS, 2) for event in (
            (ADMIN, "POST", "/orgs/ontofactory/teams"), (ADMIN, "PUT", f"/teams/{number}/repos/ontofactory/{REPO}"),
            (ADMIN, "PUT", f"/teams/{number}/members/{name}"))),
        (ADMIN, "POST", f"{ITEM}/branch_protections"), *[(ADMIN, "POST", f"{ITEM}/labels")] * 13,
        (SYNC, "PUSH", "origin:refs/heads/main"), (ADMIN, "DELETE", f"/users/{ADMIN}/tokens/1")]
    assert world.server.org == {"username": "ontofactory", "visibility": "private"}
    assert world.server.repos[REPO]["body"] == {"name": REPO, "private": True, "auto_init": False,
                                                "default_branch": "main"}
    assert [request["path"] for request in world.server.requests if request["form"] == "Basic"] == [
        f"/users/{ADMIN}/tokens{PAGE}", f"/users/{ADMIN}/tokens{PAGE_2}", f"/users/{ADMIN}/tokens/1"]


def test_a_role_account_that_is_not_of_type_bot_stops_the_tool(world):
    """Step 4. A role account that exists with another type than Bot is not the tool's account. The tool stops and
    makes no token for a role."""
    world.server.accounts[AUTHOR] = {"type": "User", "admin": False}
    assert run(world) == 1
    assert world.screen()[-2:] == [f"FAIL step 4: the account {AUTHOR} is not of type Bot",
                                   "admin tokens: 1 found, 1 deleted"]
    assert {key for key in world.keys() if key.startswith("token ")} == {f"token {ADMIN}"}


@pytest.mark.parametrize("answer", ["is_admin true", "no is_admin field", "is_admin true and the type User"])
def test_a_role_account_whose_answer_does_not_have_is_admin_false_stops_the_tool(world, answer):
    """Step 4. A role account that is an administrator of the server has more than the access of its team row. The
    tool stops at a role account whose answer does not have is_admin false: one with is_admin true, and one with no
    is_admin field, which shows nothing. The FAIL line says that the tool deletes no role token, so each live one
    stays live. Here the setup is complete before the run, and the token file of the first role is gone, so a run
    that got past step 4 would delete that role's token. After the run each role account has the live token that it
    had before. The run made no token for a role and sent no delete for a token of a role account. The line after
    the FAIL line says that the admin token of this run is deleted. The tool reads is_admin before the type, so an
    administrator that is no Bot gets this line too, and not the line of the type."""
    assert run(world) == 0
    world.screen()
    (config.GITEA_DIR / f"{BOARD}.token").unlink()
    world.server.accounts[AUTHOR] = {"type": "User" if answer.endswith("User") else "Bot",
                                     "admin": answer != "no is_admin field"}
    if answer == "no is_admin field":
        world.server.give("GET", f"/users/{AUTHOR}", 200, {"login": AUTHOR, "type": "Bot"})
    live, docker, sent = {role: world.of(role) for role in ROLES}, len(world.docker.calls), len(world.server.requests)
    assert run(world) == 1 and all(live.values()) and {role: world.of(role) for role in ROLES} == live
    assert world.screen()[-2:] == [
        f"FAIL step 4: is_admin of the account {AUTHOR} is not false. The tool does not change that and deletes no "
        "role token, so each role token that is live stays live", "admin tokens: 1 found, 1 deleted"]
    assert {key for key in world.keys(docker) if key.startswith("token ")} == {f"token {ADMIN}"}
    assert [request["path"] for request in world.server.requests[sent:] if request["method"] == "DELETE"
            and not request["path"].startswith(f"/users/{ADMIN}/tokens/")] == []


def test_a_role_account_that_its_command_did_not_make_stops_the_tool(world):
    """Step 4. After the account command the tool reads the account again. A command that ends with code 0 and
    makes no account stops the tool."""
    world.docker.force[f"create {BOARD}"] = [(0, f"New user '{BOARD}' has been successfully created!\n", "")]
    assert run(world) == 1
    assert world.screen()[-2:] == [f"FAIL step 4: GET /users/{BOARD} gave status 404, want 200",
                                   "admin tokens: 1 found, 1 deleted"]


@pytest.mark.parametrize("repository", ["a repository that was there before the first run",
                                        "a repository of the setup that is public now"])
def test_a_repository_that_is_not_private_stops_the_tool(world, repository):
    """Step 9. The tool reads the repository back after it finds or makes it. One that is not private stops the
    tool before a team call, a rule call and the first push: the tool makes no repository private that it finds.
    No line says that the repository is there, and the admin token is still deleted."""
    if repository == "a repository that was there before the first run":
        world.server.repos[REPO] = {"body": {"name": REPO, "private": False}, "sent": None, "rule": None,
                                    "branch": None}
    else:
        assert run(world) == 0
        world.server.repos[REPO]["body"]["private"] = False
    world.screen()
    requests, pushes = len(world.server.requests), len(world.pushes)
    assert run(world) == 1
    lines = world.screen()
    assert lines[-2:] == [
        f"FAIL step 9: the repository ontofactory/{REPO} is not private, and the tool makes no repository private "
        "that it finds", "admin tokens: 1 found, 1 deleted"]
    assert not any(line.startswith("repository ") for line in lines)
    assert not any("/teams" in request["path"] or "branch_protections" in request["path"]
                   for request in world.server.requests[requests:])
    assert len(world.pushes) == pushes and world.of(ADMIN) == []


@pytest.mark.parametrize("repository, field", [
    ("a repository that was there before the first run", "default_branch"),
    ("a repository of the setup", "default_branch"), ("a repository of the setup", "default_target_branch")])
def test_a_repository_whose_default_or_default_target_branch_is_not_main_stops_the_tool(world, repository, field):
    """Step 9. The setup is for main: the rule of step 11 is on main, and no other branch gets a rule. So the tool
    stops at a private repository whose default branch is another one, and at one whose pull requests have another
    default target branch. It stops before a team call, a rule call and a push, because it changes no branch
    setting of a repository that it finds. No line says that the repository is there, and the admin token is still
    deleted."""
    if repository == "a repository that was there before the first run":
        world.server.repos[REPO] = {"body": {"name": REPO, "private": True, field: "master"}, "sent": None,
                                    "rule": None, "branch": None}
    else:
        assert run(world) == 0
        world.server.repos[REPO]["body"][field] = "master"
    world.screen()
    requests, pushes = len(world.server.requests), len(world.pushes)
    assert run(world) == 1
    lines = world.screen()
    fault = {"default_branch": "default branch", "default_target_branch": "default target branch of pull requests"}
    assert lines[-2:] == [
        f"FAIL step 9: on the repository ontofactory/{REPO} the {fault[field]} is not main, and the tool changes no "
        "branch setting of a repository that it finds", "admin tokens: 1 found, 1 deleted"]
    assert not any(line.startswith("repository ") for line in lines)
    assert not any("/teams" in request["path"] or "branch_protections" in request["path"]
                   for request in world.server.requests[requests:])
    assert len(world.pushes) == pushes and world.of(ADMIN) == []


def test_a_repository_whose_default_target_branch_is_main_does_not_stop_the_tool(world):
    """Step 9. The tool sends no default target branch for the pull requests of a repository. A repository that
    has main in that setting is as good for the setup as one that has none: the run goes on to the first push and
    ends with done."""
    world.server.repos[REPO] = {"body": {"name": REPO, "private": True, "default_branch": "main",
                                         "default_target_branch": "main"}, "sent": None, "rule": None, "branch": None}
    assert run(world) == 0
    assert world.screen()[-1] == "done" and world.server.repos[REPO]["branch"] == commit("origin")


@pytest.mark.parametrize("answer, fault", [
    ({"default_branch": "main"}, ""), ({"default_branch": "main", "default_target_branch": None}, ""),
    ({"default_branch": "main", "default_target_branch": "main"}, ""),
    ({"default_branch": "main", "default_target_branch": ""}, "default target branch of pull requests"),
    ({"default_branch": "main", "default_target_branch": "master"}, "default target branch of pull requests"),
    ({"default_branch": "master"}, "default branch"), ({"default_target_branch": "main"}, "default branch"),
    ({"default_branch": None, "default_target_branch": "main"}, "default branch"), (None, "default branch")])
def test_branch_fault_takes_a_null_target_branch_as_not_set_and_an_empty_text_as_another_branch(tool, answer, fault):
    """Step 9 and check 4. The server of the pinned image leaves default_target_branch out of an answer when it is
    not set. A null in that field reads as not set too. An empty text does not: it is a text that is not main. A
    default branch that is null or missing is not main, and neither is an answer that is no JSON object."""
    assert tool.branch_fault(answer) == (f"the {fault} is not main" if fault else "")


def test_teams_have_the_plans_access_rows(world):
    """Step 10. Each role account, and crew-owner, has one team with its own name, the access of its row, the
    repository and the account as the one member. The team is made with permission read and the row as its
    units_map."""
    assert run(world) == 0
    teams = {team["name"]: team for team in world.server.teams.values() if team["name"] != "Owners"}
    assert {name: team["units_map"] for name, team in teams.items()} == ROWS
    for name, team in teams.items():
        assert team["sent"] == {"name": name, "permission": "read", "units_map": ROWS[name]}
        assert team["members"] == {name} and team["repos"] == {REPO}


@pytest.mark.parametrize("team", ["a team that was there before the first run", "a team of the setup"])
def test_a_team_that_reads_back_with_another_access_stops_the_tool(world, team):
    """Step 10. The tool reads each team back and compares its units_map with the row, before it puts the repository
    and the member into the team. A team that an earlier hand gave more access stops the tool there, before the
    rule and the first push, so a team that was there before the first run gets no repository and no member."""
    more = {"repo.code": "write", "repo.pulls": "write"}
    if team == "a team of the setup":
        assert run(world) == 0
        world.server.teams[3]["units_map"] = more
    else:
        world.server.teams[2] = {"name": SYNC, "units_map": more, "repos": set(), "members": set()}
    world.screen()
    start = len(world.events)
    assert run(world) == 1
    assert world.screen()[-2:] == [f"FAIL step 10: the team {SYNC} does not have the access of its row",
                                   "admin tokens: 1 found, 1 deleted"]
    board = 2 if team == "a team of the setup" else 3  # the team of crew-board, whose row comes before crew-sync
    assert [event[2] for event in world.events[start:] if event[1] in ("PUT", "PUSH")] == [
        f"/teams/{board}/repos/ontofactory/{REPO}", f"/teams/{board}/members/{BOARD}"]
    if team != "a team of the setup":
        assert world.server.teams[2]["repos"] == world.server.teams[2]["members"] == set()
        assert world.server.repos[REPO]["rule"] is None


def test_the_rule_is_the_tested_rule_with_three_differences(world):
    """Step 11. The rule on main is the rule that the board test ran, with the plan's three differences: a push to
    main is allowed, the approvals list names crew-review-diff, and the merge list names the admin alone. The tool
    also sends enable_force_push as false, so that the read-back covers it."""
    assert run(world) == 0
    sent = world.server.repos[REPO]["sent"]
    assert {name for name in TESTED if sent[name] != TESTED[name]} == {
        "enable_push", "approvals_whitelist_username", "merge_whitelist_usernames"}
    assert (sent["enable_push"], sent["approvals_whitelist_username"], sent["merge_whitelist_usernames"]) == (
        True, [REVIEW], [ADMIN])
    assert set(sent) - set(TESTED) == {"enable_force_push"} and sent["enable_force_push"] is False
    assert sent == RULE and len(sent) == 13


@pytest.mark.parametrize("rule", ["a new rule", "a rule that is there", "a rule with a team on its merge list"])
def test_a_stored_rule_that_differs_stops_the_tool(world, rule):
    """Step 11. The server can drop a name from a rule's approvals list and still answer 201. The tool reads the
    rule back and compares each field, so a stored rule that differs stops it and the line names the fields, for a
    new rule and for one that was there. A rule with a team on its merge list stops it too: the tool sends no such
    field, and with it a role account could merge. The tool changes no rule and pushes nothing after that."""
    if rule == "a new rule":
        world.server.drop = REVIEW
    else:
        assert run(world) == 0
        world.server.repos[REPO]["rule"].update(
            {"merge_whitelist_teams": [SYNC]} if rule == "a rule with a team on its merge list" else
            {"approvals_whitelist_username": [], "required_approvals": 0})
    world.screen()
    requests, pushes = len(world.server.requests), len(world.pushes)
    assert run(world) == 1
    fields = {"a new rule": "approvals_whitelist_username",
              "a rule that is there": "approvals_whitelist_username, required_approvals",
              "a rule with a team on its merge list": "merge_whitelist_teams"}[rule]
    assert world.screen()[-2:] == [
        f"FAIL step 11: the stored rule on main (status 200) differs from the sent rule in: {fields}",
        "admin tokens: 1 found, 1 deleted"]
    assert [request["method"] for request in world.server.requests[requests:]
            if "branch_protections" in request["path"] and request["method"] != "GET"] == (
                ["POST"] if rule == "a new rule" else [])
    assert len(world.pushes) == pushes


def test_a_first_run_makes_the_13_labels_after_the_rule_and_before_the_first_role_token_read(world):
    """The label step. On a repository with no label the tool reads the label list in one call and then sends one
    POST for each of the 13 labels of the board, in the order of gitea.LABELS. A stage label goes with exclusive
    true and the color that ran in the board test, and needs/person with exclusive false and another color. The
    step comes after the read-back of the rule and before the first read with a role token."""
    assert run(world) == 0
    assert label_posts(world) == LABELS and [body["name"] for body in LABELS] == list(gitea.LABELS)
    start = world.events.index((ADMIN, "POST", f"{ITEM}/branch_protections"))
    assert world.events[start:start + 17] == [
        (ADMIN, "POST", f"{ITEM}/branch_protections"), (ADMIN, "GET", f"{ITEM}/branch_protections/main"),
        (ADMIN, "GET", f"{ITEM}/labels{PAGE}"), *[(ADMIN, "POST", f"{ITEM}/labels")] * 13, (BOARD, "GET", ITEM)]


def test_a_run_makes_each_label_that_the_repository_lacks_and_no_other(world):
    """The label step. Here the repository holds 5 of the 13 labels. The run sends 8 POST calls, one for each name
    that the list lacks, in the order of gitea.LABELS, and none for a name that is there. Its line has both counts,
    and the repository then holds each of the 13 names once."""
    assert run(world) == 0
    world.screen()
    there = ("stage/route", "stage/verify", "stage/ci", "stage/smoke", "needs/person")
    held = world.server.repos[REPO]["labels"]
    held[:] = [row for row in held if row["name"] in there]
    requests = len(world.server.requests)
    assert run(world) == 0
    made = label_posts(world, requests)
    assert len(made) == 8 and made == [body for body in LABELS if body["name"] not in there]
    assert "labels of the board: 8 made, 5 there" in world.screen()
    assert sorted(row["name"] for row in held) == sorted(gitea.LABELS)


def test_the_label_list_is_read_to_its_first_empty_page_and_a_label_on_page_2_is_not_made_again(world):
    """The label step. The tool reads the label list in pages of 50 rows, up to the first empty page. Here the
    repository holds 60 labels of a person, whose names sort before the names of the board, and stage/plan, which is
    row 61 of the list and so on its second page. The list costs three GET calls, for page 1, 2 and 3. The run makes
    the 12 other labels and no second stage/plan."""
    assert run(world) == 0
    world.screen()
    held = world.server.repos[REPO]["labels"]
    held[:] = [*(label(100 + number, f"area/{number:02d}", False) for number in range(60)),
               *(row for row in held if row["name"] == "stage/plan")]
    assert sorted(row["name"] for row in held).index("stage/plan") == 60
    requests = len(world.server.requests)
    assert run(world) == 0
    assert [request["path"] for request in world.server.requests[requests:]
            if request["method"] == "GET" and "/labels" in request["path"]] == [
        f"{ITEM}/labels?limit=50&page={page}" for page in (1, 2, 3)]
    assert label_posts(world, requests) == [body for body in LABELS if body["name"] != "stage/plan"]
    assert "labels of the board: 12 made, 1 there" in world.screen()


def test_a_label_with_another_name_is_not_read_and_does_not_stop_the_tool(world):
    """The label step. The tool reads the 13 names of gitea.LABELS in the label list and no other label, also none
    whose name starts with stage/. It compares the whole name, so stage/planning, which starts with the name
    stage/plan, is another label. It compares each letter as it is, so Stage/Plan is another label too. Here the
    repository holds none of the 13 and six labels of a person. Under a name of the board five of them would stop
    the tool: stage/custom is there two times and is not exclusive, stage/planning and Stage/Plan are not
    exclusive, and needs/people is exclusive. The run makes the 13 labels, counts no label of the person as there,
    ends with done and sends no other write to a label path."""
    assert run(world) == 0
    world.screen()
    world.server.repos[REPO]["labels"][:] = [label(21, "stage/custom", False), label(22, "stage/custom", False),
                                             label(23, "needs/people", True), label(24, "bug", False),
                                             label(25, "stage/planning", False), label(26, "Stage/Plan", False)]
    requests = len(world.server.requests)
    assert run(world) == 0
    lines = world.screen()
    assert lines[-1] == "done" and "labels of the board: 13 made, 0 there" in lines
    assert label_posts(world, requests) == LABELS
    assert [request["method"] for request in world.server.requests[requests:] if "/labels" in request["path"]] == [
        "GET", "GET", *["POST"] * 13]


# the 13 labels of the board as the rows that a label list holds after the tool made them
LABEL_ROWS = [label(number, body["name"], body["exclusive"], body["color"].lstrip("#"))
              for number, body in enumerate(LABELS, 1)]
# each case: the first page of the label list, and the text of the stop after `FAIL labels of the board: `. The list
# of each case lacks 11 or more of the 13 labels, so a run that went on would make them
LABEL_FAULTS = {
    "a stage label that is not exclusive": (
        [label(1, "stage/plan", False)], "stage/plan is there with another exclusive value"),
    "needs/person that is exclusive": (
        [label(1, "needs/person", True)], "needs/person is there with another exclusive value"),
    "a stage label with no exclusive value": (
        [{"id": 1, "name": "stage/plan", "color": "1d76db"}], "stage/plan is there with another exclusive value"),
    "needs/person with no exclusive value": (
        [{"id": 1, "name": "needs/person", "color": "d93f0b"}], "needs/person is there with another exclusive value"),
    "a stage label whose exclusive value is the number 1": (
        [label(1, "stage/plan", 1)], "stage/plan is there with another exclusive value"),
    "needs/person whose exclusive value is the number 0": (
        [label(1, "needs/person", 0)], "needs/person is there with another exclusive value"),
    "a stage label that is there twice": (
        [label(1, "stage/verify", True), label(2, "stage/verify", True)], "stage/verify is there 2 times"),
    "needs/person that is there three times": (
        [label(number, "needs/person", False) for number in (1, 2, 3)], "needs/person is there 3 times"),
    "a stage label that is there twice, first with another exclusive value": (
        [label(1, "stage/plan", False), label(2, "stage/plan", True)], "stage/plan is there 2 times"),
    "a row with no name": (
        [label(1, "stage/plan", True), {"id": 2, "color": "1d76db", "exclusive": True}],
        "a row of the label list has no usable name"),
    "a row whose name is no text": (
        [{"id": 1, "name": 7, "color": "1d76db", "exclusive": True}], "a row of the label list has no usable name"),
    "a row that is no object": (
        [label(1, "stage/plan", True), "stage/route"], "a row of the label list has no usable name"),
    "a row with no name before a stage label": (
        [{"id": 1, "color": "1d76db", "exclusive": True}, label(2, "stage/plan", True)],
        "a row of the label list has no usable name"),
    "a stage label that is not exclusive before a row with no name": (
        [label(1, "stage/plan", False), {"id": 2, "color": "1d76db", "exclusive": True}],
        "a row of the label list has no usable name"),
    "a stage label that is there twice before a row whose name is no text": (
        [label(1, "stage/verify", True), label(2, "stage/verify", True),
         {"id": 3, "name": 7, "color": "1d76db", "exclusive": True}], "a row of the label list has no usable name"),
    # the two stops for each of the 13 names. The first row of each list is a label of the board as the tool makes
    # it, under another name: the name before the wrong one in gitea.LABELS, or the last name for the first one
    **{f"{row['name']} that is there twice after another label of the board": (
        [LABEL_ROWS[number - 1], row, {**row, "id": 14}], f"{row['name']} is there 2 times")
       for number, row in enumerate(LABEL_ROWS)},
    **{f"{row['name']} with the other exclusive value after another label of the board": (
        [LABEL_ROWS[number - 1], {**row, "exclusive": not row["exclusive"]}],
        f"{row['name']} is there with another exclusive value") for number, row in enumerate(LABEL_ROWS)},
}


@pytest.mark.parametrize("fault", LABEL_FAULTS)
def test_a_label_list_that_the_tool_does_not_take_stops_it_before_the_first_label_post(world, fault):
    """The label step. The tool changes no label that it finds. So it stops at one of the 13 labels that is there
    more than once, and at one whose exclusive value is not the wanted one: true for a stage label and false for
    needs/person. A row with no exclusive value has neither. The number 1 is not true and the number 0 is not false:
    Python counts each of these pairs as equal, so a comparison by value would take a stage label with 1 and a
    needs/person with 0. The count of a name is tested before its exclusive value. Both are tested for each of the
    13 names. The text of the stop names the wrong label, and its count is the count of the rows with that name,
    also when the list holds another label of the board before it. The tool also stops at a row of the list that
    is no object or has no text as its name, because it cannot tell which label that row is. It reads each row for
    that, so such a row before a good one stops it too, and it reads the rows first: after a wrong label of the
    board the stop still has the text of the row. Each stop has its text after `FAIL labels of the board: `. It
    comes before the first label POST and the first push: the two reads of the list are the only calls on a label
    path. The line of the label step comes after the checks, so it is not on the screen: no line there starts with
    `labels of the board:`. The admin token is still deleted."""
    rows, text = LABEL_FAULTS[fault]
    world.server.give("GET", re.escape(f"{ITEM}/labels{PAGE}"), 200, rows)
    assert run(world) == 1
    lines = world.screen()
    assert lines[-2:] == [f"FAIL labels of the board: {text}", "admin tokens: 1 found, 1 deleted"]
    assert not any(line.startswith("labels of the board:") for line in lines)
    assert [request["method"] for request in world.server.requests if "/labels" in request["path"]] == ["GET", "GET"]
    assert world.pushes == []


@pytest.mark.parametrize("name", gitea.LABELS)
def test_a_label_post_that_the_server_refuses_stops_the_tool_at_that_call_also_for_a_later_name(world, name):
    """The label step. Each label POST must get 201, the first one and each later one: a run that went on after a
    refused create would say `13 made` for a repository that lacks a label. Here the repository has no label, and
    the server refuses the create of one of the 13 names and takes each other one. The tool stops at the POST of
    that name, with the line of a call that got another status than the wanted one, which does not name the label.
    Before that call it made each name that comes earlier in gitea.LABELS. After it, it sends no label POST, does
    not say the line of the label step and pushes nothing. The admin token is still deleted."""
    world.server.refused = name
    assert run(world) == 1
    lines, earlier = world.screen(), gitea.LABELS.index(name)
    assert lines[-2:] == [f"FAIL POST {ITEM}/labels gave status 403, want 201", "admin tokens: 1 found, 1 deleted"]
    assert label_posts(world) == LABELS[:earlier + 1]
    assert [row["name"] for row in world.server.repos[REPO]["labels"]] == list(gitea.LABELS[:earlier])
    assert not any(line.startswith("labels of the board:") for line in lines) and world.pushes == []


def test_a_label_of_the_board_with_another_color_does_not_stop_the_tool_and_gets_no_write(world):
    """The label step. The tool compares no color: the server gives a color back with no #, so each stored color
    differs from the sent text. Here stage/plan also has another color than the tool sends. The run ends with done.
    It sends the two reads of the label list and no write to a label path, and the label keeps its color."""
    assert run(world) == 0
    world.screen()
    plan = next(row for row in world.server.repos[REPO]["labels"] if row["name"] == "stage/plan")
    assert plan["color"] == "1d76db"
    plan["color"] = "ffffff"
    requests = len(world.server.requests)
    assert run(world) == 0
    lines = world.screen()
    assert lines[-1] == "done" and "labels of the board: 0 made, 13 there" in lines
    assert [request["method"] for request in world.server.requests[requests:] if "/labels" in request["path"]] == [
        "GET", "GET"]
    assert plan["color"] == "ffffff"


def test_role_tokens_go_to_one_file_each_with_the_tested_scopes(world):
    """Step 6. Each role account gets one token with the two scopes that the board test ran, under a name that is
    new in each run, and the token goes to one file. The admin token has all scopes and goes to no file. No part
    file stays, and on a system with file modes the folder is for its owner alone."""
    assert run(world) == 0
    calls = {call["key"]: call["args"] for call in world.docker.calls}
    for role in ROLES:
        (token,) = world.of(role)
        name = world.tokens[token]["name"]
        assert (config.GITEA_DIR / f"{role}.token").read_bytes() == f"{token}\n".encode()
        assert re.fullmatch(r"crew-\d{8}T\d{6}Z-[0-9a-f]{4}", name)
        assert calls[f"token {role}"] == [*IN, "gitea", "admin", "user", "generate-access-token", "--username", role,
                                          "--token-name", name, "--scopes", "write:repository,write:issue", "--raw"]
    assert calls[f"token {ADMIN}"][-7:] == ["--username", ADMIN, "--token-name", calls[f"token {ADMIN}"][-4],
                                            "--scopes", "all", "--raw"]
    assert re.fullmatch(r"setup-\d{8}T\d{6}Z-[0-9a-f]{4}", calls[f"token {ADMIN}"][-4])
    assert sorted(path.name for path in config.GITEA_DIR.iterdir()) == sorted(
        [*(f"{role}.token" for role in ROLES), "crew-owner.password", "token-digests"])
    if os.name != "nt":  # on Windows the file mode has no effect, and each file takes the access list of its folder
        assert stat.S_IMODE(config.GITEA_DIR.stat().st_mode) == 0o700
        assert {stat.S_IMODE(path.stat().st_mode) for path in config.GITEA_DIR.iterdir()} == {0o600}


def test_a_save_does_not_write_through_a_part_file_that_was_in_the_folder(tool, tmp_path):
    """Section 4.2. An entry <name>.part can be in the operator's Gitea folder before a save, with a mode that lets
    other accounts read it. A token that the tool wrote through that entry would be in place with that mode. So
    save() makes a part file of its own, new and with mode 0600: the entry keeps its bytes, the saved file holds
    the new text with mode 0600, and no part file of the save stays."""
    path, planted = tmp_path / f"{SYNC}.token", tmp_path / f"{SYNC}.token.part"
    planted.write_bytes(b"what was there before the save\n")
    planted.chmod(0o644)
    assert tool.save(path, "the new text\n") == path
    assert sorted(entry.name for entry in tmp_path.iterdir()) == [path.name, planted.name]
    assert (path.read_bytes(), planted.read_bytes()) == (b"the new text\n", b"what was there before the save\n")
    if os.name != "nt":  # on Windows the file mode has no effect
        assert [stat.S_IMODE(entry.stat().st_mode) for entry in (path, planted)] == [0o600, 0o644]


@pytest.mark.parametrize("target", ["a file outside the folder", "a missing file outside the folder"])
def test_a_save_does_not_follow_a_part_entry_that_is_a_link(tool, tmp_path, target):
    """Section 4.2. A write to an entry <name>.part that is a symbolic link goes to the link's target. save() opens
    no entry that was in the folder, so a file outside the folder keeps its bytes and a missing one stays missing:
    neither gets the new text, which can be a token or a password. The saved file is a plain file, because the tool
    moves its own part file into place and leaves the link where it was."""
    folder, outside = tmp_path / "gitea", tmp_path / "outside"
    folder.mkdir()
    kept = b"what was there before the save\n" if target == "a file outside the folder" else None
    if kept:
        outside.write_bytes(kept)
    path, planted = folder / f"{SYNC}.token", folder / f"{SYNC}.token.part"
    try:
        planted.symlink_to(outside)
    except OSError:
        pytest.skip("this machine cannot make links")
    assert tool.save(path, "the new text\n") == path
    assert (outside.read_bytes() if outside.exists() else None) == kept
    assert planted.is_symlink() and not path.is_symlink() and path.read_bytes() == b"the new text\n"


def test_a_save_makes_a_new_part_file_beside_the_file_and_leaves_none(tool, monkeypatch, tmp_path):
    """Section 4.2. The part file of a save is in the folder of the saved file, so the move into place stays in one
    folder. Its name starts with the name of the file and ends in .part, so a person who finds one after a killed
    run knows which file it was for. Each save has a part file with another name, also a second save of one file.
    After a save that works the folder holds the saved file and no part file."""
    parts, replace = [], os.replace

    def watched(part, path):
        parts.append(Path(part))
        replace(part, path)

    monkeypatch.setattr(os, "replace", watched)
    path = tmp_path / f"{SYNC}.token"
    for text in ("the first text\n", "the new text\n"):
        assert tool.save(path, text) == path and path.read_bytes() == text.encode()
    assert len(set(parts)) == 2 and {part.parent for part in parts} == {tmp_path}
    assert all(re.fullmatch(rf"{SYNC}\.token\..+\.part", part.name) for part in parts)
    assert [entry.name for entry in tmp_path.iterdir()] == [path.name]


def test_a_save_writes_the_text_in_utf_8(tool, monkeypatch, tmp_path):
    """Section 4.2. The saved file holds the text in UTF-8, whatever the encoding of the machine's locale is. The
    token files and the digest file hold ASCII text, so this test has a text with three characters outside ASCII.
    Where the locale is UTF-8, the bytes do not show a save that names no encoding, so the test also reads the
    encoding that save() asks for."""
    asked, real = [], os.fdopen

    def recorded(*args, **kwargs):
        asked.append(kwargs.get("encoding"))
        return real(*args, **kwargs)

    monkeypatch.setattr(os, "fdopen", recorded)
    text = "caf\u00e9 \u4e2d \U00010348\n"
    assert tool.save(tmp_path / f"{SYNC}.token", text).read_bytes() == text.encode("utf-8") and asked == ["utf-8"]


def test_a_save_whose_write_fails_leaves_no_part_file(tool, tmp_path):
    """Section 4.2. A write that fails ends the save before the move. Here the text has a character that UTF-8
    cannot hold, which stands in for a write that the system fails. save() removes its part file, which can hold a
    part of a token, and raises the error of the write. The folder stays empty."""
    with pytest.raises(UnicodeEncodeError):
        tool.save(tmp_path / f"{SYNC}.token", "a text with \ud800 in it\n")
    assert list(tmp_path.iterdir()) == []


def test_a_save_whose_move_and_removal_both_fail_raises_the_error_of_the_move(tool, monkeypatch, tmp_path):
    """Section 4.2. After a move that fails, save() removes its part file. When the system refuses that removal too,
    the caller gets the error of the move, which came first, and the part file stays in the folder. save() asks for
    the removal of that file once."""
    removals = []

    def refused(part, path):
        raise PermissionError("the move was refused")

    def in_use(part):
        removals.append(Path(part))
        raise PermissionError("the file is in use")

    monkeypatch.setattr(os, "replace", refused)
    monkeypatch.setattr(os, "unlink", in_use)
    with pytest.raises(PermissionError, match="the move was refused"):
        tool.save(tmp_path / f"{SYNC}.token", "the new text\n")
    left = list(tmp_path.iterdir())
    assert len(left) == 1 and re.fullmatch(rf"{SYNC}\.token\..+\.part", left[0].name) and removals == left


def test_a_save_in_a_folder_that_refuses_a_new_file_raises_after_one_open(tool, monkeypatch, tmp_path):
    """Section 4.2. A folder can refuse a new file, as one does whose access list denies it. save() opens its part
    file once and raises the error of that open, the same object. After such an error tempfile.mkstemp of Python
    3.11 and 3.12 tries a next name on Windows, up to 2,147,483,647 times. Here each open of a part file is refused,
    and a second open ends the test with another error. The one open asks for a new file for writing (O_WRONLY,
    O_CREAT and O_EXCL) with mode 0600."""
    opened, real, error = [], os.open, PermissionError(13, "Permission denied", "the part file")

    def refused(path, *args, **kwargs):
        if not str(path).endswith(".part"):
            return real(path, *args, **kwargs)
        opened.append((args, kwargs))
        if len(opened) > 1:
            raise AssertionError("save() opened a second part file")
        raise error

    monkeypatch.setattr(os, "open", refused)
    with pytest.raises(PermissionError) as caught:
        tool.save(tmp_path / f"{SYNC}.token", "the new text\n")
    assert caught.value is error
    assert opened == [((os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), {})] and list(tmp_path.iterdir()) == []


def test_a_save_whose_part_name_is_taken_raises_and_leaves_that_file(tool, monkeypatch, tmp_path):
    """Section 4.2. The name of the part file is random, and the open asks for a new file. Here a file of the folder
    has the name that save() draws. save() raises, and that file keeps its bytes and stays in the folder: the tool
    writes through no file that was there before, also when it draws that file's name."""
    monkeypatch.setattr(tool.secrets, "token_hex", lambda size: "0" * (2 * size))
    planted = tmp_path / f"{SYNC}.token.{'0' * 16}.part"
    planted.write_bytes(b"what was there before the save\n")
    with pytest.raises(FileExistsError):
        tool.save(tmp_path / f"{SYNC}.token", "the new text\n")
    assert [entry.name for entry in tmp_path.iterdir()] == [planted.name]
    assert planted.read_bytes() == b"what was there before the save\n"


@pytest.mark.parametrize("entry", ["a plain file", "a link to a file outside the folder"])
def test_a_setup_run_puts_no_secret_into_a_part_entry_that_was_in_the_folder(world, tmp_path, entry):
    """Steps 5 to 7. A setup run saves the password of crew-owner, the four role tokens and the digest file. Here
    the folder holds an entry <name>.part for each of the six names before the run: a plain file, or a link to a
    file outside the folder. The run ends with exit code 0. Each entry is still there, and each plain file and each
    link target holds what it held before the run, so none holds a token or the password. Each saved file is a
    plain file."""
    folder, outside = config.GITEA_DIR, tmp_path / "outside"
    names = [f"{OWNER}.password", *(f"{role}.token" for role in ROLES), "token-digests"]
    folder.mkdir()
    outside.mkdir()
    for name in names:
        holder = folder / f"{name}.part" if entry == "a plain file" else outside / name
        holder.write_bytes(b"what was there before the run\n")
        if entry != "a plain file":
            try:
                (folder / f"{name}.part").symlink_to(holder)
            except OSError:
                pytest.skip("this machine cannot make links")
    assert run(world) == 0
    assert sorted(path.name for path in folder.iterdir()) == sorted(names + [f"{name}.part" for name in names])
    held = {path.read_bytes() for path in [*folder.glob("*.part"), *outside.iterdir()]}
    assert held == {b"what was there before the run\n"}
    assert not any((folder / name).is_symlink() for name in names)


def test_a_second_run_makes_nothing(world):
    """A second run on a complete setup makes nothing that exists: no docker run, no account command, no role token
    command and no POST. The only requests that write are the ten PUT calls of step 10 and the delete of the run's
    admin token. The token files and the password file are the files of the first run."""
    assert run(world) == 0
    world.screen()
    folder = config.GITEA_DIR
    files = {path.name: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
             for path in folder.iterdir() if path.name != "token-digests"}
    digests = config.gitea_digests().read_bytes()
    docker, requests, pushes = len(world.docker.calls), len(world.server.requests), len(world.pushes)
    assert run(world) == 0
    assert world.keys(docker) == ["ps", "running", f"token {ADMIN}"]
    assert [(request["method"], request["path"]) for request in world.server.requests[requests:]
            if request["method"] != "GET"] == [
        *(("PUT", f"/teams/{number}/{what}") for number, name in enumerate(ROWS, 2)
          for what in (f"repos/ontofactory/{REPO}", f"members/{name}")), ("DELETE", f"/users/{ADMIN}/tokens/6")]
    assert len(world.pushes) == pushes and config.gitea_digests().read_bytes() == digests
    assert {path.name: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
            for path in folder.iterdir() if path.name != "token-digests"} == files
    assert world.screen() == [
        f"container {CONTAINER}: there", "Gitea 28.5.0 answers on http://127.0.0.1:3900",
        *(f"account {role}: there" for role in ROLES), f"account {OWNER}: there",
        *(f"token of {role}: there" for role in ROLES), f"token digests: written to {folder / 'token-digests'}",
        "organization ontofactory: there", f"repository ontofactory/{REPO}: there",
        *(f"team {name}: there" for name in ROWS), "rule on main: there, 13 of 13 fields equal",
        "labels of the board: 0 made, 13 there",
        f"role tokens: each of the 4 reads ontofactory/{REPO}", "main: there", "admin tokens: 1 found, 1 deleted",
        "done"]


@pytest.mark.parametrize("answer", [204, 403])
def test_a_lost_token_file_of_an_old_account_deletes_its_tokens_first(world, answer):
    """Step 6. The token file is the only copy of a token. When the file of an account that was there is gone, the
    tool deletes each token of that account with the admin's Basic header and then makes one new token for it. A
    delete that the server refuses stops the tool before it makes a token."""
    assert run(world) == 0
    world.screen()
    (old,) = world.of(AUTHOR)
    path = config.GITEA_DIR / f"{AUTHOR}.token"
    path.unlink()
    if answer != 204:
        world.server.give("DELETE", f"/users/{AUTHOR}/tokens/[0-9]+", answer, {"message": "refused"})
    start = len(world.events)
    code = run(world)
    events = world.events[start:]
    wanted = [(ADMIN, "GET", f"/users/{AUTHOR}/tokens{PAGE}"), (ADMIN, "GET", f"/users/{AUTHOR}/tokens{PAGE_2}"),
              (ADMIN, "DELETE", f"/users/{AUTHOR}/tokens/{world.tokens[old]['id']}")]
    position = events.index(wanted[0])
    assert events[position:position + 3] == wanted
    assert {request["form"] for request in world.server.requests if f"/users/{AUTHOR}/tokens" in request["path"]} == {
        "Basic"}
    made = [event[1] for event in events if event[0] == "docker" and event[1].startswith("token ")]
    if answer == 204:
        (new,) = world.of(AUTHOR)
        assert code == 0 and events[position + 3] == ("docker", f"token {AUTHOR}")
        assert made == [f"token {ADMIN}", f"token {AUTHOR}"] and new != old
        assert path.read_bytes() == f"{new}\n".encode()
        assert config.gitea_digests().read_text(encoding="utf-8").split() == [
            digest(world.of(role)[0]) for role in ROLES]
    else:
        assert code == 1 and made == [f"token {ADMIN}"] and not path.exists()
        assert world.screen()[-2:] == [f"FAIL step 6: the delete of an old token of {AUTHOR} gave status 403, want 204",
                                       "admin tokens: 1 found, 1 deleted"]


@pytest.mark.parametrize("files", ["the files of the first run", "a file that holds no token"])
def test_a_kept_token_file_does_not_count_for_an_account_that_the_run_made(world, files):
    """Step 6. After the data volume is removed, each role account is new and has no token on the server, so a
    token file that was kept fits no account. Here a complete run is followed by one run on a new server, with the
    files of the first run in the folder. That run makes a new token for each role and writes it over the kept
    file. It ends with done: each token file holds the one token that the server knows for its role, and the digest
    file holds the four new digests. The tool does not read the kept file of an account that it made, so a file
    that holds no token does not stop the run."""
    assert run(world) == 0
    world.screen()
    old = [world.of(role)[0] for role in ROLES]
    if files == "a file that holds no token":
        (config.GITEA_DIR / f"{BOARD}.token").write_text("not a token\n", encoding="utf-8")
    for row in world.tokens.values():  # the new server knows no token of the old one
        row["live"] = False
    world.server, world.docker.running = FakeServer(world), None
    world.patch.setattr(gitea, "_OPEN", world.server)
    assert run(world) == 0
    lines, folder = world.screen(), config.GITEA_DIR
    assert lines[-1] == "done" and [line for line in lines if line.startswith("token of ")] == [
        f"token of {role}: written to {folder / f'{role}.token'}" for role in ROLES]
    for role, kept in zip(ROLES, old):
        (token,) = world.of(role)
        assert token != kept and (folder / f"{role}.token").read_bytes() == f"{token}\n".encode()
    assert config.gitea_digests().read_text(encoding="utf-8").split() == [digest(world.of(role)[0]) for role in ROLES]


def test_a_rotation_that_fails_partway_leaves_no_live_token_without_its_digest(world):
    """Step 6. The runner knows a token only by its digest. Here the four token files are gone and the token command
    of the second role fails. The tool deletes the old tokens of each of the four roles before it makes the first
    new one, so after the run the one live role token on the server is the new token of the first role, and the
    digest file holds its digest."""
    assert run(world) == 0
    world.screen()
    old = [world.of(role)[0] for role in ROLES]
    for role in ROLES:
        (config.GITEA_DIR / f"{role}.token").unlink()
    world.docker.force[f"token {SYNC}"] = [(1, "", "Command error: the token was not made\n")]
    start = len(world.events)
    assert run(world) == 1
    events = world.events[start:]
    deletes = [at for at, event in enumerate(events) if event[1] == "DELETE" and event[2].split("/")[2] in ROLES]
    assert len(deletes) == 4 and deletes[-1] < events.index(("docker", f"token {BOARD}"))
    (new,) = world.of(BOARD)
    assert new not in old and [world.of(role) for role in ROLES[1:]] == [[], [], []]
    assert config.gitea_digests().read_bytes() == f"{digest(new)}\n".encode()
    assert world.screen()[-2:] == [
        f"FAIL step 6: the token command for {SYNC} failed (exit 1): Command error: the token was not made",
        "admin tokens: 1 found, 1 deleted"]


@pytest.mark.parametrize("mode", [(), ("--check",)])
def test_a_token_file_that_does_not_hold_a_token_stops_the_tool(world, mode):
    """Step 6. A token file with another content than 40 lower-case hex characters stops the tool, in both modes.
    The line names the file and holds no part of its content."""
    assert run(world) == 0
    world.screen()
    path = config.GITEA_DIR / f"{BOARD}.token"
    path.write_text("not a token " + world.of(SYNC)[0][:39] + "\n", encoding="utf-8")
    assert run(world, *mode) == 1
    lines = world.screen()
    assert f"FAIL {path.name} does not hold 40 lower-case hex characters: delete {path} and run again" in lines
    assert "not a token" not in "\n".join(lines) and world.of(SYNC)[0][:39] not in "\n".join(lines)


def test_the_owner_password_goes_to_a_file_and_only_its_path_is_printed(world):
    """Step 5. The first password of the person's account goes to a file in the operator's Gitea folder, and the
    tool prints the path of that file. It prints no password. The password of the admin account is kept nowhere:
    its command and the commands of the four Bot accounts run with their stdout dropped."""
    assert run(world) == 0
    password, path = world.docker.passwords[OWNER], config.GITEA_DIR / "crew-owner.password"
    assert "'" in password and path.read_bytes() == f"{password}\n".encode()
    lines = world.screen()
    assert f"the first password of {OWNER} is in {path}. Delete the file after the first sign-in" in lines
    assert not any(value in line for value in world.docker.passwords.values() for line in lines + world.lines)
    create = [*IN, "gitea", "admin", "user", "create"]
    calls = {call["key"]: (call["args"], call["stdout"]) for call in world.docker.calls
             if call["key"].startswith("create ")}
    assert calls == {
        f"create {ADMIN}": ([*create, "--username", ADMIN, "--email", f"{ADMIN}@example.invalid", "--admin",
                             "--random-password", "--must-change-password=false"], False),
        **{f"create {role}": ([*create, "--user-type", "bot", "--username", role, "--email",
                               f"{role}@example.invalid"], False) for role in ROLES},
        f"create {OWNER}": ([*create, "--username", OWNER, "--email", f"{OWNER}@example.invalid",
                             "--random-password", "--must-change-password=true"], True)}
    assert world.server.accounts == {
        ADMIN: {"type": "User", "admin": True}, **{role: {"type": "Bot", "admin": False} for role in ROLES},
        OWNER: {"type": "User", "admin": False}}


def test_an_owner_account_with_no_password_line_stops_the_tool(world):
    """Step 5. When the account command ends with code 0 and prints no password line, the account exists and nobody
    knows its password. The tool stops and runs the delete command for the account, so that the next run makes it
    again. It says both, writes no file and prints no part of stdout."""
    play = world.docker.play

    def no_line(key, args, env):
        code, out, err = play(key, args, env)
        return code, out.partition("\n")[2] if key == f"create {OWNER}" else out, err  # without the first line

    world.docker.play = no_line
    assert run(world) == 1
    lines = world.screen()
    assert lines[-3:] == [
        f"FAIL step 5: the account command for {OWNER} printed no password line",
        f"step 5: the password of {OWNER} was not saved, and the delete command for the account gave exit code 0",
        "admin tokens: 1 found, 1 deleted"]
    assert "successfully created" not in "\n".join(lines + world.lines)
    assert not (config.GITEA_DIR / "crew-owner.password").exists() and OWNER not in world.server.accounts


@pytest.mark.parametrize("fault", ["a move that the system refuses", "Ctrl-C at the move"])
def test_an_owner_account_whose_password_was_not_saved_is_deleted_and_made_again(world, fault):
    """Step 5. The account command makes the account before the tool saves its password. Here the first run cannot
    move crew-owner.password into place, or Ctrl-C comes there. It removes the part file of that save: the name of a
    part file is new in each run, so no later run would remove one that stays. It runs the delete command for the
    account that it made, with stdout dropped, says the exit code of that command and ends with exit code 1. An
    account that stays would read as `there` in the next run, with a password that nobody has. The second run makes
    the account again: the file holds the password that the server has now, and no part file stays."""
    replace = os.replace

    def refused(source, target):
        if Path(target).name == "crew-owner.password":
            raise KeyboardInterrupt() if fault == "Ctrl-C at the move" else PermissionError("the move was refused")
        replace(source, target)

    world.patch.setattr(os, "replace", refused)
    assert run(world) == 1
    first, last = world.docker.passwords[OWNER], world.docker.calls[-1]
    assert world.screen()[-3:] == [
        f"step 5: the password of {OWNER} was not saved, and the delete command for the account gave exit code 0",
        "admin tokens: 1 found, 1 deleted",
        "FAIL interrupted" if fault == "Ctrl-C at the move" else "FAIL PermissionError: the move was refused"]
    assert (last["args"], last["stdout"]) == ([*IN, "gitea", "admin", "user", "delete", "--username", OWNER], False)
    assert OWNER not in world.server.accounts
    assert list(config.GITEA_DIR.iterdir()) == []  # the save that failed left no part file
    world.patch.setattr(os, "replace", replace)
    assert run(world) == 0
    password, lines = world.docker.passwords[OWNER], world.screen()
    assert f"account {OWNER}: made" in lines and password != first
    assert (config.GITEA_DIR / "crew-owner.password").read_bytes() == f"{password}\n".encode()
    assert not list(config.GITEA_DIR.glob("*.part")) and first not in "\n".join(lines + world.lines)


@pytest.mark.parametrize("ending, code, error", [
    ("the command's own error", 1, None),
    ("docker ran to no end", None, "docker did not run to its end (TimeoutExpired)"),
    ("an error of docker", 1, "error during connect: the daemon went away")])
def test_a_failed_owner_account_command_deletes_only_an_account_that_can_be_of_this_run(world, ending, code, error):
    """Step 5. The read of crew-owner gives 404. The account command's own error is exit code 1 with `Command
    error:` on stderr, and it comes before the command makes an account. Here another process made the account
    after the read: the tool runs no delete command, and that account stays. With no exit code docker did not run to
    its end, and with exit code 1 and another text docker failed. In both the command can have made the account.
    Here it did, and the tool runs the delete command."""
    play = world.docker.play

    def create(key, args, env):
        if key != f"create {OWNER}":
            return play(key, args, env)
        if error is None:
            world.server.accounts[OWNER] = {"type": "User", "admin": False}  # the other process
            return play(key, args, env)  # the user exists already
        play(key, args, env)
        return code, "", error

    world.docker.play = create
    assert run(world) == 1
    lines = world.screen()
    assert not (config.GITEA_DIR / "crew-owner.password").exists()
    if error is None:
        assert lines[-2:] == [f"FAIL step 5: the account command for {OWNER} failed (exit 1): Command error: "
                              f"CreateUser: user already exists [name: {OWNER}]", "admin tokens: 1 found, 1 deleted"]
        assert f"delete {OWNER}" not in world.keys() and OWNER in world.server.accounts
    else:
        assert lines[-3:] == [
            f"FAIL step 5: the account command for {OWNER} failed (exit {code}): {error}",
            f"step 5: the password of {OWNER} was not saved, and the delete command for the account gave exit code 0",
            "admin tokens: 1 found, 1 deleted"]
        assert world.keys()[-1] == f"delete {OWNER}" and OWNER not in world.server.accounts


@pytest.mark.parametrize("account, step, stderr", [
    (OWNER, 5, "more than 300 characters"), (OWNER, 5, "less than 300 characters"), (OWNER, 5, "empty"),
    (OWNER, 5, "two lines"), (BOARD, 4, "more than 300 characters"), (ADMIN, 3, "more than 300 characters")])
def test_an_account_command_that_fails_prints_no_stdout(world, account, step, stderr):
    """Section 4.2. An account command prints its password line before it makes the account, so a failed command
    can hold a password too. The tool reports a failed one with its step, its exit code and the first 300 characters
    of stderr as one line, and with no stdout: also not after a stderr that is shorter than the cut, and not in
    place of an empty one. For the owner's account it writes no password file. After an error text of the command
    it runs no delete command: the command's own error comes before it makes the account. After an empty stderr the
    tool cannot tell, and its delete command finds no account and gives 1. The account commands of the admin and of
    a role run with their stdout dropped, so no password line reaches the tool there."""
    password = "Zz9'" + digest("a failed command")[:8]
    error = {"more than 300 characters": "Command error: " + "the account was not made. " * 20,
             "less than 300 characters": "Command error: the account was not made.\n", "empty": "",
             "two lines": "Command error: the account\nwas not made.\n"}[stderr]
    world.docker.force[f"create {account}"] = [(1, f"generated random password is '{password}'\n", error)]
    assert run(world) == 1
    lines = world.screen()
    fail = f"the account command for {account} failed (exit 1): {' '.join(error.split())[:300]}"
    if account == ADMIN:  # step 3 runs the account command after a failed token command, and reports both
        fail = (f"the token command for {ADMIN} failed (exit 1): Command error: user does not exist [uid: 0, name: "
                f"{ADMIN}]; then {fail}")
    assert f"FAIL step {step}: {fail}" in lines and (len(error.strip()) > 300) == (stderr == "more than 300 characters")
    assert not (config.GITEA_DIR / "crew-owner.password").exists() and world.of(ADMIN) == []
    kept = [call["stdout"] for call in world.docker.calls if call["key"] == f"create {account}"]
    if account == OWNER:  # the one account command whose stdout the tool reads
        text = "\n".join(lines + world.lines)
        assert kept == [True] and "generated random password" not in text and password not in text
        deleted = [f"step 5: the password of {OWNER} was not saved, and the delete command for the account gave "
                   "exit code 1"] * (stderr == "empty")
        assert lines[-2 - len(deleted):-1] == [f"FAIL step {step}: {fail}", *deleted]
        assert (f"delete {OWNER}" in world.keys()) == (stderr == "empty")
    else:
        assert kept == [False]


@pytest.mark.parametrize("start, kept", [(280, 320), (261, 301), (299, 339), (260, 300), (300, 300), (None, 300)])
def test_a_failed_command_shows_no_part_of_a_secret_that_lies_across_the_cut_of_stderr(world, start, kept):
    """Section 4.2. A FAIL line keeps the first 300 characters of the stderr of a failed command, and the mask knows
    whole values only. Here the token command of crew-author fails, and its stderr holds the kept token of crew-sync
    from the character `start` on. A token that starts before the cut and ends after it stays whole in the line, so
    the screen has *** in its place and no 8 characters of it. The list said holds the token, which check 14 looks
    for. A token that ends at the cut or starts at it moves no cut, and a stderr of 400 characters with no secret
    is cut at 300, as before."""
    assert run(world) == 0
    world.screen()
    token, text = world.of(SYNC)[0], "Command error: " + "z" * 385
    error = text if start is None else text[:start] + token + text[start:]
    (config.GITEA_DIR / f"{AUTHOR}.token").unlink()
    world.docker.force[f"token {AUTHOR}"] = [(1, "", error)]
    assert run(world) == 1
    lines, fail = world.screen(), f"FAIL step 6: the token command for {AUTHOR} failed (exit 1): "
    assert lines[-2:] == [fail + error[:kept].replace(token, "***"), "admin tokens: 1 found, 1 deleted"]
    assert world.lines[-2] == fail + error[:kept] and len(text) == 400
    assert not any(token[at:at + 8] in "\n".join(lines) for at in range(33))


@pytest.mark.parametrize("account, step", [(ADMIN, 3), (SYNC, 6)])
def test_a_token_that_fails_the_shape_test_is_not_printed(world, account, step):
    """Section 4.2. A token command that exits 0 has its token in stdout before the mask knows it. When the last line
    of stdout is not a token of 40 lower-case hex characters, as without --raw, the tool stops with the step and
    prints no part of stdout. The server has made that token, and the run does not delete it, which is a limit of
    the tool. The tool has no client for an admin token that it could not read, so the token stays live until the
    next run deletes each admin token. A role token with no file stays live until the next run, which finds the
    account there and deletes its tokens."""
    world.docker.wordy = account
    assert run(world) == 1
    lines = world.screen()
    assert (f"FAIL step {step}: the token command for {account} printed no token of 40 lower-case hex characters"
            in lines)
    (token,) = world.of(account)
    text = "\n".join(lines + world.lines)
    assert token not in text and token[-8:] not in text and "successfully created" not in text
    assert not (config.GITEA_DIR / f"{SYNC}.token").exists()
    assert ("admin tokens: 1 found, 1 deleted" in lines) == (account == SYNC)  # the role case ends its admin token
    assert world.of(ADMIN) == ([token] if account == ADMIN else [])
    world.docker.wordy = None
    assert run(world) == 0
    lines = world.screen()
    assert token not in world.of(account) and world.of(ADMIN) == []
    if account == ADMIN:
        assert "admin tokens: 2 found, 2 deleted" in lines
    else:
        assert (config.GITEA_DIR / f"{SYNC}.token").read_text(encoding="utf-8").split() == world.of(SYNC)


@pytest.mark.parametrize("secret", ["a role token", "its Basic pair", "the admin token", "the owner password",
                                    "the key"])
def test_an_unexpected_error_is_reported_through_say(world, secret):
    """Section 4.2. An error that the tool did not expect goes through the mask too. A helper raises RuntimeError
    with a secret of the run in its text: the screen has *** in its place and no traceback, the exit code is 1, and
    the admin token is deleted first. The list said holds the line before its mask, which check 14 reads."""
    values = []

    def broken(args, cwd):
        token, docker = world.of(SYNC)[0], world.docker
        values.append({"a role token": token, "its Basic pair": basic(token), "the admin token": world.of(ADMIN)[0],
                       "the owner password": docker.passwords[OWNER], "the key": docker.variables[KEY]}[secret])
        raise RuntimeError(f"git broke near {values[0]}")

    world.fake_git = broken
    assert run(world) == 1
    lines = world.screen()
    assert lines[-2:] == ["admin tokens: 1 found, 1 deleted", "FAIL RuntimeError: git broke near ***"]
    assert values[0] not in "\n".join(lines) and world.of(ADMIN) == []
    assert world.lines[-1] == f"FAIL RuntimeError: git broke near {values[0]}"


def test_ctrl_c_ends_the_run_with_one_fail_line_and_no_text_of_an_error_that_was_on_its_way(world):
    """Section 4.2. Ctrl-C ends the run with the line `FAIL interrupted` and exit code 1, and no traceback. Here git
    raises an error with a role token in its text, and Ctrl-C comes in step 14, which runs in finally. A traceback
    of Python would hold the text of the first error, which went through no mask. The token is in no line of the
    screen and in no line of said, and nothing is on stderr."""
    def broken(args, cwd):
        raise RuntimeError(f"git broke near {world.of(SYNC)[0]}")

    world.fake_git = broken
    world.server.give("GET", f"/users/{ADMIN}/tokens.*", KeyboardInterrupt())
    assert run(world) == 1
    lines = world.screen()  # screen() fails on a text on stderr
    assert lines[-1] == "FAIL interrupted" and world.of(SYNC)[0] not in "\n".join(lines + world.lines)
    assert [line for line in lines if line.startswith("FAIL")] == ["FAIL interrupted"]
    assert world.events[-2:] == [(ADMIN, "GET", f"{ITEM}/branches/main"),  # the last call before git, in step 12
                                 (ADMIN, "GET", f"/users/{ADMIN}/tokens{PAGE}")]


def test_no_secret_is_in_the_output_the_call_records_or_an_argument_list(world):
    """A first run and a check run. No token, no Basic pair, no password, no key, no value of the settings file and
    no last 8 characters of a token, which a row of a token list holds, is on the screen, in a line before its
    mask, in an argument list of docker or git, in a push record, in a call record or in a path or a body of a
    request. The one variable that the tool gives to a child process is the key, to docker run."""
    code, lines = check_run(world)
    assert code == 0 and lines[-1] == "PASS" and "***" not in "\n".join(world.lines)
    texts = {"a line": world.lines, "an argument list of docker": [call["args"] for call in world.docker.calls],
             "an argument list of git": world.git_calls, "a push record": world.pushes,
             "a call record": [client.calls for client in world.clients] + [world.tool.calls],
             "a request": world.server.requests + world.script.requests}
    assert len(world.clients) == 11 and len(world.tool.calls) == 12
    for value in secrets(world):
        for where, text in texts.items():
            assert value not in str(text), f"a secret is in {where}"
    assert [call["env"] for call in world.docker.calls if call["env"]] == [[KEY]]


def test_the_first_push_is_by_crew_sync_from_the_origin_ref(world):
    """Step 12. The first push of main is the commit of the checkout's origin ref of [project] default_branch,
    pushed with the token of crew-sync, the one role with write access to code. The tool runs no fetch, and it reads
    the branch back after the push."""
    configure(world.repo, branch="trunk")
    assert run(world) == 0
    assert world.git_calls == [
        (["rev-parse", "--verify", "--quiet", "refs/remotes/origin/trunk^{commit}"], str(world.repo))]
    assert world.pushes == [(SYNC, REPO, "origin:refs/heads/main", ())] and world.clones == [str(world.repo)]
    position = world.events.index((SYNC, "PUSH", "origin:refs/heads/main"))
    assert world.events[position - 2:position + 2] == [
        (ADMIN, "GET", f"{ITEM}/branches/main"), ("git", "rev-parse"), (SYNC, "PUSH", "origin:refs/heads/main"),
        (ADMIN, "GET", f"{ITEM}/branches/main")]
    assert world.server.repos[REPO]["branch"] == commit("origin")
    assert f"main: pushed {commit('origin')[:12]}" in world.screen()


ORIGINS = {"no origin ref": (1, "", ""), "an origin ref with an empty answer": (0, "\n", ""),
           "a checkout that is no repository": (128, "", "fatal: not a git repository"),
           "no git": (None, "", "git is not on PATH")}  # the answers of the rev-parse of step 12
NO_COMMIT = "step 12: <checkout> has no commit at refs/remotes/origin/main: fetch it and run again"


@pytest.mark.parametrize("fault, text", [
    ("no origin ref", NO_COMMIT), ("an origin ref with an empty answer", NO_COMMIT),
    ("a checkout that is no repository",
     "step 12: git rev-parse in <checkout> failed (exit 128): fatal: not a git repository"),
    ("no git", "step 12: git rev-parse in <checkout> failed (exit None): git is not on PATH"),
    ("a refused push", f"step 12: the push of main by crew-sync gave 1: {ONE_LINE}"),
    ("a push that ran to the time limit", f"step 12: the push of main by crew-sync gave None: {ONE_LINE}"),
    ("a push that did not arrive", f"step 12: GET {ITEM}/branches/main after the push gave status 404, want 200")])
def test_a_first_push_that_fails_or_does_not_arrive_stops_the_tool(world, fault, text):
    """Step 12. A checkout with no origin ref, a push that git ends with another code than 0, a push that runs to
    the time limit and a push after which the server has no main each stop the tool with the reason. A rev-parse
    that fails for another cause than a missing ref, in a folder that is no repository or with no git, stops the
    tool with git's code and text, and that line does not say to fetch. The seven lines that git prints for a refused
    push are one line on the screen: screen() fails on a line without the tool's prefix."""
    if fault in ORIGINS:
        world.origin = ORIGINS[fault]
    elif fault == "a push that did not arrive":
        world.lost = True
    else:
        world.push_table[(SYNC, "origin:refs/heads/main", ())] = 1 if fault == "a refused push" else None
    assert run(world) == 1
    assert world.screen()[-2:] == ["FAIL " + text.replace("<checkout>", str(world.repo)),
                                   "admin tokens: 1 found, 1 deleted"]
    assert len(world.pushes) == (0 if fault in ORIGINS else 1)


@pytest.mark.parametrize("unknown", ["one kept token", "each of the four kept tokens"])
def test_a_refused_role_token_is_reported_before_the_first_push(world, unknown):
    """Step 13, which runs before step 12. Each role reads the repository with its token, which is the one test that
    a kept token file still fits the server. A server that no longer knows a kept token gets no push: the tool reads
    with each of the four tokens and stops once, with each refused role and the folder of the token files."""
    assert run(world) == 0
    world.screen()
    refused = (AUTHOR,) if unknown == "one kept token" else ROLES
    for role in refused:
        world.tokens[world.of(role)[0]]["live"] = False
    world.server.repos[REPO]["branch"] = None  # no main on the server: a run that went on would push it
    pushes = len(world.pushes)
    assert run(world) == 1
    names = ", ".join(f"{role} (status 401)" for role in refused)
    assert world.screen()[-2:] == [
        f"FAIL the server refused the token of {names}: delete the token file of each in {config.GITEA_DIR} and run "
        "again", "admin tokens: 1 found, 1 deleted"]
    assert len(world.pushes) == pushes and all((config.GITEA_DIR / f"{role}.token").exists() for role in ROLES)
    assert [event for event in world.events if event[1:] == ("GET", ITEM)][-4:] == [
        (role, "GET", ITEM) for role in ROLES]


def test_a_role_read_that_the_server_fails_is_not_reported_as_a_refused_token(world):
    """Step 13. A status of 401, 403 or 404 shows a token that the server does not know or that does not read the
    repository. Here the read of crew-board gets 500, which shows neither. The tool stops with the call and its
    status, and it does not tell the person to delete a token file."""
    assert run(world) == 0
    world.screen()
    play = world.server.play
    world.server.play = lambda who, *rest: (500, {"message": "the server broke"}) if who == BOARD else play(who, *rest)
    world.server.repos[REPO]["branch"] = None  # no main on the server: a run that went on would push it
    pushes = len(world.pushes)
    assert run(world) == 1
    lines = world.screen()
    assert lines[-2:] == [f"FAIL step 13: GET {ITEM} with the token of {BOARD} gave status 500, want 200",
                          "admin tokens: 1 found, 1 deleted"]
    assert len(world.pushes) == pushes and not any("delete the token file" in line for line in lines)


@pytest.mark.parametrize("ending", ["a clean run", "a stop", "an error", "Ctrl-C"])
def test_the_admin_token_is_deleted_at_the_end_also_after_a_failure(world, ending):
    """Section 4.4. A run ends with the delete of each token of the admin account, also the tokens that killed runs
    left, after a clean run, a stop, an error and Ctrl-C. The token of the run signs the deletes, so it goes last,
    and the last call shows that the server refuses it. Ctrl-C ends the run with the line `FAIL interrupted` and
    exit code 1, after those deletes."""
    assert run(world) == 0
    world.screen()
    old = [world.tokens[world.token(ADMIN, f"setup-killed-{number}", ["all"])]["id"] for number in (1, 2)]
    if ending == "a stop":
        world.server.repos[REPO]["rule"]["required_approvals"] = 2
    elif ending != "a clean run":
        world.server.give("GET", ITEM, RuntimeError("the server broke") if ending == "an error" else
                          KeyboardInterrupt())
    start = len(world.events)
    assert run(world) == (0 if ending == "a clean run" else 1)
    events = world.events[start:]
    assert [event for event in events if event[1] == "DELETE"] == [
        (ADMIN, "DELETE", f"/users/{ADMIN}/tokens/{number}") for number in (old[1], old[0], old[1] + 1)]
    assert events[-1] == (ADMIN, "GET", "/version") and world.of(ADMIN) == []
    lines = world.screen()
    assert "admin tokens: 3 found, 3 deleted" in lines and ("done" in lines) == (ending == "a clean run")
    assert ("FAIL RuntimeError: the server broke" in lines) == (ending == "an error")
    assert (lines[-1] == "FAIL interrupted") == (ending == "Ctrl-C")


@pytest.mark.parametrize("fault, status", [("the delete is refused", 403), ("the list is refused", 401),
                                           ("the token still works", 200)])
def test_a_failed_admin_delete_is_reported_and_exits_1(world, fault, status):
    """Section 4.4. When the tool cannot delete its admin token, or the server still takes the token after the
    delete, the last line says that the admin tokens were not all deleted, with the name of the run's token and the
    first status that was not the wanted one, and the exit code is 1."""
    if fault == "the list is refused":
        world.server.give("GET", f"/users/{ADMIN}/tokens.*", 401, {"message": "auth required"})
    else:  # 204 from a server that keeps the token, for a token that still works
        world.server.give("DELETE", f"/users/{ADMIN}/tokens/[0-9]+", 403 if status == 403 else 204)
    assert run(world) == 1
    lines = world.screen()
    name = world.tokens[world.of(ADMIN)[0]]["name"]
    assert lines[-2:] == [f"main: pushed {commit('origin')[:12]}",
                          f"FAIL the admin tokens were not all deleted (the token of this run is {name}; the first "
                          f"status that was not the wanted one is {status}): run the tool again, which deletes each "
                          "token of the admin account"]


@pytest.mark.parametrize("answer, status", [("a refusal", 403), ("no answer", None)])
def test_a_failed_delete_of_an_old_admin_token_does_not_end_the_deletes(world, answer, status):
    """Section 4.4. The delete of the first of three admin tokens fails: the server refuses it, or the connection
    ends before an answer. The tool sends the other two deletes all the same, the one of the run's own token last,
    so that the run's token does not stay live behind the failed one. The last line has the name of the run's token
    and the first status that was not 204, which is None for a call with no answer, and the exit code is 1."""
    assert run(world) == 0
    world.screen()
    old = [world.tokens[world.token(ADMIN, f"setup-killed-{number}", ["all"])]["id"] for number in (1, 2)]
    world.server.give("DELETE", f"/users/{ADMIN}/tokens/{old[1]}", status or ConnectionResetError("reset"),
                      {"message": "refused"})
    start = len(world.events)
    assert run(world) == 1
    assert [event for event in world.events[start:] if event[1] == "DELETE"] == [
        (ADMIN, "DELETE", f"/users/{ADMIN}/tokens/{number}") for number in (old[1], old[0], old[1] + 1)]
    assert [world.tokens[token]["id"] for token in world.of(ADMIN)] == [old[1]]
    name = next(row["name"] for row in world.tokens.values() if row["id"] == old[1] + 1)
    assert world.screen()[-1] == (
        f"FAIL the admin tokens were not all deleted (the token of this run is {name}; the first status that was not "
        f"the wanted one is {status}): run the tool again, which deletes each token of the admin account")


def test_the_digest_file_holds_the_sha256_of_each_role_token(world):
    """Step 7. The digest file has one line for each role, in the order of the roles: the sha256 of the role's 40
    token characters. The runner reads it in place of a token. A setup run that gets as far as this step writes it,
    also when the run made no role token: when the file is missing, and over a file that is there with other
    content, which is what the FAIL line of a check run's digest stop tells a person to do. Here that content is an
    empty file, the digest of no role token, the line of the first role alone, and four digests of other tokens."""
    assert run(world) == 0
    path = config.gitea_digests()
    wanted = "".join(digest(world.of(role)[0]) + "\n" for role in ROLES).encode()
    assert path == config.GITEA_DIR / "token-digests" and path.read_bytes() == wanted
    path.unlink()
    assert run(world) == 0 and path.read_bytes() == wanted
    for other in (b"", digest("no role token").encode() + b"\n", wanted.splitlines(keepends=True)[0],
                  "".join(digest(f"{number:040x}") + "\n" for number in range(4)).encode()):
        path.write_bytes(other)
        assert run(world) == 0 and path.read_bytes() == wanted


def test_the_digest_of_a_new_token_is_on_disk_before_its_token_file(world, monkeypatch):
    """Step 6. The runner knows a token only by its digest, so no token file is on disk before the digest file
    holds its digest. Here the token command of the second role fails: the digest file holds the digest of the
    first new token, the first token file is there, and no part file stays."""
    world.docker.force[f"token {SYNC}"] = [(1, "", "Command error: the token was not made\n")]
    moved, replace = [], os.replace

    def watched(source, target):
        if Path(target).suffix == ".token":
            token, digests = Path(source).read_text(encoding="utf-8").strip(), config.gitea_digests()
            moved.append(digests.exists() and digest(token) in digests.read_text(encoding="utf-8").split())
        replace(source, target)

    monkeypatch.setattr(os, "replace", watched)
    assert run(world) == 1
    (token,) = world.of(BOARD)
    assert moved == [True] and config.gitea_digests().read_bytes() == f"{digest(token)}\n".encode()
    assert sorted(path.name for path in config.GITEA_DIR.iterdir()) == [
        "crew-board.token", "crew-owner.password", "token-digests"]
    assert world.screen()[-2:] == [
        f"FAIL step 6: the token command for {SYNC} failed (exit 1): Command error: the token was not made",
        "admin tokens: 1 found, 1 deleted"]


@pytest.mark.parametrize("state", ["no container", "a stopped container", "a missing token file",
                                   "no admin account", "a complete setup"])
def test_check_mode_makes_nothing_of_the_kept_setup(world, state):
    """Section 5.1. --check makes no container, starts none, makes no account and no role token, and writes no file
    of the operator's Gitea folder. Where a part of the setup is missing it says to run the tool without --check
    first. On a complete setup it writes to the scratch repository only, and the item repository gets no request
    that writes and no push."""
    assert run(world) == 0
    world.screen()
    if state == "no container":
        world.docker.running = None
    elif state == "a stopped container":
        world.docker.running = False
    elif state == "a missing token file":
        (config.GITEA_DIR / f"{REVIEW}.token").unlink()
    elif state == "no admin account":
        del world.server.accounts[ADMIN]
    files = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in config.GITEA_DIR.iterdir()}
    docker, pushes = len(world.docker.calls), len(world.pushes)
    world.script = Script(world, expected(world))
    world.patch.setattr(gitea, "_OPEN", world.script)
    code, lines, keys = run(world, "--check"), world.screen(), world.keys(docker)
    assert not any(key in ("run", "pull", "start") or key.startswith("create ") for key in keys)
    assert [key for key in keys if key.startswith("token ")] == (
        [f"token {ADMIN}"] if state in ("no admin account", "a complete setup") else [])
    assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in config.GITEA_DIR.iterdir()} == files
    if state == "a complete setup":
        writes = [request["path"] for request in world.script.requests if request["method"] != "GET"]
        assert code == 0 and lines[-1] == "PASS" and len(writes) == 20
        assert not any(path.startswith(ITEM) or "/members/" in path or path in ("/orgs", "/orgs/ontofactory/teams")
                       for path in writes)
        assert {repository for _, repository, _, _ in world.pushes[pushes:]} == {"SCRATCH"}
    else:
        assert code == 1 and lines == {
            "no container": [f"FAIL no container {CONTAINER} exists: run the tool without --check first"],
            "a stopped container": [f"FAIL the container {CONTAINER} does not run: run the tool without --check first"],
            "a missing token file": [f"container {CONTAINER}: there",
                                     "FAIL a role token file is missing: run the tool without --check first"],
            "no admin account": [f"container {CONTAINER}: there",
                                 f"FAIL step 3: the token command for {ADMIN} failed (exit 1): Command error: user "
                                 f"does not exist [uid: 0, name: {ADMIN}]"]}[state]
        assert len(world.pushes) == pushes


@pytest.mark.parametrize("file", ["no file", "an empty file", "the digests of other tokens",
                                  "the four digests in one line", "no digest of the token of crew-author"])
def test_check_mode_stops_before_the_admin_token_when_the_digest_file_lacks_a_role_token(world, file):
    """Section 5.1. The runner knows a role token by its digest alone. So a check run stops
    when the runner's read of the digest file does not give the sha256 of each of the four kept tokens: with no
    file, with an empty file, with the digests of other tokens, with the four digests in one line, which that read
    does not take, and with a file that lacks the line of one role. The line names each role whose digest is
    missing, in the order of the roles, and it holds no token and no digest. The stop comes before the admin token
    command: the run sends the health request only, pushes nothing and writes no file of the operator's Gitea
    folder."""
    assert run(world) == 0
    world.screen()
    ours = {role: digest(world.of(role)[0]) for role in ROLES}
    if file == "no file":
        config.gitea_digests().unlink()
    else:
        config.gitea_digests().write_text("".join(f"{line}\n" for line in {
            "an empty file": [], "the digests of other tokens": [digest(f"{number:040x}") for number in range(4)],
            "the four digests in one line": [" ".join(ours.values())],
            "no digest of the token of crew-author": [ours[role] for role in ROLES if role != AUTHOR]}[file]),
            encoding="utf-8", newline="\n")
    files = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in config.GITEA_DIR.iterdir()}
    docker, pushes, said = len(world.docker.calls), len(world.pushes), len(world.lines)
    world.script = Script(world, expected(world))
    world.patch.setattr(gitea, "_OPEN", world.script)
    assert run(world, "--check") == 1
    lines = world.screen()
    absent = AUTHOR if file == "no digest of the token of crew-author" else ", ".join(ROLES)
    assert lines == [
        f"container {CONTAINER}: there",
        f"FAIL token-digests does not give the digest of the token of {absent}, so the file does not let the runner "
        "find that token in an agent's output: run the tool without --check, which writes the file again. Delete the "
        "role token files first when you do not know what changed the file"]
    # the mask changed no line, and the FAIL line has no run of hex characters as long as a token
    assert world.lines[said:] == lines and not re.search("[0-9a-f]{40}", lines[-1])
    assert world.keys(docker) == ["ps", "running"] and len(world.pushes) == pushes
    assert [(request["account"], request["path"]) for request in world.script.requests] == [(None, "/api/healthz")]
    assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in config.GITEA_DIR.iterdir()} == files


@pytest.mark.parametrize("form", ["another order", "CRLF line ends", "other lines between the digests"])
def test_check_mode_takes_each_form_of_the_digest_file_that_the_runner_reads(world, form):
    """Section 5.1. The test of the digest file is the runner's own read, which takes each line of 64 lower-case hex
    characters. A file that gives the four digests in another order, with CRLF line ends or with other lines between
    them serves the runner as well as the file of the setup run, so the check run goes on and ends with PASS."""
    def change(world, table):
        ours = config.gitea_digests().read_text(encoding="utf-8").split()
        config.gitea_digests().write_bytes("".join({
            "another order": [f"{line}\n" for line in reversed(ours)],
            "CRLF line ends": [f"{line}\r\n" for line in ours],
            "other lines between the digests": [f"{line}\n# a note\n\n{digest(line)}\n" for line in ours]}[form]
        ).encode())

    code, lines = check_run(world, change)
    assert code == 0 and lines[-1] == "PASS"


def test_a_load_of_the_tool_starts_no_process_and_imports_no_runner():
    """Section 5.1. The tool reads the digest file with config.gitea_digest_set, the read that the runner uses. It
    does not import the runner module for that read: the import of that module asks git for the commit of the
    factory checkout. Here a new Python process loads the tool by its path, with a subprocess.Popen that records
    each call and refuses it. The other tests of this file cannot show such an import, because the test setup
    imports the runner module before them. The load does not run the code of a function, so the test also reads
    the tool's source: no import in it, at any depth, names the lifecycle package."""
    code = ("import importlib.util, json, subprocess, sys\n"
            "started = []\n"
            "def refuse(*args, **kwargs):\n"
            "    started.append(str(args[0] if args else kwargs.get('args')))\n"
            "    raise OSError('this test starts no process')\n"
            "subprocess.Popen = refuse\n"
            "spec = importlib.util.spec_from_file_location('gitea_setup', sys.argv[1])\n"
            "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
            "print(json.dumps([started, 'ontofactory.lifecycle.runner' in sys.modules]))\n")
    done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT / "tools" / "gitea_setup.py")],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [[], False]
    source = ast.parse((ROOT / "tools" / "gitea_setup.py").read_text(encoding="utf-8"))
    imports = [node for node in ast.walk(source) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert len(imports) > 10 and not [node.lineno for node in imports if "lifecycle" in ast.dump(node)]


def test_each_check_passes_on_the_expected_answers(world):
    """Section 5.3. On the answers of the real server each of the 15 checks prints its pass line with its facts, in
    the run order 1, 2, 3, 13, 4, 5, 6, 7, 8, 12, 9, 10, 11, then the removal of the scratch repository, then 15 and
    14. The last line is PASS and the exit code is 0."""
    code, lines = check_run(world)
    records = sum(len(client.calls) for client in world.clients[-5:]) + len(world.tool.calls)
    assert code == 0 and [named(line) for line in lines] == [
        f"container {CONTAINER}: there", "Gitea 28.5.0 answers on http://127.0.0.1:3900",
        "check 01 pass image: the running image has the pinned digest",
        "check 02 pass no sign-in: /explore/repos gave 303, sign-up gave 403",
        "check 03 pass ports: 3000/tcp -> 127.0.0.1:3900 and no other. No claim about an SSH process in the container",
        "check 13 pass settings file: SECRET_KEY is set, and 9 of 9 other keys have the sent values",
        f"check 04 pass rule: 13 of 13 fields equal on {REPO} and on the scratch repository, and {REPO} is private "
        "and has main, its default branch",
        "check 05 pass pushes to main: crew-sync forward 0, crew-author refused 1, crew-sync dropping push refused 1, "
        f"main is {commit('c1')[:12]}",
        "check 06 pass own review: approval 422, rejection 422, no review stored",
        'check 07 pass crew-board approval: stored, state "APPROVED", official false',
        'check 08 pass after a second push: approval state "APPROVED" official true stale true dismissed true; '
        'rejection state "REQUEST_CHANGES" stale true dismissed false; crew-board approval stale true dismissed true',
        "check 12 pass update without the old head: refused 1 without force-push, accepted with it",
        "check 09 pass merge calls: crew-board 405, crew-sync 404, crew-author 405, crew-review-diff 405; not merged",
        "check 10 pass workflow files: no run (total_count 0) and no status on 4 commits, at once and after 10 s",
        "check 11 pass crew-author: comment 201, close 201, the pull request reads closed and not merged",
        "scratch repository SCRATCH: removed",
        "check 15 pass admin tokens: 1 found, 1 deleted, the run's token gets 401",
        f"check 14 pass secrets: 10 values looked for in 17 lines and {records} call records, none found", "PASS"]
    assert world.pushes[1:] == [(account, "SCRATCH", refspec, options) for account, refspec, options in (
        (SYNC, "c0:refs/heads/main", ()), (SYNC, "c1:refs/heads/main", ()), (AUTHOR, "a1:refs/for/main", A),
        (AUTHOR, "x1:refs/heads/main", ()), (SYNC, "+c0:refs/heads/main", ()), (AUTHOR, "b1:refs/for/main", B),
        (AUTHOR, "a2:refs/for/main", A), (AUTHOR, "b2:refs/for/main", B), (AUTHOR, "b3:refs/for/main", B),
        (AUTHOR, "b3:refs/for/main", (*B, "force-push")))]
    assert world.pauses == [10] and [call["args"] for call in world.docker.calls[-4:]] == [
        ["inspect", "--format", "{{.Image}}", CONTAINER],
        ["image", "inspect", "--format", "{{json .RepoDigests}}", "sha256:" + "ab" * 32], ["port", CONTAINER],
        [*IN, "sh", "-c", 'cat "$GITEA_CUSTOM/conf/app.ini"']]


@pytest.mark.parametrize("variant, line", [
    ("/explore/repos 401", "check 02 pass no sign-in: /explore/repos gave 401, sign-up gave 403"),
    ("the merge list's refusal for crew-sync",
     "check 09 pass merge calls: crew-board 405, crew-sync 405, crew-author 405, crew-review-diff 405; not merged"),
    ("one answer of Please try again later",
     "check 09 pass merge calls: crew-board 405, crew-sync 404, crew-author 405, crew-review-diff 405; not merged"),
    ("403 for the deleted admin token", "check 15 pass admin tokens: 1 found, 1 deleted, the run's token gets 403"),
    ("a stored rule with the five other fields empty or false",
     f"check 04 pass rule: 13 of 13 fields equal on {REPO} and on the scratch repository, and {REPO} is private and "
     "has main, its default branch"),
    ("main as the default target branch of the item repository",
     f"check 04 pass rule: 13 of 13 fields equal on {REPO} and on the scratch repository, and {REPO} is private and "
     "has main, its default branch")])
def test_a_check_passes_on_each_answer_that_the_spec_allows(world, variant, line):
    """Section 5.3. Check 2 takes 401 for the repository list, check 9 takes the merge list's refusal for crew-sync
    and one more call after `Please try again later`, and check 15 takes 403 for the deleted admin token. Check 4
    takes a stored rule that holds the five other fields as null, as an empty list or as false, and an item
    repository that has main as the default target branch of its pull requests."""
    def change(world, table):
        if variant == "/explore/repos 401":
            table[(None, "GET", "/explore/repos")] = [(401, None)]
        elif variant == "the merge list's refusal for crew-sync":
            table[(SYNC, "POST", MERGE)] = [(405, MERGE_LIST)]
        elif variant == "one answer of Please try again later":
            table[(BOARD, "POST", MERGE)] = [(405, {"message": "Please try again later"}), (405, MERGE_LIST)]
        elif variant == "403 for the deleted admin token":
            table[(ADMIN, "GET", "/version")][1] = (403, {"message": "token is required"})
        elif variant == "main as the default target branch of the item repository":
            table[(ADMIN, "GET", ITEM)][0][1]["default_target_branch"] = "main"
        else:
            rule_gives(merge_whitelist_teams=None, approvals_whitelist_teams=[], enable_bypass_allowlist=False,
                       bypass_allowlist_usernames=[], bypass_allowlist_teams=None)(world, table)

    code, lines = check_run(world, change)
    assert code == 0 and lines[-1] == "PASS" and line in lines
    assert world.pauses == ([2, 10] if variant == "one answer of Please try again later" else [10])


def docker_gives(key, *answer):
    return lambda world, table: world.docker.force.update({key: [answer]})


def table_gives(key, *answers):
    return lambda world, table: table.update({key: list(answers)})


def first_gives(key, *answer):
    return lambda world, table: table[key].__setitem__(0, answer)


def push_gives(key, code):
    return lambda world, table: world.push_table.update({key: code})


def rule_gives(**fields):
    """The change for a stored rule of the item repository that holds these fields beside the sent ones."""
    return lambda world, table: table.update({(ADMIN, "GET", f"{ITEM}/branch_protections/main"): [
        (200, {**world.server.repos[REPO]["rule"], **fields})]})


def other(value):
    """Another value of the same type, for one field of a stored rule."""
    if isinstance(value, bool):
        return not value
    return [*value, "other"] if isinstance(value, list) else value + 1 if isinstance(value, int) else value + "x"


OTHER_DIGEST = json.dumps(["gitea/gitea@sha256:" + "0" * 64]) + "\n"
RUNS, CLOSE = (ADMIN, "GET", f"{S}/actions/runs"), (AUTHOR, "PATCH", f"{S}/pulls/1")
# each case: the check that fails, a part of its FAIL line, and the change of the expected answers
WRONG = {
    "another digest": (1, "the running image does not have the pinned digest",
                       docker_gives("image", 0, OTHER_DIGEST, "")),
    "a container that docker cannot inspect": (1, "not run: docker inspect failed (exit 1): no such object",
                                               docker_gives("image id", 1, "", "no such object\n")),
    "/explore/repos 200": (2, "/explore/repos gave 200, sign-up gave 403",
                           table_gives((None, "GET", "/explore/repos"), (200, None))),
    "sign-up 200": (2, "/explore/repos gave 303, sign-up gave 200",
                    table_gives((None, "POST", "/user/sign_up"), (200, None))),
    "/explore/repos 404": (2, "/explore/repos gave 404, sign-up gave 403",
                           table_gives((None, "GET", "/explore/repos"), (404, None))),
    "sign-up 404": (2, "/explore/repos gave 303, sign-up gave 404",
                    table_gives((None, "POST", "/user/sign_up"), (404, None))),
    "a second port line": (3, "docker port did not print the one line 3000/tcp -> 127.0.0.1:3900", docker_gives(
        "port", 0, "22/tcp -> 0.0.0.0:2222\n3000/tcp -> 127.0.0.1:3900\n", "")),
    "a port on each address": (3, "docker port did not print the one line 3000/tcp -> 127.0.0.1:3900",
                               docker_gives("port", 0, "3000/tcp -> 0.0.0.0:3900\n", "")),
    "a missing name in a stored list": (
        4, "on the scratch repository the read gave 200 and these fields differ: approvals_whitelist_username",
        lambda world, table: table.update({(ADMIN, "GET", f"{S}/branch_protections/main"): [
            (200, {**world.server.repos[REPO]["rule"], "approvals_whitelist_username": []})]})),
    "no rule on the item repository": (
        4, f"on {REPO} the read gave 404 and these fields differ: rule_name",
        table_gives((ADMIN, "GET", f"{ITEM}/branch_protections/main"), (404, None))),
    # a field that the tool does not send: with a value there, a role account could merge or its approval could count
    **{f"{field} in the rule of the item repository": (
        4, f"on {REPO} the read gave 200 and these fields differ: {field}", rule_gives(**{field: value}))
       for field, value in (("merge_whitelist_teams", [SYNC]), ("approvals_whitelist_teams", [BOARD]),
                            ("enable_bypass_allowlist", True), ("bypass_allowlist_usernames", [AUTHOR]),
                            ("bypass_allowlist_teams", [AUTHOR]))},
    # each of the 13 fields that the tool sends, with another value in the stored rule
    **{f"another value of {field} in the rule of the item repository": (
        4, f"on {REPO} the read gave 200 and these fields differ: {field}", rule_gives(**{field: other(value)}))
       for field, value in RULE.items()},
    "an item repository that is not private": (
        4, f"{REPO} does not read as private (status 200)",
        table_gives((ADMIN, "GET", ITEM), (200, {"name": REPO, "private": False, "default_branch": "main"}))),
    "an item repository that the server does not show": (
        4, f"{REPO} does not read as private (status 404)",
        table_gives((ADMIN, "GET", ITEM), (404, {"message": "The target couldn't be found."}))),
    "an item repository whose read gives no JSON object": (
        4, f"{REPO} does not read as private (status 200)", table_gives((ADMIN, "GET", ITEM), (200, None))),
    "an item repository whose default branch is not main": (
        4, f"on {REPO} the default branch is not main",
        table_gives((ADMIN, "GET", ITEM), (200, {"name": REPO, "empty": False, "private": True,
                                                 "default_branch": "master"}))),
    "an item repository whose read gives no default branch": (
        4, f"on {REPO} the default branch is not main",
        table_gives((ADMIN, "GET", ITEM), (200, {"name": REPO, "empty": False, "private": True}))),
    "an item repository whose pull requests have another default target branch": (
        4, f"on {REPO} the default target branch of pull requests is not main",
        table_gives((ADMIN, "GET", ITEM), (200, {"name": REPO, "empty": False, "private": True,
                                                 "default_branch": "main", "default_target_branch": "master"}))),
    "an item repository with no main": (
        4, f"{REPO} has no main on the server (status 404): run the tool without --check",
        table_gives((ADMIN, "GET", f"{ITEM}/branches/main"), (404, {"message": "The target couldn't be found."}))),
    "a read of main on the item repository that the server fails": (
        4, f"rule: the read of main on {REPO} gave status 500",
        table_gives((ADMIN, "GET", f"{ITEM}/branches/main"), (500, {"message": "the server broke"}))),
    "a push by crew-author that returns 0": (5, "crew-author's push to main gave 0",
                                             push_gives((AUTHOR, "x1:refs/heads/main", ()), 0)),
    "a push by crew-author that runs to the time limit": (5, "crew-author's push to main gave None",
                                                          push_gives((AUTHOR, "x1:refs/heads/main", ()), None)),
    "a dropping push by crew-sync that returns 0": (5, "crew-sync's dropping push gave 0",
                                                    push_gives((SYNC, "+c0:refs/heads/main", ()), 0)),
    "a first push by crew-sync that is refused": (5, "crew-sync's pushes of c0 and c1 gave 1 and 0",
                                                  push_gives((SYNC, "c0:refs/heads/main", ()), 1)),
    "main that did not move after the forward push": (
        5, "crew-sync's pushes of c0 and c1 gave 0 and 0, and main at c1 is False",
        table_gives((ADMIN, "GET", f"{S}/branches/main"), main_at("c0"), main_at("c1"))),
    "main moved after a refused push": (5, "main moved after a refused push", table_gives(
        (ADMIN, "GET", f"{S}/branches/main"), main_at("c1"), main_at("x1"), main_at("c1"))),
    "main moved after the dropping push": (5, "main moved after a refused push", table_gives(
        (ADMIN, "GET", f"{S}/branches/main"), main_at("c1"), main_at("c1"), main_at("x1"), main_at("c1"))),
    "200 on an own approval": (6, "the approval gave 200",
                               first_gives((AUTHOR, "POST", A_REVIEWS), 200, review(AUTHOR))),
    "422 on an own approval with another message": (
        6, "the approval gave 422, with or without the text of the own-pull rule",
        first_gives((AUTHOR, "POST", A_REVIEWS), 422, {"message": "another cause"})),
    "422 on an own rejection with another message": (
        6, "the rejection gave 422, with or without the text of the own-pull rule",
        table_gives((AUTHOR, "POST", A_REVIEWS), (422, {"message": "approve your own pull is not allowed"}),
                    (422, {"message": "review event REQUEST_CHANGES requires a body"}))),
    "a review stored after the two refusals": (6, "1 reviews are stored", lambda world, table: table.update({
        (AUTHOR, "GET", A_REVIEWS + PAGE): [(200, [review(AUTHOR)])],
        (AUTHOR, "GET", A_REVIEWS + PAGE_2): [(200, [])]})),
    "official true": (7, '1 reviews of crew-board are stored, or the one has state "APPROVED" and official true',
                      table_gives((BOARD, "GET", A_REVIEWS + PAGE), (200, [review(BOARD, official=True)]))),
    "a rejection by crew-board in place of its approval": (
        7, '1 reviews of crew-board are stored, or the one has state "REQUEST_CHANGES" and official false',
        table_gives((BOARD, "GET", A_REVIEWS + PAGE), (200, [review(BOARD, state="REQUEST_CHANGES")]))),
    "403 on the approval of crew-board": (7, "the approval gave 403",
                                          table_gives((BOARD, "POST", A_REVIEWS), (403, None))),
    "stale false": (8, 'approval state "APPROVED" official true stale false dismissed true; rejection', table_gives(
        (REVIEW, "GET", A_REVIEWS + PAGE), (200, [review(BOARD, stale=True, dismissed=True),
                                                  review(REVIEW, official=True, stale=False, dismissed=True)]))),
    "an approval that is not dismissed": (
        8, 'approval state "APPROVED" official true stale true dismissed false; rejection', table_gives(
            (REVIEW, "GET", A_REVIEWS + PAGE), (200, [review(BOARD, stale=True, dismissed=True),
                                                      review(REVIEW, official=True, stale=True, dismissed=False)]))),
    "an approval of crew-review-diff that is not official": (
        8, 'approval state "APPROVED" official false stale true dismissed true; rejection', table_gives(
            (REVIEW, "GET", A_REVIEWS + PAGE), (200, [review(BOARD, stale=True, dismissed=True),
                                                      review(REVIEW, stale=True, dismissed=True)]))),
    "a rejection of crew-review-diff in place of its approval": (
        8, 'approval state "REQUEST_CHANGES" official true stale true dismissed true; rejection', table_gives(
            (REVIEW, "GET", A_REVIEWS + PAGE), (200, [review(BOARD, stale=True, dismissed=True),
                                                      review(REVIEW, **REJECTION, stale=True, dismissed=True)]))),
    "a rejection that is not stale": (8, 'rejection state "REQUEST_CHANGES" stale false dismissed false', table_gives(
        (REVIEW, "GET", B_REVIEWS + PAGE), (200, [review(REVIEW, **REJECTION)]))),
    "an approval of crew-review-diff in place of its rejection": (
        8, 'rejection state "APPROVED" stale true dismissed false', table_gives(
            (REVIEW, "GET", B_REVIEWS + PAGE), (200, [review(REVIEW, official=True, stale=True)]))),
    "a second push that the server refuses": (8, "the second pushes gave 1 and 0",
                                              push_gives((AUTHOR, "a2:refs/for/main", A), 1)),
    "200 on a merge call": (9, "the merge call of crew-board gave 200 and not the refusal of the merge list",
                            table_gives((BOARD, "POST", MERGE), (200, None))),
    "405 on a merge call with another message": (
        9, "the merge call of crew-review-diff gave 405 and not the refusal of the merge list",
        table_gives((REVIEW, "POST", MERGE), (405, {"message": "another cause"}))),
    "Please try again later only": (
        9, "the merge call of crew-author gave 405 and not the refusal of the merge list",
        table_gives((AUTHOR, "POST", MERGE), (405, {"message": "Please try again later"}))),
    "404 on the merge call of crew-author": (
        9, "the merge call of crew-author gave 404 and not the refusal of the merge list",
        table_gives((AUTHOR, "POST", MERGE), (404, {"message": "The target couldn't be found."}))),
    "a pull request that reads merged after the merge calls": (
        9, "the pull request does not read as not merged", table_gives(
            (ADMIN, "GET", f"{S}/pulls/1"), (200, pull(1, "check-a", "a2", merged=True)),
            (200, pull(1, "check-a", "a2", state="closed")))),
    "main moved after the merge calls": (9, "main is not at c1", table_gives(
        (ADMIN, "GET", f"{S}/branches/main"), main_at("c1"), main_at("c1"), main_at("c1"), main_at("a2"))),
    "total_count 1 on the runs call": (10, "after 10 s the runs call gave 200, with or without a total_count of 0",
                                       table_gives(RUNS, (200, {"total_count": 0}), (200, {"total_count": 1}))),
    "403 on the runs call": (10, "at once the runs call gave 403", table_gives(RUNS, (403, None))),
    "one status row": (10, "at once the status read of a2 gave 200, with or without an empty list", table_gives(
        (AUTHOR, "GET", f"{S}/commits/a2/statuses{PAGE}"), (200, [{"context": "check", "status": "success"}]),
        (200, []))),
    "403 on the close": (11, "the close gave 403", table_gives(CLOSE, (403, None))),
    "403 on the comment": (11, "the comment gave 403",
                           table_gives((AUTHOR, "POST", f"{S}/issues/1/comments"), (403, None))),
    "a pull request that reads open after the close": (
        11, "the pull request does not read closed and not merged",
        table_gives((ADMIN, "GET", f"{S}/pulls/1"), (200, pull(1, "check-a", "a2")))),
    "code 0 without force-push": (12, "the push without force-push gave 0",
                                  push_gives((AUTHOR, "b3:refs/for/main", B), 0)),
    "a head that moved without force-push": (12, "the head is not b2 after the push without force-push", table_gives(
        (AUTHOR, "GET", f"{S}/pulls/2"), (200, pull(2, "check-b", "b3")))),
    "a head that stays with force-push": (12, "the head is not b3 after the push with force-push", table_gives(
        (AUTHOR, "GET", f"{S}/pulls/2"), (200, pull(2, "check-b", "b2")))),
    "a missing settings key": (13, "missing or with another value: [migrations] EGRESS_MODE",
                               lambda world, table: world.docker.variables.pop("GITEA__migrations__EGRESS_MODE")),
    "REQUIRE_SIGNIN_VIEW = false in the settings text": (
        13, "missing or with another value: [service] REQUIRE_SIGNIN_VIEW",
        lambda world, table: world.docker.variables.update({"GITEA__service__REQUIRE_SIGNIN_VIEW": "false"})),
    "an empty key in the settings text": (13, "missing or with another value: [security] SECRET_KEY",
                                          lambda world, table: world.docker.variables.update({KEY: ""})),
    # each of the nine other keys that check 13 reads, with another value in the settings text
    **{f"another value of {name} in the settings text": (
        13, "missing or with another value: [{1}] {2}".format(*name.split("__")),
        lambda world, table, name=name: world.docker.variables.update({name: "other"}))
       for name in (setting.partition("=")[0] for setting in SETTINGS[1:10])},
    "ENABLED in a [DEFAULT] section of the settings text and not in [actions]": (
        13, "missing or with another value: [actions] ENABLED", lambda world, table: world.docker.force.update(
            {"settings": [(0, world.docker.settings().replace("\nENABLED = false\n", "\n")
                           + "\n[DEFAULT]\nENABLED = false\n", "")]})),
    "a settings text that does not parse": (
        13, "not run: the settings file does not parse", lambda world, table: world.docker.force.update(
            {"settings": [(0, f"[security]\nINTERNAL_TOKEN {world.docker.internal}\n", "")]})),
    "a settings file that docker cannot read": (
        13, "not run: the read of the settings file failed (exit 1): no such file",
        lambda world, table: world.docker.force.update(
            {"settings": [(1, f"INTERNAL_TOKEN = {world.docker.internal}\n", "no such file\n")]})),
    "a token planted in a line of said": (
        14, "a secret is in 1 lines and 0 call records",
        lambda world, table: table[(ADMIN, "GET", "/version")].__setitem__(0, (200, {"version": world.of(SYNC)[0]}))),
    "403 on a token delete": (
        15, "the wanted one is 403): run the tool again, which deletes each token of the admin account",
        lambda world, table: table.update({(ADMIN, "DELETE", own(world)): [(403, None)]})),
    "a deleted admin token that still works": (
        15, "the wanted one is 200): run the tool again, which deletes each token of the admin account",
        table_gives((ADMIN, "GET", "/version"), (200, {"version": "28.5.0"}))),
}


@pytest.mark.parametrize("case", WRONG)
def test_a_check_fails_on_a_wrong_answer(world, case):
    """Section 5.3. One answer that differs from the expected ones fails its check and no other: the check's line
    is FAIL with what is wrong, the last line names the check, and the exit code is 1. A status alone passes no
    check that asks for a message or a read-back. No secret and no line of the settings file is on the screen, and
    a FAIL line of check 13 names its keys and holds no value."""
    number, fact, change = WRONG[case]
    code, lines = check_run(world, change)
    checks = [line for line in lines if line.startswith("check ")]
    failed = [line for line in checks if " FAIL " in line]
    assert code == 1 and len(checks) == 15 and lines[-1] == f"FAIL check {number:02d}"
    assert len(failed) == 1 and failed[0].startswith(f"check {number:02d} FAIL ") and fact in failed[0]
    if number == 13:
        assert failed[0].removeprefix("check 13 FAIL ").removeprefix("settings file: ") == fact
    assert world.pauses == ([2] * 5 + [10] if case == "Please try again later only" else [10])
    text = "\n".join(lines)
    assert "INTERNAL_TOKEN" not in text and not any(value in text for value in secrets(world))
    if case == "a token planted in a line of said":
        assert lines[1] == "Gitea *** answers on http://127.0.0.1:3900"


@pytest.mark.parametrize("case", [
    "an item repository that is not private", "an item repository that the server does not show",
    "an item repository whose read gives no JSON object", "an item repository whose default branch is not main",
    "an item repository whose pull requests have another default target branch"])
def test_check_4_names_one_fault_of_the_item_repository_and_no_other(world, case):
    """Check 4. The test of the wrong answers finds its fact as a part of the FAIL line. Here the fact of the table
    is the whole line after the name of the check, so check 4 names that one fault and no other. An answer with
    another status than 200, or one that is no JSON object, holds no setting of the repository: check 4 then says
    that the repository does not read as private and names no branch fault, because nobody read its default branch.
    A repository that is not private and has main as its default branch gets no branch fault either."""
    _, fact, change = WRONG[case]
    code, lines = check_run(world, change)
    assert code == 1 and f"check 04 FAIL rule: {fact}" in lines


def test_check_4_does_not_say_to_run_the_tool_beside_a_branch_fault(world):
    """Check 4. For an item repository with no main, the line says to run the tool without --check, which pushes
    main. A setup run stops at a branch fault before that push. So beside a branch fault the line names the missing
    main and does not say to run the tool."""
    def change(world, table):
        table[(ADMIN, "GET", ITEM)] = [(200, {"name": REPO, "empty": False, "private": True,
                                              "default_branch": "master"})]
        table[(ADMIN, "GET", f"{ITEM}/branches/main")] = [(404, {"message": "The target couldn't be found."})]

    code, lines = check_run(world, change)
    assert code == 1 and (f"check 04 FAIL rule: on {REPO} the default branch is not main; {REPO} has no main on the "
                          "server (status 404)") in lines


@pytest.mark.parametrize("delete", [204, 403])
def test_a_check_run_whose_first_admin_call_fails_ends_with_its_fail_line(world, delete):
    """Section 5.1. The last line of a check run is PASS, or FAIL with what failed. Here the first call with the
    new admin token gets status 500. Check 15 still ends the admin token and prints its line, and the FAIL line of
    the failed call comes after it, as the last line. No other check runs, and the exit code is 1. When the server
    refuses the delete of the admin token, the last line names check 15 too."""
    def change(world, table):
        table[(ADMIN, "GET", "/version")][0] = (500, None)
        table[(ADMIN, "DELETE", own(world))] = [(delete, None)]

    code, lines = check_run(world, change)
    fail = "FAIL step 3: GET /version with the new admin token gave status 500, want 200"
    assert code == 1 and len(lines) == 3 and lines[0] == f"container {CONTAINER}: there"
    if delete == 204:
        assert lines[1:] == ["check 15 pass admin tokens: 1 found, 1 deleted, the run's token gets 401", fail]
    else:
        assert lines[1].startswith("check 15 FAIL the admin tokens were not all deleted (")
        assert lines[2] == f"{fail}; check 15"


@pytest.mark.parametrize("text", ["a percent sign in the key", "a section twice"])
def test_check_13_reads_a_settings_file_with_a_percent_sign_or_a_section_twice(world, text):
    """Check 13. The tool reads the settings file with no interpolation, so a percent sign in a value is a
    character and no error text can hold the key, and it takes a section that is there twice."""
    def change(world, table):
        if text == "a percent sign in the key":
            world.docker.variables[KEY] = f"%{world.docker.variables[KEY]}%(x"
        else:
            world.docker.force["settings"] = [
                (0, world.docker.settings() + "\n[security]\nPASSWORD_HASH_ALGO = pbkdf2\n", "")]

    code, lines = check_run(world, change)
    assert code == 0
    assert "check 13 pass settings file: SECRET_KEY is set, and 9 of 9 other keys have the sent values" in lines
    assert not any(value in "\n".join(lines) for value in secrets(world))


@pytest.mark.parametrize("rows", ["no row", "another head", "two rows"])
def test_a_pull_request_that_the_list_does_not_show_once_at_its_head_stops_its_checks(world, rows):
    """Check 6. A push that opens a pull request counts when the list of open pull requests has one row with its
    title, at the pushed commit. With no such row, a row at another commit or two rows, check 6 does not run, and
    each later check of that pull request says that it was not opened."""
    def change(world, table):
        table[(AUTHOR, "GET", f"{S}/pulls?state=open&limit=50&page=1")] = [(200, {
            "no row": [], "another head": [pull(1, "check-a", "x1")],
            "two rows": [pull(1, "check-a", "a1"), pull(3, "check-a", "a1")]}[rows])]

    code, lines = check_run(world, change)
    assert code == 1 and lines[-1] == "FAIL check 06; check 07; check 08; check 12; check 09; check 11"
    assert "check 06 FAIL not run: the open pull requests do not have one row check-a with the head a1" in lines
    assert "check 07 FAIL not run: the pull request check-a was not opened" in lines


def swap_gives(one, other):
    """The change for two roles whose token files are swapped. The Script knows the account of each token, as the
    server does. Two roles with the same access row get the answers of each other, and a review row then has the
    login of the account that sent the review, which is official for crew-review-diff alone. No real server was
    asked for these answers. Two roles with other rows keep their answers: the Script gives 404 where it has no
    answer for an account, and the push table refuses a push that it does not name."""
    turn = {one: other, other: one} if ROWS[one] == ROWS[other] else {}

    def seen(data):
        if isinstance(data, list):
            return [seen(row) for row in data]
        if isinstance(data, dict) and "user" in data:
            login = turn.get(data["user"]["login"], data["user"]["login"])
            return {**data, "user": {"login": login}, "official": login == REVIEW}
        return data

    def change(world, table):
        answers = {(turn.get(account, account), method, path): [(status, seen(data)) for status, data in rows]
                   for (account, method, path), rows in table.items()}
        table.clear()
        table.update(answers)
        world.push_table = {(turn.get(account, account), *rest): code
                            for (account, *rest), code in world.push_table.items()}

    return change


@pytest.mark.parametrize("one, other, failed, fact", [
    (BOARD, AUTHOR, "check 07", "0 reviews of crew-board are stored"),
    (AUTHOR, REVIEW, "check 08", "approval state null official null stale null dismissed null"),
    (SYNC, BOARD, "check 05; check 07; check 09", "crew-sync's pushes of c0 and c1 gave 1 and 1")])
def test_check_mode_fails_when_the_token_files_of_two_roles_are_swapped(world, one, other, failed, fact):
    """Section 5.3. Each role can read the repository, so a setup run sees no difference when two token files are
    swapped, and it ends with done. A check run fails. The server stores a review under the account of its token,
    which fails check 7 for crew-board and check 8 for crew-review-diff, and the push table takes no push to main
    from crew-board, which fails check 5. For crew-sync and crew-board the Script keeps the answers of a scratch
    repository that has main, so the lines after check 5 show less than a real server would."""
    assert run(world) == 0
    files = [config.GITEA_DIR / f"{role}.token" for role in (one, other)]
    texts = [path.read_text(encoding="utf-8") for path in files]
    for path, text in zip(files, reversed(texts)):
        path.write_text(text, encoding="utf-8")
    code, lines = check_run(world, swap_gives(one, other))  # its setup run ends with done on the swapped files
    assert code == 1 and lines[-1] == f"FAIL {failed}"
    assert any(fact in line for line in lines if " FAIL " in line)


def test_check_14_finds_a_secret_in_a_call_record_of_a_client_and_in_the_tools_own_list(tool):
    """Check 14. A secret in a call record of a client or in a record of the tool's own list fails the check, as a
    secret in a line does."""
    token = hashlib.sha1(b"a token in a call record").hexdigest()
    tool.keep(token)
    client = gitea.Gitea(token)
    assert tool.check_secrets([client]) == (
        True, "secrets: 2 values looked for in 0 lines and 0 call records, none found")
    client.calls.append({"method": "GET", "path": f"/repos/ontofactory/{REPO}?token={token}", "status": 200})
    assert tool.check_secrets([client]) == (False, "secrets: a secret is in 0 lines and 1 call records")
    tool.calls.append({"method": "GET", "path": f"/repos/ontofactory/{REPO}?pair={basic(token)}", "status": 200})
    assert tool.check_secrets([client]) == (False, "secrets: a secret is in 0 lines and 2 call records")


def test_the_scratch_repository_gets_the_role_teams_the_rule_and_the_commits_of_the_checks(world):
    """Section 5.2. The checks that write use a scratch repository with a new name: private, empty, in the four
    role teams and under the rule of step 11. Its clone holds eight commits, made with the identity crew-check.
    The first one holds a workflow file for Gitea and one for GitHub, and each commit changes the one line of
    README."""
    code, _ = check_run(world)
    requests = world.script.requests
    made = next(request for request in requests if request["path"] == "/orgs/ontofactory/repos")
    assert code == 0 and re.fullmatch("crew-check-[0-9a-f]{8}", made["body"].pop("name"))
    assert made["body"] == {"private": True, "auto_init": False, "default_branch": "main"}
    ids = {team["name"]: number for number, team in world.server.teams.items()}
    writes = [request for request in requests[requests.index(made):] if request["method"] != "GET"][:6]
    assert [(request["method"], request["path"]) for request in writes] == [
        ("POST", "/orgs/ontofactory/repos"),
        *(("PUT", f"/teams/{ids[role]}/repos/ontofactory/SCRATCH") for role in ROLES),
        ("POST", f"{S}/branch_protections")]
    assert writes[-1]["body"] == RULE and {request["account"] for request in writes} == {ADMIN}
    identity = ["-c", "user.name=crew-check", "-c", "user.email=crew-check@example.invalid", "-c",
                "commit.gpgsign=false"]
    clone = world.git_calls[1:]
    assert clone[0][0] == [*identity, "init", "-q"] and all(args[:6] == identity for args, _ in clone)
    assert len({cwd for _, cwd in clone}) == 1 and set(world.clones[1:]) == {clone[0][1]}
    assert {name: made["parent"] for name, made in world.commits.items()} == {
        "c0": None, "c1": "c0", "x1": "c1", "a1": "c1", "a2": "a1", "b1": "c1", "b2": "b1", "b3": "c1"}
    for name, made in world.commits.items():
        files = made["files"]
        assert sorted(files) == [".gitea/workflows/check.yml", ".github/workflows/check.yml", "README"]
        assert files["README"] == f"{name}\n" and files[".gitea/workflows/check.yml"] == files[
            ".github/workflows/check.yml"]
        assert "on: [push, pull_request]\n" in files[".gitea/workflows/check.yml"]
        assert files[".gitea/workflows/check.yml"].count("runs-on:") == 1


class FakeAdmin:
    """Stands in for the admin client where a test runs Scratch with no server: each call gets the status that
    make() and remove() want, and the team list has a team for each role."""

    def call(self, method, path, body=None):
        return {"POST": 201, "PUT": 204, "DELETE": 204, "GET": 404}[method], None

    def pages(self, path):
        return [{"name": role, "id": number} for number, role in enumerate(ROLES, 2)]


def test_a_global_ignore_rule_keeps_no_file_out_of_the_scratch_commits(tool, monkeypatch, tmp_path):
    """Section 5.2, with real git. git add follows the global ignore rules of the person who runs the tool. Here a
    private home folder has a rule for the two workflow folders and for README. Without -f the first commit would
    hold no file, and with a rule for the folders alone check 10 would pass with no workflow file. A commit starts
    up to four git processes, so the tool makes its first two commits here. Each of the two holds the three files."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "ignore").write_text(".gitea/\n.github/\nREADME\n", encoding="utf-8")
    (home / ".gitconfig").write_text(f"[core]\n\texcludesFile = {(home / 'ignore').as_posix()}\n", encoding="utf-8")
    for name in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME"):  # where git looks for its global config
        monkeypatch.setenv(name, str(home))
    monkeypatch.setattr(tool, "COMMITS", tool.COMMITS[:2])
    scratch = tool.Scratch(FakeAdmin(), dict.fromkeys(ROLES, "0" * 40), REPO)
    try:
        assert scratch.make() is None
        for name, _ in tool.COMMITS:
            assert scratch.git("ls-tree", "-r", "--name-only", scratch.ids[name]).splitlines() == [
                ".gitea/workflows/check.yml", ".github/workflows/check.yml", "README"]
    finally:
        scratch.remove()
    assert not Path(scratch.work).exists()


def test_check_8_reads_the_reviews_on_the_first_call_after_each_push(world):
    """Check 8. The server marks the reviews inside the push call, so the tool reads them on its next call after
    each second push, with no wait. The rejection that the check sets up has a body that is not empty, because the
    server answers 422 to a rejection with an empty one."""
    code, _ = check_run(world)
    assert code == 0
    for head, number in (("a2", 1), ("b2", 2)):
        position = world.events.index((AUTHOR, "PUSH", f"{head}:refs/for/main"))
        assert world.events[position + 1] == (REVIEW, "GET", f"{S}/pulls/{number}/reviews{PAGE}")
    sent = {request["path"]: request["body"] for request in world.script.requests
            if (request["account"], request["method"]) == (REVIEW, "POST") and request["path"] != MERGE}
    assert sent == {A_REVIEWS: {"event": "APPROVED", "body": "check 8", "commit_id": commit("a1")},
                    B_REVIEWS: {"event": "REQUEST_CHANGES", "body": "check 8", "commit_id": commit("b1")}}


def test_check_9_sends_the_merge_calls_with_the_tools_own_request(world):
    """Section 5.1. The client refuses a merge path and a status path. So the tool sends the merge calls of check 9
    and the status reads of check 10 with its own request and the header `token <role token>`, and keeps a record
    of each in its own list, which check 14 reads. No call record of a client holds such a path."""
    code, _ = check_run(world)
    merges = [request for request in world.script.requests if request["path"] == MERGE]
    assert code == 0 and [(request["account"], request["method"], request["form"], request["body"])
                          for request in merges] == [
        (role, "POST", "token", {"do": "merge", "head_commit_id": commit("a2")}) for role in ROLES]
    statuses = [f"{S}/commits/{name}/statuses{PAGE}" for _ in range(2) for name in ("c0", "c1", "a2", "b3")]
    assert [(request["account"], request["method"], request["form"], request["path"])
            for request in world.script.requests if "/statuses" in request["path"]] == [
        (AUTHOR, "GET", "token", path) for path in statuses]
    assert [(record["method"], named(record["path"]), record["status"]) for record in world.tool.calls] == [
        *(("POST", MERGE, 404 if role == SYNC else 405) for role in ROLES), *(("GET", path, 200) for path in statuses)]
    assert not any("/merge" in record["path"] or "/statuses" in record["path"]
                   for client in world.clients for record in client.calls)


@pytest.mark.parametrize("fault", ["a check that fails", "a check that cannot run", "a rule that the server refuses",
                                   "an error", "Ctrl-C"])
def test_the_scratch_repository_is_removed_also_when_a_check_fails(world, fault):
    """Section 5.2. The removal of the scratch repository runs in finally: after a check that fails, a check that
    cannot run, a scratch repository that is not ready, an error and Ctrl-C. The tool deletes the repository, reads
    that it is gone, removes its clone and then ends the admin token. After Ctrl-C the last line of the run is
    `FAIL interrupted`."""
    def change(world, table):
        if fault == "a check that fails":
            table[(BOARD, "POST", MERGE)] = [(200, None)]
        elif fault == "a check that cannot run":
            table[(AUTHOR, "GET", f"{S}/pulls?state=open&limit=50&page=1")] = [(500, None)]
        elif fault == "a rule that the server refuses":
            table[(ADMIN, "POST", f"{S}/branch_protections")] = [(500, None)]
        else:
            table[RUNS] = [(RuntimeError("the server broke") if fault == "an error" else KeyboardInterrupt(), None)]

    code, lines = check_run(world, change)
    position = world.events.index((ADMIN, "DELETE", S))
    assert world.events[position:position + 3] == [(ADMIN, "DELETE", S), (ADMIN, "GET", S),
                                                   (ADMIN, "GET", f"/users/{ADMIN}/tokens{PAGE}")]
    assert not any(Path(cwd).exists() for _, cwd in world.git_calls[1:])
    removed = [named(line) for line in lines].index("scratch repository SCRATCH: removed")
    assert lines[removed + 1] == "check 15 pass admin tokens: 1 found, 1 deleted, the run's token gets 401"
    not_ready = "not run: the scratch repository SCRATCH is not ready: POST of the rule gave status 500, want 201"
    if fault == "a check that fails":
        assert code == 1 and lines[-1] == "FAIL check 09"
    elif fault == "a check that cannot run":
        assert code == 1 and lines[-1] == "FAIL check 06; check 07; check 08; check 12; check 09; check 11"
        assert "check 07 FAIL not run: the pull request check-a was not opened" in lines
    elif fault == "a rule that the server refuses":
        assert code == 1 and [line for line in map(named, lines) if line.endswith(not_ready)] == [
            f"check {number:02d} FAIL {not_ready}" for number in (4, 5, 6, 7, 8, 12, 9, 10, 11)]
        assert lines[-1] == "FAIL check 04; check 05; check 06; check 07; check 08; check 12; check 09; check 10; " \
                            "check 11"
    elif fault == "an error":
        assert code == 1 and lines[-1] == "FAIL RuntimeError: the server broke"
    else:
        assert code == 1 and lines[-1] == "FAIL interrupted"


@pytest.mark.parametrize("fault", ["a delete that the server refuses", "a repository that is there after the delete"])
def test_a_scratch_repository_that_stays_fails_the_run_and_the_last_line_names_it(world, fault):
    """Section 5.2. A scratch repository that is still on the server after the checks makes the exit code 1, also
    when each check passed, and the last line names it."""
    def change(world, table):
        if fault == "a delete that the server refuses":
            table[(ADMIN, "DELETE", S)] = [(500, None)]
        else:
            table[(ADMIN, "GET", S)] = [(200, {"name": "SCRATCH"})]

    code, lines = check_run(world, change)
    assert code == 1 and len([line for line in lines if re.match("check [0-9]+ pass ", line)]) == 15
    name = re.search("crew-check-[0-9a-f]{8}", lines[-1])[0]
    assert f"scratch repository {name}: FAIL it is still on the server" in lines
    assert lines[-1] == f"FAIL the scratch repository {name} is still on the server"


@pytest.mark.parametrize("answer", ["no answer", "status 500"])
def test_a_scratch_repository_whose_post_failed_is_named_in_each_line_and_gets_no_delete(world, answer):
    """Section 5.2. When the POST of the scratch repository gets no answer or an error status, the repository can be
    on the server, and the tool sends no DELETE for it. Each of the nine checks on it says that it did not run, with
    the name that the POST sent, so that a person can look for the repository."""
    def change(world, table):
        table[(ADMIN, "POST", "/orgs/ontofactory/repos")] = [
            (urllib.error.URLError("refused"), None) if answer == "no answer" else (500, None)]

    code, lines = check_run(world, change)
    why = ("POST /api/v1/orgs/ontofactory/repos: no answer from http://127.0.0.1:3900: refused"
           if answer == "no answer" else "POST of the scratch repository gave status 500, want 201")
    stopped = [line for line in lines if " FAIL not run: " in line]
    assert code == 1 and [named(line) for line in stopped] == [
        f"check {number:02d} FAIL not run: the scratch repository SCRATCH is not ready: {why}"
        for number in (4, 5, 6, 7, 8, 12, 9, 10, 11)]
    (sent,) = [request["body"]["name"] for request in world.script.requests
               if (request["method"], request["path"]) == ("POST", "/orgs/ontofactory/repos")]
    assert all(sent in line for line in stopped) and (ADMIN, "DELETE", S) not in world.events


class FakeRun:
    """Stands in for subprocess.run under the tool's docker and git helpers: records each launch and gives code 3
    with a text on each stream, or raises an error."""

    def __init__(self, error=None):
        self.calls, self.error = [], error

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(argv, 3, "out" if kwargs.get("stdout") != subprocess.DEVNULL else None,
                                           "err")


def test_the_docker_helper_keeps_a_value_of_env_out_of_the_argument_list_and_can_drop_stdout(tool, monkeypatch):
    """Section 4.2. The docker helper runs the docker CLI with Git Bash's path rewrite off and with closed stdin.
    A variable of env reaches the docker process through its environment and is in no argument list. With
    stdout=False the command's stdout goes to the null device. The code is None when docker is missing or does not
    run to its end."""
    fake = FakeRun()
    monkeypatch.setattr(claude, "docker_cli", lambda: "docker-cli")
    monkeypatch.setattr(subprocess, "run", fake)
    assert tool.docker(["run", "-e", "NAME"], env={"NAME": "value"}) == (3, "out", "err")
    assert tool.docker(["exec"], timeout=600, stdout=False) == (3, "", "err")
    (argv, first), (_, second) = fake.calls
    assert argv == ["docker-cli", "run", "-e", "NAME"] and first["env"]["NAME"] == "value"
    assert first["env"]["MSYS_NO_PATHCONV"] == "1" and first["stdin"] == subprocess.DEVNULL
    assert (first["stdout"], first["timeout"], second["stdout"], second["timeout"]) == (
        subprocess.PIPE, 180, subprocess.DEVNULL, 600)
    monkeypatch.setattr(subprocess, "run", FakeRun(subprocess.TimeoutExpired("docker", 180)))
    assert tool.docker(["pull", "image"])[:2] == (None, "")
    monkeypatch.setattr(claude, "docker_cli", lambda: None)
    assert tool.docker(["ps"]) == (None, "", "docker is not on PATH")


def test_the_git_helper_runs_git_with_the_runners_four_flags_closed_stdin_and_a_limit(tool, monkeypatch, tmp_path):
    """Section 4.2. The git helper runs git with the four flags of the runner's own git, closed stdin and a limit
    of 120 s. The code is None when git is missing or does not run to its end."""
    fake = FakeRun()
    monkeypatch.setattr(claude, "on_path", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", fake)
    assert tool.git(["rev-parse", "HEAD"], tmp_path) == (3, "out", "err")
    argv, kwargs = fake.calls[0]
    assert argv == ["/usr/bin/git", *gitea.HARDENED, "rev-parse", "HEAD"] and len(gitea.HARDENED) == 8
    assert (kwargs["cwd"], kwargs["stdin"], kwargs["timeout"]) == (tmp_path, subprocess.DEVNULL, 120)
    monkeypatch.setattr(subprocess, "run", FakeRun(subprocess.TimeoutExpired("git", 120)))
    assert tool.git(["status"], tmp_path)[:2] == (None, "")
    monkeypatch.setattr(claude, "on_path", lambda name: None)
    assert tool.git(["status"], tmp_path) == (None, "", "git is not on PATH")


def test_the_git_helper_gives_git_no_variable_that_names_another_repository(tool, monkeypatch, tmp_path):
    """Section 4.2. GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE of the caller's shell name another repository than the
    folder that git runs in, so the scratch commits of check mode would land there. The git helper gives git the
    environment without each variable that starts with GIT_, except the three that choose git's config files, and
    each other variable stays."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", *gitea.CONFIG_FILES):
        monkeypatch.setenv(name, str(tmp_path / "another"))
    monkeypatch.setenv("CREW_TEST_MARK", "kept")
    fake = FakeRun()
    monkeypatch.setattr(claude, "on_path", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", fake)
    assert tool.git(["commit", "-q", "-m", "c0"], tmp_path) == (3, "out", "err")
    env = fake.calls[0][1]["env"]
    assert sorted(name for name in env if name.upper().startswith("GIT_")) == sorted(gitea.CONFIG_FILES)
    assert env["CREW_TEST_MARK"] == "kept"


def test_the_port_test_asks_the_loopback_port_and_the_pause_sleeps(tool, monkeypatch):
    """Section 4.2. The port test is one TCP connect to 127.0.0.1:3900 with a limit of 2 s: true when it succeeds,
    false when it is refused. The pause is time.sleep."""
    asked, slept = [], []

    def connect(address, timeout=None):
        asked.append((address, timeout))
        if len(asked) > 1:
            raise ConnectionRefusedError("refused")
        return io.BytesIO()

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(time, "sleep", slept.append)
    assert tool.port_taken() is True and tool.port_taken() is False
    assert asked == [(("127.0.0.1", 3900), 2)] * 2
    tool.pause(2)
    assert slept == [2]
