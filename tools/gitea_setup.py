"""Set up the local Gitea server and the repository that [crew] repository names on it, or check that setup.

    python tools/gitea_setup.py [--repo PATH] [--check]

--repo is the checkout of the target repository, the folder with .ontofactory/config.toml. The default is the current
folder. Without --check the tool makes what is missing, in this order, and a second run makes nothing that exists:

1. the container ontofactory-gitea from the image that IMAGE pins by its digest, published on 127.0.0.1:3900 only;
2. the admin account, the four role accounts of type Bot, and the account crew-owner for a person, whose first
   password goes to a file;
3. one token file for each role account in config.GITEA_DIR, and before each token file the digest file, which the
   runner reads in place of a token;
4. the organization, the repository, one team for each role account and one for crew-owner, then the rule on main.
   The rule comes after the teams: by the server's source, the approvals list of a new rule keeps only an account
   that can read pull requests at that moment, and the server sends no error for a name that it drops;
5. the 13 labels of the board on that repository (gitea.LABELS): one exclusive label stage/<name> for each stage
   of an item, and needs/person, which is not exclusive. The card program, ontofactory crew, puts them on its cards;
6. the first push of main with the token of crew-sync, from the checkout's origin ref of [project] default_branch.

With --check the tool makes nothing of that setup. It runs 15 checks on the running server, with a scratch repository
for the checks that write, and prints one line for each check that ran and then PASS or FAIL.

Each run makes one admin token, holds it in memory only, and deletes each token of the admin account at its end, also
after a failure. A run that stops before it makes that token deletes none, as a --check run does when the container
does not run, a token file is missing or the digest file does not give the digest of each token. A token stays after
a delete that fails, which a FAIL line says, after Ctrl-C during those deletes, after a run that the system kills,
and after an admin token command that makes a token and prints none that the tool can read. Such a token stays until
a later run gets as far as those deletes and deletes it. The tool prints through say() only,
except for the usage text and the option errors of argparse, and say() masks each secret that the run made or read.
It prints no token, no password, no key and no line of the server's settings file. Exit 0 after `done` or `PASS`,
1 after a FAIL line, 2 after an option that argparse refuses. Needs Docker and git (docs/configuration.md, "The
local Gitea server").
"""

from __future__ import annotations

import argparse
import base64
import configparser
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ontofactory import config  # noqa: E402
from ontofactory.config import ConfigError, load_config  # noqa: E402
from ontofactory.engine import claude, gitea  # noqa: E402
from ontofactory.engine.gitea import Gitea, GiteaError  # noqa: E402

CONTAINER = "ontofactory-gitea"
VOLUME = "ontofactory-gitea-data"
IMAGE = "gitea/gitea@sha256:619803f3608fee9d3689e7747343f09ca341230a0c32122740802609b097fa3d"
ADMIN, OWNER = "crew-admin", "crew-owner"
IN = ["exec", "-u", "git", CONTAINER]  # a command in the container, as the user that the server runs as
KEY = "GITEA__security__SECRET_KEY"
TOKEN = re.compile("[0-9a-f]{40}")
# what docker run sets after the generated key, as (section, key, value). Check 13 reads the first nine back
SETTINGS = (("security", "INSTALL_LOCK", "true"), ("service", "DISABLE_REGISTRATION", "true"),
            ("service", "REQUIRE_SIGNIN_VIEW", "true"), ("server", "DISABLE_SSH", "true"),
            ("security", "EGRESS_MODE", "strict"), ("security", "ALLOWED_HOST_LIST", "loopback"),
            ("actions", "ENABLED", "false"), ("migrations", "EGRESS_MODE", "strict"),
            ("migrations", "ALLOWED_HOST_LIST", "loopback"), ("server", "ROOT_URL", f"{gitea.URL}/"),
            ("server", "HTTP_PORT", "3000"), ("database", "DB_TYPE", "sqlite3"), ("log", "LEVEL", "Info"))
# one team for each role account and one for crew-owner: the team has the name of its one member and this access
TEAMS = {"crew-board": {"repo.code": "read", "repo.issues": "write", "repo.pulls": "read"},
         "crew-sync": {"repo.code": "write"},
         "crew-author": {"repo.code": "read", "repo.issues": "write", "repo.pulls": "read"},
         "crew-review-diff": {"repo.code": "read", "repo.issues": "write", "repo.pulls": "read"},
         OWNER: {"repo.code": "read", "repo.issues": "read", "repo.pulls": "read"}}
# the rule on main: no role account merges with the merge call, and only an approval of crew-review-diff counts.
# The API names the approvals list with no final s
RULE = {"rule_name": gitea.BRANCH, "enable_push": True, "enable_force_push": False, "enable_merge_whitelist": True,
        "merge_whitelist_usernames": [ADMIN], "enable_approvals_whitelist": True,
        "approvals_whitelist_username": ["crew-review-diff"], "required_approvals": 1,
        "dismiss_stale_approvals": True, "block_on_rejected_reviews": True, "block_admin_merge_override": True,
        "enable_status_check": True, "status_check_contexts": ["factory-ci"]}
# five more fields of a stored rule, which the tool does not send. By the server's source, a team on the merge
# list lets its members merge, a team on the approvals list makes their approvals count, and an account on the
# bypass list passes the rule's status and approval checks
OTHERS = ("merge_whitelist_teams", "approvals_whitelist_teams", "enable_bypass_allowlist",
          "bypass_allowlist_usernames", "bypass_allowlist_teams")
IDENT = ["-c", "user.name=crew-check", "-c", "user.email=crew-check@example.invalid", "-c", "commit.gpgsign=false"]
WORKFLOW = ("on: [push, pull_request]\njobs:\n  check:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - run: echo check\n")
# the commits of the checks, each with its parent: c1 moves main forward, x1 is the push to main by crew-author,
# a1 and a2 are the heads of the pull request check-a, b1 and b2 of check-b, and b3 is a head that does not hold b2
COMMITS = (("c0", None), ("c1", "c0"), ("x1", "c1"), ("a1", "c1"), ("a2", "a1"), ("b1", "c1"), ("b2", "b1"),
           ("b3", "c1"))
LEFT = ("the admin tokens were not all deleted (the token of this run is {}; the first status that was not the wanted "
        "one is {}): run the tool again, which deletes each token of the admin account")

said: list[str] = []  # each line before its mask, which check 14 reads
secret_values: set[str] = set()  # each secret that the run made or read: say() prints *** in its place
calls: list[dict] = []  # {"method", "path", "status"} for each call that the tool sends past the client


def docker(args: list[str], env: dict[str, str] | None = None, timeout: float = 180,
           stdout: bool = True) -> tuple[int | None, str, str]:
    """Run the docker CLI. Returns (exit code, stdout, stderr), and the code is None when docker is missing or the
    time limit ends. env adds variables for the docker process, so a value in it is in no argument list. With
    stdout=False the command's stdout goes to the null device, and the tool keeps nothing of it."""
    cli = claude.docker_cli()
    if not cli:
        return None, "", "docker is not on PATH"
    try:
        # MSYS_NO_PATHCONV: Git Bash must not rewrite a path of the container
        proc = subprocess.run([cli, *args], env={**os.environ, "MSYS_NO_PATHCONV": "1", **(env or {})},
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if stdout else subprocess.DEVNULL,
                              stderr=subprocess.PIPE, encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "", f"docker did not run to its end ({type(exc).__name__})"
    return proc.returncode, proc.stdout or "", proc.stderr


def git(args: list[str], cwd: str | Path) -> tuple[int | None, str, str]:
    """Run git in cwd with the runner's four flags (gitea.HARDENED), closed stdin and a limit of 120 s. Returns
    (exit code, stdout, stderr), and the code is None when git is missing or the limit ends."""
    exe = claude.on_path("git")
    if not exe:
        return None, "", "git is not on PATH"
    try:
        # git_env: a GIT_DIR of the caller's shell would put the scratch commits of check mode in another repository
        proc = subprocess.run([exe, *gitea.HARDENED, *args], cwd=cwd, env=gitea.git_env(), stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "", f"git did not run to its end ({type(exc).__name__})"
    return proc.returncode, proc.stdout, proc.stderr


def port_taken() -> bool:
    """True when a process listens on the server's port on 127.0.0.1."""
    try:
        with socket.create_connection(("127.0.0.1", gitea.PORT), timeout=2):
            return True
    except OSError:
        return False


def pause(seconds: float) -> None:
    time.sleep(seconds)


def say(text: str) -> None:
    """Print one line, with *** in place of each secret of the run and a space in place of each line break. The
    tool prints nowhere else, except for the usage text and the option errors of argparse."""
    said.append(text)
    for value in secret_values:
        text = text.replace(value, "***")
    print(f"gitea_setup: {' '.join(text.splitlines())}", flush=True)  # git's text of a refused push has seven lines


def stop(text: str) -> None:
    """Say a failure and end the run with exit code 1."""
    say("FAIL " + text)
    raise SystemExit(1)


def failure(what: str, code: int | None, err: str) -> str:
    """The text for a docker or git command that did not give code 0: the exit code and the first 300 characters of
    stderr, as one line. Where a secret of the run lies across that cut, the text goes on to the end of the secret,
    so that say() masks the whole value. Never stdout, which holds the password line of an account command and the
    token of a token command."""
    err, cut = " ".join(err.split()), 300
    for value in secret_values:
        start = err.find(value, max(0, cut - len(value) + 1), cut + len(value) - 1)  # a value with the cut inside it
        if start >= 0:  # no mask here: said must hold the value, which check 14 looks for
            cut = start + len(value)
    return f"{what} failed (exit {code}): {err[:cut]}"


def must(what: str, result: tuple[int | None, str, str]) -> str:
    """The stdout of a docker or git command that must give code 0. Another code stops the tool."""
    code, out, err = result
    if code != 0:
        stop(failure(what, code, err))
    return out


def want(result: tuple[int, object], status: int, what: str) -> object:
    """The data of an answer that must have a status. Another status is a GiteaError: a setup run stops with its
    text, and a check prints it as the reason why it did not run."""
    if result[0] != status:
        raise GiteaError(f"{what} gave status {result[0]}, want {status}", result[0])
    return result[1]


def there(admin: Gitea, path: str) -> bool:
    """True when a GET finds a thing of the setup, and False for a 404. Another status is a GiteaError."""
    status, _ = admin.call("GET", path)
    if status not in (200, 404):
        raise GiteaError(f"GET {path} gave status {status}, want 200 or 404", status)
    return status == 200


def at(data: object, *keys: str) -> object:
    """data[key][key]... of a JSON answer, or None where a level is missing."""
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def keep(token: str) -> str:
    """A token that passed the shape test. From here on say() masks it and its Basic pair."""
    secret_values.update((token, base64.b64encode(f"x-access-token:{token}".encode()).decode()))
    return token


def save(path: Path, text: str) -> Path:
    """Write a file of the operator's Gitea folder: to a part file beside it, then into place, so that a killed run
    leaves no short file in place. The part file has a random name and mode 0600, and the open fails when a file has
    that name (O_EXCL), so the tool writes through no file that was there before. After a write or a move that
    fails, the tool removes the part file where the system lets it. A part file can stay after a run that the system
    kills, and after Ctrl-C between its making and the write. The mode has no effect on Windows. Returns path."""
    part = path.with_name(f"{path.name}.{secrets.token_hex(8)}.part")
    # one open and no tempfile.mkstemp: where a folder refuses a new file, mkstemp of Python 3.11 and 3.12 tries
    # up to 2,147,483,647 names on Windows before it raises
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
        os.replace(part, path)
    except BaseException:  # Ctrl-C too
        try:
            os.unlink(part)
        except OSError:
            pass  # the first error is the one to report
        raise
    return path


def target(path: Path) -> tuple[str, str]:
    """Step 1: the name of the repository on the server and the default branch, from the checkout's config."""
    try:
        loaded = load_config(path)
    except ConfigError as exc:
        stop(str(exc))
    if not loaded.crew.repository:
        stop("[crew] repository is empty, so there is nothing to set up")
    return loaded.crew.repository, loaded.project.default_branch


def container(make: bool) -> None:
    """Step 2: find the container. With make, a missing one is made and a stopped one is started. Without it, both
    stop the tool. Then wait for the server's health route."""
    names = must("step 2: docker ps", docker(["ps", "-a", "--format", "{{.Names}}"]))
    if CONTAINER not in [line.strip() for line in names.splitlines()]:
        if not make:
            stop(f"no container {CONTAINER} exists: run the tool without --check first")
        if port_taken():
            stop(f"step 2: no container {CONTAINER} exists and port {gitea.PORT} on 127.0.0.1 is taken")
        must("step 2: docker pull", docker(["pull", IMAGE], timeout=600))
        key = secrets.token_hex(32)
        secret_values.add(key)
        # the command line names the variable of the key only: the value goes through the docker process's environment
        must("step 2: docker run", docker(
            ["run", "-d", "--name", CONTAINER, "-p", f"127.0.0.1:{gitea.PORT}:3000", "-e", KEY,
             *(part for section, name, value in SETTINGS for part in ("-e", f"GITEA__{section}__{name}={value}")),
             "-v", f"{VOLUME}:/data", IMAGE], env={KEY: key}))
        say(f"container {CONTAINER}: made")
    else:
        running = must("step 2: docker inspect", docker(
            ["inspect", "--format", "{{.State.Running}}", CONTAINER])).strip() == "true"
        if not running:
            if not make:
                stop(f"the container {CONTAINER} does not run: run the tool without --check first")
            must("step 2: docker start", docker(["start", CONTAINER]))
        say(f"container {CONTAINER}: there{'' if running else ', started'}")
    for attempt in range(60):
        if attempt:
            pause(2)
        try:
            if gitea.request("GET", "/api/healthz")[0] == 200:
                return
        except GiteaError:
            pass  # one try: the server is not up yet
    stop(f"step 2: {gitea.URL}/api/healthz did not give status 200 in 60 tries")


def token_command(account: str, scopes: str, name: str) -> tuple[int | None, str, str]:
    return docker([*IN, "gitea", "admin", "user", "generate-access-token", "--username", account,
                   "--token-name", name, "--scopes", scopes, "--raw"])


def token_name(prefix: str) -> str:
    """A token name that is new in each run. The token command refuses a name that the account has already."""
    return f"{prefix}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(2)}"


def new_token(step: str, account: str, result: tuple[int | None, str, str]) -> str:
    """The token that a token command made: the last line of its stdout. stdout holds the token before say() knows
    it, so a failed command reports stderr only, and a wrong shape reports no part of the output."""
    lines = must(f"{step}: the token command for {account}", result).strip().splitlines()
    token = lines[-1].strip() if lines else ""
    if not TOKEN.fullmatch(token):
        stop(f"{step}: the token command for {account} printed no token of 40 lower-case hex characters")
    return keep(token)


def admin_token(make_account: bool) -> tuple[Gitea, str]:
    """Step 3: a client with a new token of the admin account, and the token's name. The token lives in that client
    only: the tool writes it to no file and gives it to no other process. When the token command fails and
    make_account is true, the account can be missing, so the tool makes it and runs the token command once more.
    When the account command fails too, the tool stops with both failures in one line."""
    name = token_name("setup")
    result = token_command(ADMIN, "all", name)
    if result[0] != 0 and make_account:
        # stdout=False: the command prints the password, and nobody keeps it, so admin work needs docker exec
        made = docker(
            [*IN, "gitea", "admin", "user", "create", "--username", ADMIN, "--email", f"{ADMIN}@example.invalid",
             "--admin", "--random-password", "--must-change-password=false"], stdout=False)
        if made[0] != 0:  # the account can be there, and then the failure of the token command is the one to read
            stop(failure(f"step 3: the token command for {ADMIN}", result[0], result[2]) + "; then "
                 + failure(f"the account command for {ADMIN}", made[0], made[2]))
        say(f"account {ADMIN}: made")
        result = token_command(ADMIN, "all", name)
    return Gitea(new_token("step 3", ADMIN, result)), name


def first_use(admin: Gitea) -> None:
    """Still step 3: the first call with the new admin token, which the server must know."""
    version = at(want(admin.call("GET", "/version"), 200, "step 3: GET /version with the new admin token"), "version")
    say(f"Gitea {version} answers on {gitea.URL}")


def role_accounts(admin: Gitea) -> list[str]:
    """Step 4: each role account, of type Bot. Returns the accounts that were there before this run."""
    old = []
    for role in gitea.ROLES:
        status, data = admin.call("GET", f"/users/{role}")
        if status == 404:
            must(f"step 4: the account command for {role}", docker(
                [*IN, "gitea", "admin", "user", "create", "--user-type", "bot", "--username", role, "--email",
                 f"{role}@example.invalid"], stdout=False))
            status, data = admin.call("GET", f"/users/{role}")
        else:
            old.append(role)
        want((status, data), 200, f"step 4: GET /users/{role}")
        if at(data, "is_admin") is not False:  # before the type: an administrator of any type gets this text
            stop(f"step 4: is_admin of the account {role} is not false. The tool does not change that and deletes "
                 "no role token, so each role token that is live stays live")
        if at(data, "type") != "Bot":
            stop(f"step 4: the account {role} is not of type Bot")
        say(f"account {role}: {'there' if role in old else 'made'}")
    return old


def owner_account(admin: Gitea) -> None:
    """Step 5: the account for a person. Its first password goes to a file, and the tool prints the file's path.
    A run that makes the account and does not save the password runs the delete command for the account: the next
    run would take an account that stays as `there`, with a password that nobody has. It runs no delete command
    after the account command's own error, which shows that the command made no account."""
    if there(admin, f"/users/{OWNER}"):
        say(f"account {OWNER}: there")
        return
    mine = True
    try:
        result = docker([*IN, "gitea", "admin", "user", "create", "--username", OWNER, "--email",
                         f"{OWNER}@example.invalid", "--random-password", "--must-change-password=true"])
        # exit code 1 with `Command error:` is the command's own error, which comes before it makes the account. An
        # account with the name is then one that another process made after the read above
        mine = not (result[0] == 1 and "Command error:" in result[2])
        # must() tests the exit code first: a failed command can print a password line and make no account
        out = must(f"step 5: the account command for {OWNER}", result)
        found = re.search(r"generated random password is '(.+)'\s*$", out, re.MULTILINE)  # to the line's last quote
        if not found:
            stop(f"step 5: the account command for {OWNER} printed no password line")
        secret_values.add(found.group(1))
        path = save(config.GITEA_DIR / f"{OWNER}.password", found.group(1) + "\n")
    except BaseException:  # a stop and Ctrl-C too. The read above gave 404, so the account is one that this run made
        if mine:
            code = docker([*IN, "gitea", "admin", "user", "delete", "--username", OWNER], stdout=False)[0]
            say(f"step 5: the password of {OWNER} was not saved, and the delete command for the account gave exit "
                f"code {code}")
        raise
    say(f"account {OWNER}: made")
    say(f"the first password of {OWNER} is in {path}. Delete the file after the first sign-in")


def kept_tokens(roles: tuple[str, ...] | list[str] = gitea.ROLES) -> dict[str, str]:
    """The token of each of the roles whose token file exists. say() masks each from here on."""
    tokens = {}
    for role in roles:
        path = config.GITEA_DIR / f"{role}.token"
        if path.exists():
            token = path.read_text(encoding="utf-8", errors="replace").strip()
            if not TOKEN.fullmatch(token):
                stop(f"{path.name} does not hold 40 lower-case hex characters: delete {path} and run again")
            tokens[role] = keep(token)
    return tokens


def write_digests(tokens: dict[str, str]) -> Path:
    """Step 7: the digest file, with the sha256 of each role token that the tool holds, one line for each in ROLES
    order. The runner looks for a token in agent output with these digests, so it holds no token."""
    return save(config.gitea_digests(), "".join(hashlib.sha256(tokens[role].encode()).hexdigest() + "\n"
                                                 for role in gitea.ROLES if role in tokens))


def role_tokens(admin: Gitea, old: list[str]) -> dict[str, str]:
    """Step 6 and step 7: one token file for each role, and the digest file. Returns the token of each role. The
    old tokens of each role with no file go before the first new token is made: a run that fails between two
    roles then leaves no live token that the digest file does not list, except a token that its command made and
    did not print in a form that the tool can read. That one has no file, and the next run deletes it. A kept file
    counts only for an account that was there before the run: an account that this run made has no token on the
    server, so it gets a new one, and the tool does not read its kept file."""
    tokens = kept_tokens(old)
    for role in gitea.ROLES:
        if role in old and role not in tokens:  # the file is the only copy of a token, so the old ones are of no use
            for row in admin.pages(f"/users/{role}/tokens", basic=True):
                want(admin.call("DELETE", f"/users/{role}/tokens/{at(row, 'id')}", basic=True), 204,
                     f"step 6: the delete of an old token of {role}")
    for role in gitea.ROLES:
        if role in tokens:
            say(f"token of {role}: there")
            continue
        tokens[role] = new_token("step 6", role, token_command(role, "write:repository,write:issue",
                                                               token_name("crew")))
        write_digests(tokens)  # before the token file, so that no token is on disk without its digest
        path = save(config.GITEA_DIR / f"{role}.token", tokens[role] + "\n")
        say(f"token of {role}: written to {path}")
    say(f"token digests: written to {write_digests(tokens)}")
    return tokens


def find_or_make(admin: Gitea, path: str, post: str, body: dict) -> str:
    """`there` when a GET of path finds a thing of the setup, else `made` after the POST that makes it."""
    if there(admin, path):
        return "there"
    want(admin.call("POST", post, body), 201, f"POST {post}")
    return "made"


def new_repository(name: str) -> dict:
    return {"name": name, "private": True, "auto_init": False, "default_branch": gitea.BRANCH}


def branch_fault(data: object) -> str:
    """What the answer of a repository read has against the branch of the setup, or an empty text. The default
    branch must be main. The default target branch of its pull requests must be main or not set, and the server
    leaves that field out of the answer when it is not set. A null in that field reads as not set too."""
    if at(data, "default_branch") != gitea.BRANCH:
        return f"the default branch is not {gitea.BRANCH}"
    if at(data, "default_target_branch") not in (None, gitea.BRANCH):
        return f"the default target branch of pull requests is not {gitea.BRANCH}"
    return ""


def repository(admin: Gitea, repo: str) -> None:
    """Step 9: the repository, found or made, and then read back. One that is not private, or whose default branch
    or default target branch is another one than main (branch_fault), stops the tool before the teams, the rule and
    the first push: the tool changes none of these settings of a repository that it finds."""
    path = f"/repos/{gitea.ORG}/{repo}"
    state = find_or_make(admin, path, f"/orgs/{gitea.ORG}/repos", new_repository(repo))
    data = want(admin.call("GET", path), 200, f"step 9: GET {path}")
    if at(data, "private") is not True:
        stop(f"step 9: the repository {gitea.ORG}/{repo} is not private, and the tool makes no repository private "
             "that it finds")
    if fault := branch_fault(data):
        stop(f"step 9: on the repository {gitea.ORG}/{repo} {fault}, and the tool changes no branch setting of a "
             "repository that it finds")
    say(f"repository {gitea.ORG}/{repo}: {state}")


def teams(admin: Gitea, repo: str) -> None:
    """Step 10: one team for each row of TEAMS, with the access of its row, the repository and its one member."""
    ids = {at(row, "name"): at(row, "id") for row in admin.pages(f"/orgs/{gitea.ORG}/teams")}
    for name, units in TEAMS.items():
        state = "there"
        if name not in ids:
            ids[name] = at(want(admin.call("POST", f"/orgs/{gitea.ORG}/teams",
                                           {"name": name, "permission": "read", "units_map": units}),
                                201, f"step 10: POST of the team {name}"), "id")
            state = "made"
        # before the two PUT calls: a team with another access gets no repository and no member from the tool
        stored = want(admin.call("GET", f"/teams/{ids[name]}"), 200, f"step 10: GET of the team {name}")
        if at(stored, "units_map") != units:
            stop(f"step 10: the team {name} does not have the access of its row")
        # sent for a team that is there too: this repairs a team that a failed run left with no member
        want(admin.call("PUT", f"/teams/{ids[name]}/repos/{gitea.ORG}/{repo}"), 204,
             f"step 10: PUT of the repository in the team {name}")
        want(admin.call("PUT", f"/teams/{ids[name]}/members/{name}"), 204,
             f"step 10: PUT of the member of the team {name}")
        say(f"team {name}: {state}")


def stored_rule(admin: Gitea, repo: str) -> tuple[int, list[str]]:
    """The status of a read of the rule on main of a repository, and the names of the fields that differ: each field
    of RULE that the stored rule does not hold with the sent value, and each field of OTHERS that it holds with a
    value that is not empty and not false."""
    status, data = admin.call("GET", f"/repos/{gitea.ORG}/{repo}/branch_protections/{gitea.BRANCH}")
    return status, ([name for name, value in RULE.items() if at(data, name) != value]
                    + [name for name in OTHERS if at(data, name)])


def rule(admin: Gitea, repo: str) -> None:
    """Step 11: the rule on main, which the tool reads back and compares. It does not change a rule that exists."""
    path = f"/repos/{gitea.ORG}/{repo}/branch_protections"
    state = find_or_make(admin, f"{path}/{gitea.BRANCH}", path, RULE)
    status, differ = stored_rule(admin, repo)
    if status != 200 or differ:
        stop(f"step 11: the stored rule on {gitea.BRANCH} (status {status}) differs from the sent rule in: "
             f"{', '.join(differ)}")
    say(f"rule on {gitea.BRANCH}: {state}, {len(RULE)} of {len(RULE)} fields equal")


def labels(admin: Gitea, repo: str) -> None:
    """The labels of the board, a step with no number: the 13 names of gitea.LABELS, which the card program
    (lifecycle/crew.py) puts on its cards. A stage label is exclusive, so that one label call of the program moves a
    card from one stage to another, and needs/person is not. The tool makes each of the 13 that the label list
    lacks. One that is there more than once, or with another exclusive value, stops the tool before it makes a
    label: it changes no label that it finds. So does a row of the list with no usable name. The tool compares no
    color, which the server gives back with no #, and it reads no label with another name. The color of a stage
    label is the one that ran in the board test."""
    path = f"/repos/{gitea.ORG}/{repo}/labels"
    exclusive = {name: name.startswith(gitea.STAGE_LABEL) for name in gitea.LABELS}  # the wanted value of each name
    rows = admin.pages(path)
    if not all(isinstance(at(row, "name"), str) for row in rows):
        stop("labels of the board: a row of the label list has no usable name")
    held = {name: [row for row in rows if row["name"] == name] for name in gitea.LABELS}
    for name, same in held.items():
        if len(same) > 1:
            stop(f"labels of the board: {name} is there {len(same)} times")
        if same and same[0].get("exclusive") is not exclusive[name]:
            stop(f"labels of the board: {name} is there with another exclusive value")
    missing = [name for name in gitea.LABELS if not held[name]]
    for name in missing:
        want(admin.call("POST", path, {"name": name, "color": "#1d76db" if exclusive[name] else "#d93f0b",
                                       "exclusive": exclusive[name]}), 201, f"POST {path}")
    say(f"labels of the board: {len(missing)} made, {len(held) - len(missing)} there")


def first_push(admin: Gitea, sync: str, path: Path, repo: str, branch: str) -> None:
    """Step 12: when the repository has no main, push the commit of the checkout's origin ref of its default branch
    to main, with the token of crew-sync, and read the branch back. The tool runs no fetch."""
    route = f"/repos/{gitea.ORG}/{repo}/branches/{gitea.BRANCH}"
    if there(admin, route):
        say(f"{gitea.BRANCH}: there")
        return
    code, out, err = git(["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}^{{commit}}"], path)
    commit = out.strip()
    if code not in (0, 1):  # --verify --quiet gives 1 for a ref that is missing, so another code has another cause
        stop(failure(f"step 12: git rev-parse in {path}", code, err))
    if code != 0 or not commit:
        stop(f"step 12: {path} has no commit at refs/remotes/origin/{branch}: fetch it and run again")
    code, tail = Gitea(sync).push(path, repo, f"{commit}:refs/heads/{gitea.BRANCH}")
    if code != 0:
        stop(f"step 12: the push of {gitea.BRANCH} by crew-sync gave {code}: {tail}")
    if at(want(admin.call("GET", route), 200, f"step 12: GET {route} after the push"), "commit", "id") != commit:
        stop(f"step 12: after the push, {gitea.BRANCH} on the server is not at {commit[:12]}")
    say(f"{gitea.BRANCH}: pushed {commit[:12]}")


def end_admin(admin: Gitea, name: str) -> tuple[bool, int, int | None]:
    """Step 14: delete each token of the admin account, then see that the server refuses the run's token. Returns
    (whether each token is gone, the count of tokens found, the first status that was not the wanted one, else the
    last status). The row with the run's own name goes last, because its token signs the other deletes. A delete
    that does not give 204, or gets no answer, does not end the deletes: the run's own token would stay live behind
    it. A status of None is a call with no answer."""
    rows, wrong, status = [], [], None
    try:
        rows = admin.pages(f"/users/{ADMIN}/tokens", basic=True)
        for row in sorted(rows, key=lambda row: at(row, "name") == name):
            try:
                status, _ = admin.call("DELETE", f"/users/{ADMIN}/tokens/{at(row, 'id')}", basic=True)
            except GiteaError as exc:
                status = exc.status
            if status != 204:
                wrong.append(status)
        status, _ = admin.call("GET", "/version")
        if status not in (401, 403):
            wrong.append(status)
    except GiteaError as exc:
        wrong.append(exc.status)
    return not wrong, len(rows), wrong[0] if wrong else status


def setup(path: Path) -> int:
    """Steps 1 to 14, with the labels of the board after step 11. Step 14 runs in finally, also after a failure and
    after Ctrl-C."""
    repo, branch = target(path)
    config.GITEA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)  # before the tool makes a thing to save there
    container(make=True)
    admin = name = None
    gone = True
    try:
        admin, name = admin_token(make_account=True)
        first_use(admin)
        old = role_accounts(admin)
        owner_account(admin)
        tokens = role_tokens(admin, old)
        say(f"organization {gitea.ORG}: " + find_or_make(admin, f"/orgs/{gitea.ORG}", "/orgs",
                                                         {"username": gitea.ORG, "visibility": "private"}))
        repository(admin, repo)
        teams(admin, repo)
        rule(admin, repo)  # after the teams: before them the server drops crew-review-diff from the approvals list
        labels(admin, repo)
        # step 13 runs before step 12: at the push, a kept token that the server no longer knows fails with no remedy
        refused = []
        for role in gitea.ROLES:  # the one test that a kept token file still fits the server
            status, data = Gitea(tokens[role]).call("GET", f"/repos/{gitea.ORG}/{repo}")
            if status in (401, 403, 404):  # the server does not know the token, or the token does not read
                refused.append(f"{role} (status {status})")
            else:
                want((status, data), 200, f"step 13: GET /repos/{gitea.ORG}/{repo} with the token of {role}")
        if refused:
            stop(f"the server refused the token of {', '.join(refused)}: delete the token file of each in "
                 f"{config.GITEA_DIR} and run again")
        say(f"role tokens: each of the {len(gitea.ROLES)} reads {gitea.ORG}/{repo}")
        first_push(admin, tokens["crew-sync"], path, repo, branch)
    except GiteaError as exc:
        stop(str(exc))
    finally:
        if admin is not None:
            gone, count, status = end_admin(admin, name)
            # no stop() here: it would take the place of an error that is on its way to main
            say(f"admin tokens: {count} found, {count} deleted" if gone else "FAIL " + LEFT.format(name, status))
    if not gone:
        return 1
    say("done")
    return 0


def verdict(topic: str, facts: str, wrong: list[str]) -> tuple[bool, str]:
    """The result of a check: whether it passed, and its facts or what is wrong."""
    return not wrong, f"{topic}: {'; '.join(wrong) or facts}"


def past_client(method: str, path: str, token: str, body: dict | None = None) -> tuple[int, object]:
    """One call that the client refuses, a merge call or a status read, with a role token in the tool's own request.
    Its record goes to the tool's own list, which check 14 reads."""
    record = {"method": method, "path": path, "status": None}
    calls.append(record)
    record["status"], data = gitea.request(method, "/api/v1" + path, f"token {token}", body)
    return record["status"], data


def check_image() -> tuple[bool, str]:
    """Check 1: the image of the running container has the pinned digest."""
    code, out, err = docker(["inspect", "--format", "{{.Image}}", CONTAINER])
    if code == 0:
        code, out, err = docker(["image", "inspect", "--format", "{{json .RepoDigests}}", out.strip()])
    if code != 0:
        return False, f"not run: {failure('docker inspect', code, err)}"
    try:
        digests = json.loads(out)
    except ValueError:
        digests = None
    passed = isinstance(digests, list) and IMAGE in digests
    return passed, f"image: the running image {'has' if passed else 'does not have'} the pinned digest"


def check_signin() -> tuple[bool, str]:
    """Check 2: with no sign-in the server shows no repository list and makes no account."""
    view, _ = gitea.request("GET", "/explore/repos")
    signup, _ = gitea.request("POST", "/user/sign_up")
    passed = (300 <= view < 400 or view in (401, 403)) and signup == 403
    return passed, f"no sign-in: /explore/repos gave {view}, sign-up gave {signup}"


def check_ports() -> tuple[bool, str]:
    """Check 3: docker publishes the one port of the server, on 127.0.0.1 only."""
    code, out, err = docker(["port", CONTAINER])
    if code != 0:
        return False, f"not run: {failure('docker port', code, err)}"
    line = f"3000/tcp -> 127.0.0.1:{gitea.PORT}"
    if out.strip().splitlines() == [line]:
        return True, f"ports: {line} and no other. No claim about an SSH process in the container"
    return False, f"ports: docker port did not print the one line {line}"


def settings_gaps() -> list[str] | str:
    """For check 13: the names of the checked keys that the server's settings file does not hold with the wanted
    value, or a text with the reason why the file was not read. The file holds the server's key and its internal
    token, so its text stays in this function: no value and no line of it is returned or raised."""
    code, text, err = docker([*IN, "sh", "-c", 'cat "$GITEA_CUSTOM/conf/app.ini"'])
    if code != 0:
        return failure("the read of the settings file", code, err)
    # a name that no file can hold: a [DEFAULT] section of the file gives no value to another one, as in Gitea's reader
    parser = configparser.ConfigParser(interpolation=None, strict=False, default_section="\n")
    try:
        parser.read_string("[top]\n" + text)  # the file has keys before its first section
    except configparser.Error:  # the error's text can hold lines of the file
        return "the settings file does not parse"
    gaps = [] if parser.get("security", "SECRET_KEY", fallback="") else ["[security] SECRET_KEY"]
    return gaps + [f"[{section}] {key}" for section, key, value in SETTINGS[:9]
                   if parser.get(section, key, fallback=None) != value]


def check_settings() -> tuple[bool, str]:
    """Check 13: the settings file holds a SECRET_KEY that is not empty, and the nine other keys with the values of
    step 2. The check cannot compare the key with the generated one: the tool keeps no copy of it."""
    gaps = settings_gaps()
    if isinstance(gaps, str):
        return False, f"not run: {gaps}"
    return verdict("settings file", "SECRET_KEY is set, and 9 of 9 other keys have the sent values",
                   [f"missing or with another value: {', '.join(gaps)}"] if gaps else [])


def check_secrets(clients: list[Gitea]) -> tuple[bool, str]:
    """Check 14: no secret of the run is in a line of said, which holds each line before its mask, in a call record
    of a client, or in a record of the tool's own list."""
    records = [record for client in clients for record in client.calls] + calls
    lines, held = (sum(any(value in text for value in secret_values) for text in texts)
                   for texts in (said, [str(record) for record in records]))
    return verdict("secrets", f"{len(secret_values)} values looked for in {len(said)} lines and {len(records)} call "
                   "records, none found",
                   [f"a secret is in {lines} lines and {held} call records"] if lines or held else [])


class Scratch:
    """The scratch repository of one check run, its clone and the checks that write. With it the item repository
    gets no test commit."""

    def __init__(self, admin: Gitea, tokens: dict[str, str], repo: str) -> None:
        self.admin, self.tokens, self.repo = admin, tokens, repo
        self.board, self.sync, self.author, self.review = (Gitea(tokens[role]) for role in gitea.ROLES)
        self.name = f"crew-check-{secrets.token_hex(4)}"
        self.path = f"/repos/{gitea.ORG}/{self.name}"
        self.made, self.work = False, None
        self.ids: dict[str, str] = {}  # the commit id of each name in COMMITS
        self.numbers: dict[str, int] = {}  # the number of each pull request that a check found, by its title

    def make(self) -> str | None:
        """Make the repository with the four role teams and the rule, and the clone with the commits. Returns None,
        or the reason why no check on the scratch repository can run. The reason names the repository: after a POST
        with no answer or with an error status it can be on the server, and the tool sends no DELETE for it."""
        try:
            want(self.admin.call("POST", f"/orgs/{gitea.ORG}/repos", new_repository(self.name)), 201,
                 "POST of the scratch repository")
            self.made = True
            ids = {at(row, "name"): at(row, "id") for row in self.admin.pages(f"/orgs/{gitea.ORG}/teams")}
            for role in gitea.ROLES:
                want(self.admin.call("PUT", f"/teams/{ids.get(role)}/repos/{gitea.ORG}/{self.name}"), 204,
                     f"PUT of the scratch repository in the team {role}")
            want(self.admin.call("POST", f"{self.path}/branch_protections", RULE), 201, "POST of the rule")
            self.work = tempfile.mkdtemp(prefix="ontofactory-gitea-check-")
            self.git("init", "-q")
            for name, parent in COMMITS:
                if parent:
                    self.git("checkout", "-q", "--detach", self.ids[parent])
                else:  # the first commit holds a workflow file for Gitea and one for GitHub, for check 10
                    for folder in (".gitea", ".github"):
                        Path(self.work, folder, "workflows").mkdir(parents=True)
                        Path(self.work, folder, "workflows", "check.yml").write_text(WORKFLOW, encoding="utf-8",
                                                                                     newline="\n")
                Path(self.work, "README").write_text(name + "\n", encoding="utf-8", newline="\n")
                self.git("add", "-A", "-f")  # -f: a global ignore rule of the person must keep no file out
                self.git("commit", "-q", "-m", name)
                self.ids[name] = self.git("rev-parse", "HEAD")
        except GiteaError as exc:
            return f"the scratch repository {self.name} is not ready: {exc}"
        return None

    def remove(self) -> bool:
        """Delete the repository on the server, then the clone. False when the repository is still there."""
        gone = True
        if self.made:
            try:
                gone = self.admin.call("DELETE", self.path)[0] == 204 and self.admin.call("GET", self.path)[0] == 404
            except GiteaError:
                gone = False
            say(f"scratch repository {self.name}: {'removed' if gone else 'FAIL it is still on the server'}")
        if self.work:
            for folder, _, names in os.walk(self.work):  # on Windows git's read-only object files stop rmtree
                for name in names:
                    os.chmod(os.path.join(folder, name), stat.S_IWRITE)
            shutil.rmtree(self.work, ignore_errors=True)
        return gone

    def git(self, *args: str) -> str:
        """The output of one git command in the clone, which must give code 0."""
        code, out, err = git([*IDENT, *args], self.work)
        if code != 0:
            raise GiteaError(failure(f"git {args[0]} in the clone", code, err))
        return out.strip()

    def push(self, client: Gitea, refspec: str, *options: str) -> int | None:
        """The exit code of one push from the clone to the scratch repository."""
        return client.push(self.work, self.name, refspec, options)[0]

    def main_is(self, commit: str) -> bool:
        status, data = self.admin.call("GET", f"{self.path}/branches/{gitea.BRANCH}")
        return status == 200 and at(data, "commit", "id") == self.ids[commit]

    def find(self, title: str, head: str) -> None:
        """Find the number of a pull request that a push opened: the list of open pull requests must have one row
        with the title, at the head commit."""
        rows = [row for row in self.author.pages(f"{self.path}/pulls?state=open") if at(row, "title") == title]
        number = at(rows[0], "number") if len(rows) == 1 else None
        if not isinstance(number, int) or at(rows[0], "head", "sha") != self.ids[head]:
            raise GiteaError(f"the open pull requests do not have one row {title} with the head {head}")
        self.numbers[title] = number

    def pull(self, title: str) -> str:
        """The path of the pull request with a title, which an earlier check found."""
        if title not in self.numbers:
            raise GiteaError(f"the pull request {title} was not opened")
        return f"{self.path}/pulls/{self.numbers[title]}"

    def rule(self) -> tuple[bool, str]:
        """Check 4: the stored rule, on the item repository and on the scratch repository, and the item repository
        is private, has main on the server, and has main as its default branch and no other default target branch
        (branch_fault). A setup run that stopped before its first push leaves a repository with no main."""
        wrong = []
        for where, repo in ((self.repo, self.repo), ("the scratch repository", self.name)):
            status, differ = stored_rule(self.admin, repo)
            if status != 200 or differ:
                wrong.append(f"on {where} the read gave {status} and these fields differ: {', '.join(differ)}")
        item = f"/repos/{gitea.ORG}/{self.repo}"
        status, data = self.admin.call("GET", item)
        if status != 200 or at(data, "private") is not True:
            wrong.append(f"{self.repo} does not read as private (status {status})")
        # a read that failed, or whose answer is no JSON object, shows no branch setting
        if fault := branch_fault(data) if status == 200 and isinstance(data, dict) else "":
            wrong.append(f"on {self.repo} {fault}")
        status, _ = self.admin.call("GET", f"{item}/branches/{gitea.BRANCH}")
        if status == 404:  # a setup run stops at a branch fault before its push, so no advice beside one
            wrong.append(f"{self.repo} has no {gitea.BRANCH} on the server (status {status})"
                         + ("" if fault else ": run the tool without --check"))
        elif status != 200:
            wrong.append(f"the read of {gitea.BRANCH} on {self.repo} gave status {status}")
        return verdict("rule", f"{len(RULE)} of {len(RULE)} fields equal on {self.repo} and on the scratch "
                       f"repository, and {self.repo} is private and has {gitea.BRANCH}, its default branch", wrong)

    def pushes(self) -> tuple[bool, str]:
        """Check 5: crew-sync moves main forward. The server refuses a push to main by crew-author and a push by
        crew-sync that drops a commit, and a refusal counts only while main stays at c1. The accepted push of
        crew-author, which opens the pull request check-a, shows that its token can push at all."""
        ids, main = self.ids, f"refs/heads/{gitea.BRANCH}"
        first = self.push(self.sync, f"{ids['c0']}:{main}")
        forward = self.push(self.sync, f"{ids['c1']}:{main}")
        moved = self.main_is("c1")
        opened = self.push(self.author, f"{ids['a1']}:refs/for/{gitea.BRANCH}", "topic=check-a", "title=check-a")
        refused = self.push(self.author, f"{ids['x1']}:{main}")
        kept = self.main_is("c1")
        dropping = self.push(self.sync, f"+{ids['c0']}:{main}")
        kept = self.main_is("c1") and kept
        return verdict("pushes to main", f"crew-sync forward {forward}, crew-author refused {refused}, crew-sync "
                       f"dropping push refused {dropping}, main is {ids['c1'][:12]}", [text for good, text in (
                           (first == 0 and forward == 0 and moved,
                            f"crew-sync's pushes of c0 and c1 gave {first} and {forward}, and main at c1 is {moved}"),
                           (opened == 0, f"crew-author's push that opens a pull request gave {opened}"),
                           (refused not in (0, None), f"crew-author's push to main gave {refused}"),
                           (dropping not in (0, None), f"crew-sync's dropping push gave {dropping}"),
                           (kept, "main moved after a refused push")) if not good])

    def own_review(self) -> tuple[bool, str]:
        """Check 6: the server refuses the author's approval and rejection of its own pull request, with the text of
        that rule, and stores no review. The route gives 422 for other causes too, so the status alone shows
        nothing."""
        self.find("check-a", "a1")
        reviews = self.pull("check-a") + "/reviews"
        body = {"event": "APPROVED", "body": "check 6", "commit_id": self.ids["a1"]}
        approval = self.author.call("POST", reviews, body)
        rejection = self.author.call("POST", reviews, {**body, "event": "REQUEST_CHANGES"})
        stored = len(self.author.pages(reviews))
        return verdict("own review", "approval 422, rejection 422, no review stored", [text for good, text in (
            (approval[0] == 422 and "approve your own pull is not allowed" in str(at(approval[1], "message")),
             f"the approval gave {approval[0]}, with or without the text of the own-pull rule"),
            (rejection[0] == 422 and "reject your own pull is not allowed" in str(at(rejection[1], "message")),
             f"the rejection gave {rejection[0]}, with or without the text of the own-pull rule"),
            (not stored, f"{stored} reviews are stored")) if not good])

    def outside_approval(self) -> tuple[bool, str]:
        """Check 7: an approval by crew-board, which the approvals list does not name, is stored as an approval that
        is not official."""
        reviews = self.pull("check-a") + "/reviews"
        status, _ = self.board.call("POST", reviews, {"event": "APPROVED", "body": "check 7",
                                                      "commit_id": self.ids["a1"]})
        rows = [row for row in self.board.pages(reviews) if at(row, "user", "login") == "crew-board"]
        state, official = (json.dumps(at(rows[0] if rows else None, name)) for name in ("state", "official"))
        return verdict("crew-board approval", f"stored, state {state}, official {official}", [text for good, text in (
            (status == 200, f"the approval gave {status}"),
            (len(rows) == 1 and (state, official) == ('"APPROVED"', "false"),
             f"{len(rows)} reviews of crew-board are stored, or the one has state {state} and official {official}"))
            if not good])

    def second_push(self) -> tuple[bool, str]:
        """Check 8: after a second push to a pull request, the first read of its reviews has the official approval
        of crew-review-diff as stale and dismissed, and its rejection on the other pull request as stale."""
        check_a = self.pull("check-a")
        want(self.review.call("POST", check_a + "/reviews", {"event": "APPROVED", "body": "check 8",
                                                             "commit_id": self.ids["a1"]}),
             200, "the approval by crew-review-diff")
        opened = self.push(self.author, f"{self.ids['b1']}:refs/for/{gitea.BRANCH}", "topic=check-b", "title=check-b")
        if opened != 0:
            raise GiteaError(f"crew-author's push that opens the pull request check-b gave {opened}")
        self.find("check-b", "b1")
        # the rejection has a body: the server answers 422 to a rejection with an empty one
        want(self.review.call("POST", self.pull("check-b") + "/reviews",
                              {"event": "REQUEST_CHANGES", "body": "check 8", "commit_id": self.ids["b1"]}),
             200, "the rejection by crew-review-diff")
        pushed, rows = [], {}
        for title, head in (("check-a", "a2"), ("check-b", "b2")):
            pushed.append(self.push(self.author, f"{self.ids[head]}:refs/for/{gitea.BRANCH}", f"topic={title}",
                                    f"title={title}"))
            rows[title] = self.review.pages(self.pull(title) + "/reviews")  # the next call after the push

        def shown(title: str, login: str, *names: str) -> list[str]:
            row = next((row for row in rows[title] if at(row, "user", "login") == login), None)
            return [json.dumps(at(row, name)) for name in names]

        approval = shown("check-a", "crew-review-diff", "state", "official", "stale", "dismissed")
        rejection = shown("check-b", "crew-review-diff", "state", "stale", "dismissed")
        facts = ("approval state {} official {} stale {} dismissed {}; rejection state {} stale {} dismissed {}; "
                 "crew-board approval stale {} dismissed {}").format(
                     *approval, *rejection, *shown("check-a", "crew-board", "stale", "dismissed"))
        if pushed != [0, 0]:
            facts += f"; the second pushes gave {pushed[0]} and {pushed[1]}"
        return (pushed == [0, 0] and approval == ['"APPROVED"', "true", "true", "true"]
                and rejection[:2] == ['"REQUEST_CHANGES"', "true"]), f"after a second push: {facts}"

    def new_head(self) -> tuple[bool, str]:
        """Check 12: the server refuses an update of a pull request that drops its old head, and takes it with the
        push option force-push."""
        check_b = self.pull("check-b")
        update = (f"{self.ids['b3']}:refs/for/{gitea.BRANCH}", "topic=check-b", "title=check-b")
        refused = self.push(self.author, *update)
        kept = at(self.author.call("GET", check_b)[1], "head", "sha") == self.ids["b2"]
        forced = self.push(self.author, *update, "force-push")
        moved = at(self.author.call("GET", check_b)[1], "head", "sha") == self.ids["b3"]
        return verdict("update without the old head", f"refused {refused} without force-push, accepted with it",
                       [text for good, text in (
                           (refused not in (0, None), f"the push without force-push gave {refused}"),
                           (kept, "the head is not b2 after the push without force-push"),
                           (forced == 0, f"the push with force-push gave {forced}"),
                           (moved, "the head is not b3 after the push with force-push")) if not good])

    def merge_calls(self) -> tuple[bool, str]:
        """Check 9: no role account merges. The merge list refuses three of them with 405 and its text, and
        crew-sync, which cannot read pull requests, gets 404 or that refusal."""
        check_a, shown, wrong = self.pull("check-a"), [], []
        for role in gitea.ROLES:
            for attempt in range(6):  # `Please try again later` is no answer: at most 5 more calls, 2 s apart
                status, data = past_client("POST", check_a + "/merge", self.tokens[role],
                                           {"do": "merge", "head_commit_id": self.ids["a2"]})
                if status != 405 or "Please try again later" not in str(at(data, "message")) or attempt == 5:
                    break
                pause(2)
            shown.append(f"{role} {status}")
            if not (status == 405 and "User not allowed to merge PR" in str(at(data, "message"))
                    or status == 404 and role == "crew-sync"):
                wrong.append(f"the merge call of {role} gave {status} and not the refusal of the merge list")
        status, data = self.admin.call("GET", check_a)
        if status != 200 or at(data, "merged") is not False:
            wrong.append("the pull request does not read as not merged")
        if not self.main_is("c1"):
            wrong.append("main is not at c1")
        return verdict("merge calls", f"{', '.join(shown)}; not merged", wrong)

    def workflow_files(self) -> tuple[bool, str]:
        """Check 10: the workflow files of the first commit start no run and set no status, at once and 10 s later.
        The runs call is the admin's: a role account gets 403 there, which shows nothing about runs."""
        wrong = []
        for when in ("at once", "after 10 s"):
            if when == "after 10 s":
                pause(10)
            status, data = self.admin.call("GET", f"{self.path}/actions/runs")
            if status != 200 or at(data, "total_count") != 0:
                wrong.append(f"{when} the runs call gave {status}, with or without a total_count of 0")
            for name in ("c0", "c1", "a2", "b3"):
                status, data = past_client("GET", f"{self.path}/commits/{self.ids[name]}/statuses?limit=50&page=1",
                                           self.tokens["crew-author"])
                if status != 200 or data != []:
                    wrong.append(f"{when} the status read of {name} gave {status}, with or without an empty list")
        return verdict("workflow files", "no run (total_count 0) and no status on 4 commits, at once and after 10 s",
                       wrong)

    def author_closes(self) -> tuple[bool, str]:
        """Check 11: crew-author comments on its pull request and closes it."""
        check_a = self.pull("check-a")
        comment, _ = self.author.call("POST", f"{self.path}/issues/{self.numbers['check-a']}/comments",
                                      {"body": "check 11"})
        close, _ = self.author.call("PATCH", check_a, {"state": "closed"})
        status, data = self.admin.call("GET", check_a)
        return verdict("crew-author", f"comment {comment}, close {close}, the pull request reads closed and not "
                       "merged", [text for good, text in (
                           (comment == 201, f"the comment gave {comment}"), (close == 201, f"the close gave {close}"),
                           (status == 200 and at(data, "state") == "closed" and at(data, "merged") is False,
                            "the pull request does not read closed and not merged")) if not good])


def check(path: Path) -> int:
    """--check: the 15 checks, in the order 1, 2, 3, 13, 4, 5, 6, 7, 8, 12, 9, 10, 11, then the removal of the
    scratch repository, then 15, then 14, which reads each line before it. The mode makes nothing of the setup.
    When the first call with the admin token fails, the run prints the line of check 15 and then the FAIL line of
    that call, and runs no other check."""
    repo, _ = target(path)
    container(make=False)
    tokens = kept_tokens()
    if len(tokens) < len(gitea.ROLES):
        stop("a role token file is missing: run the tool without --check first")
    # the read that the runner uses, so that the test is of what a new run's scan of an agent's output would have
    digests = config.gitea_digest_set()
    if absent := [role for role in gitea.ROLES if hashlib.sha256(tokens[role].encode()).hexdigest() not in digests]:
        stop(f"{config.gitea_digests().name} does not give the digest of the token of {', '.join(absent)}, so the "
             "file does not let the runner find that token in an agent's output: run the tool without --check, which "
             "writes the file again. Delete the role token files first when you do not know what changed the file")
    failed: list[str] = []

    def line(number: int, run) -> None:
        """One check: its line, and its name for the last line when it did not pass."""
        try:
            passed, facts = run()
        except GiteaError as exc:
            passed, facts = False, f"not run: {exc}"
        say(f"check {number:02d} {'pass' if passed else 'FAIL'} {facts}")
        if not passed:
            failed.append(f"check {number:02d}")

    admin = name = scratch = early = None
    try:
        admin, name = admin_token(make_account=False)
        first_use(admin)
        for number, run in ((1, check_image), (2, check_signin), (3, check_ports), (13, check_settings)):
            line(number, run)
        scratch = Scratch(admin, tokens, repo)
        try:
            why = scratch.make()
            for number, run in ((4, scratch.rule), (5, scratch.pushes), (6, scratch.own_review),
                                (7, scratch.outside_approval), (8, scratch.second_push), (12, scratch.new_head),
                                (9, scratch.merge_calls), (10, scratch.workflow_files), (11, scratch.author_closes)):
                line(number, run if why is None else lambda: (False, f"not run: {why}"))
        finally:
            if not scratch.remove():
                failed.append(f"the scratch repository {scratch.name} is still on the server")
    except GiteaError as exc:
        early = str(exc)  # no stop() here: the line of check 15 comes first, so that the FAIL line is the last line
    finally:  # check 15 is step 14: it runs also after a failure and after Ctrl-C
        if admin is not None:
            gone, count, status = end_admin(admin, name)
            line(15, lambda: (gone, f"admin tokens: {count} found, {count} deleted, the run's token gets {status}"
                              if gone else LEFT.format(name, status)))
    if early:  # before check 14, which reads the clients of a scratch repository that this run can lack
        stop("; ".join([early, *failed]))
    line(14, lambda: check_secrets([admin, scratch.board, scratch.sync, scratch.author, scratch.review]))
    if failed:
        stop("; ".join(failed))
    say("PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--repo", type=Path, default=Path("."), metavar="PATH",
                   help="the checkout of the target repository, the folder with .ontofactory/config.toml "
                        "(default: the current folder)")
    p.add_argument("--check", action="store_true",
                   help="make nothing of the setup, and run the 15 checks on the running server")
    args = p.parse_args(argv)
    try:
        return check(args.repo) if args.check else setup(args.repo)
    except KeyboardInterrupt:  # Python's traceback would hold the text of an error that was on its way, with no mask
        stop("interrupted")
    except Exception as exc:  # an error that the tool did not expect goes through the mask too, with no traceback
        stop(f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    sys.exit(main())
