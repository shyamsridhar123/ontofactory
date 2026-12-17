"""The drill runner (tools/drill_runner.py, issue #68): one scheduled turn of the live drills. It loads the target
repository's config and the operator's variables file, and it takes the shift's lease. It runs cell_check.py when
[engine] cell is on. It runs spoof_check.py and then spoof_check.py --cleanup when [project] github_app is on. It runs
the intake drill on the probe issue that --probe-issue names. It appends one line per drill to a drill log beside the
shift log. The line holds the drill's name, its result (passed, failed or skipped), the time and the lease time. A
drill that fails or cannot start adds its output to STOP. While STOP exists, while a shift holds the lease, or while a
call's token file or a cell container exists, it runs no drill. tools/shift_task.py registers it as a second task.

Every process that the code under test starts goes to World.popen, so no drill, gh, docker or schtasks command runs."""

import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

import pytest

from ontofactory import config as config_mod
from ontofactory.config import from_dict
from ontofactory.engine import app, claude
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle import shift as shift_mod
from ontofactory.lifecycle.intake import GO_LABEL

ROOT = Path(__file__).resolve().parents[1]
OPERATOR, APP_BOT, APP_TOKEN = "operator-a", "factory-app[bot]", "fake-installation-token"
ISSUE = "repos/o/r/issues/7"
CELL_FAIL = "cell_check: FAIL cell reached\n"
CELL_NO_DOCKER = f"cell_check: FAIL no docker or no {claude.CELL_IMAGE} image\n"
SHIFT_CONFIG = from_dict({"project": {"github": "o/r"}, "intake": {"allow": [OPERATOR]},
                          "engine": {"day_cap_usd": 5.0}})
REAL_MONOTONIC, REAL_TIME = time.monotonic, time.time


def filtered(data, jq):
    """gh's --jq for the filters a drill may use: none, .[] and .field."""
    if jq is None:
        return json.dumps(data)
    if jq == ".[]":
        return "".join(json.dumps(row) + "\n" for row in data)
    value = data.get(jq.lstrip(".")) if isinstance(data, dict) else None
    return (value if isinstance(value, str) else json.dumps(value)) + "\n"


class Proc:
    """A Popen that starts no process. World.handle gives its exit code and output."""

    def __init__(self, world, argv, env, kwargs):
        self.args, self.pid, self.returncode, self.stdin = argv, 4242, None, None
        self._world, self._env, self._kwargs, self._done = world, env, kwargs, None
        self.stdout = self.stderr = None
        if kwargs.get("stdin") != subprocess.PIPE:  # no input comes, so the answer is ready now
            self._answer(None)

    def _answer(self, stdin):
        if self._done is None:
            code, out, err = self._world.handle(self.args, self._env, stdin)
            text = any(self._kwargs.get(k) for k in ("text", "universal_newlines", "encoding", "errors"))
            stream = io.StringIO if text else (lambda s: io.BytesIO(s.encode("utf-8")))
            target = self._kwargs.get("stdout")
            if hasattr(target, "write"):  # output to a file that the caller opened
                target.write(out if "b" not in getattr(target, "mode", "") else out.encode("utf-8"))
            self.stdout = stream(out) if target == subprocess.PIPE else None
            self.stderr = stream(err) if self._kwargs.get("stderr") == subprocess.PIPE else None
            self._done = code

    def communicate(self, input=None, timeout=None):
        self._answer(input)
        self.returncode = self._done
        return (self.stdout.read() if self.stdout else None), (self.stderr.read() if self.stderr else None)

    def wait(self, timeout=None):
        self._answer(None)
        self.returncode = self._done
        return self._done

    def poll(self):
        return self.wait()

    def kill(self):
        pass

    terminate = kill

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class World:
    """The fake machine: the probe issue 7 in o/r, the probe pull requests, the cell containers and what each drill
    does. popen stands in for subprocess.Popen and records each command with its environment."""

    def __init__(self):
        self.calls = []  # (argv, env)
        self.author, self.state, self.labels, self.events = OPERATOR, "CLOSED", set(), []
        self.events_lag = False  # True: the issue events read never shows the label
        self.view_fails = False  # True: GitHub does not give the probe issue
        self.prs, self.containers = set(), []
        self.cell = self.spoof = "pass"  # pass or fail; cell also: cannot start, docker
        self.during_cell = None  # called while cell_check.py runs
        self.clock = 0.0  # seconds that the code under test slept

    def sleep(self, seconds):
        self.clock += max(seconds, 0)

    def popen(self, argv, *args, **kwargs):
        argv = argv.split() if isinstance(argv, str) else [str(a) for a in argv]
        env = dict(kwargs.get("env") or os.environ)
        self.calls.append((argv, env))
        if self.cell == "cannot start" and "cell_check.py" in names(argv):
            raise FileNotFoundError(2, "the fake cannot start cell_check.py")
        return Proc(self, argv, env, kwargs)

    def handle(self, argv, env, stdin):
        """(exit code, stdout, stderr) of one command."""
        if "cell_check.py" in names(argv):
            if self.during_cell:
                self.during_cell()
            return {"pass": (0, "cell_check: PASS\n", ""), "fail": (1, CELL_FAIL, ""),
                    "docker": (1, CELL_NO_DOCKER, "")}[self.cell]
        if "spoof_check.py" in names(argv):
            if "--cleanup" in argv:
                closed, self.prs = self.prs, set()
                return 0, "".join(f"spoof_check: closed pull request {n}\n" for n in sorted(closed)), ""
            self.prs.add(90)
            return (0, "spoof_check: PASS\n", "") if self.spoof == "pass" else (1, "spoof_check: FAIL merged\n", "")
        if names(argv)[0] in ("gh", "gh.exe"):
            actor = APP_BOT if env.get("GH_TOKEN") == APP_TOKEN else OPERATOR
            code, out = self.gh(argv[1:], actor, stdin)
            return (0, out, "") if code == 0 else (code, "", out)
        if names(argv)[0] in ("docker", "docker.exe") and argv[1:2] == ["ps"]:
            return 0, "".join(f"{name}\n" for name in self.containers), ""
        return 0, "", ""

    def issue(self):
        return {"number": 7, "title": "Intake drill probe", "body": "", "state": self.state,
                "url": "https://github.com/o/r/issues/7", "createdAt": "2026-12-01T00:00:00Z",
                "author": {"login": self.author}, "labels": [{"name": n} for n in sorted(self.labels)]}

    def label(self, kind, name, actor):
        (self.labels.add if kind == "labeled" else self.labels.discard)(name)
        self.events.append({"event": kind, "label": {"name": name}, "actor": {"login": actor}})

    def gh(self, args, actor, stdin):
        jq = args[args.index("--jq") + 1] if "--jq" in args else None
        if args[:1] == ["api"]:
            return self.api(args[1:], actor, jq, stdin)
        if args[:2] == ["issue", "view"]:
            if self.view_fails:
                return 1, "HTTP 502: the fake GitHub is down"
            fields = args[args.index("--json") + 1].split(",") if "--json" in args else list(self.issue())
            return 0, filtered({k: v for k, v in self.issue().items() if k in fields}, jq)
        if args[:2] == ["issue", "edit"]:
            for i, arg in enumerate(args):
                kind = {"--add-label": "labeled", "--remove-label": "unlabeled"}.get(arg)
                for name in args[i + 1].split(",") if kind else ():
                    self.label(kind, name.strip(), actor)
            return 0, "https://github.com/o/r/issues/7\n"
        if args[:2] == ["label", "list"]:
            return 0, json.dumps([{"name": GO_LABEL}])
        if args[:2] == ["label", "create"]:
            return 0, ""
        return 1, f"the fake gh has no answer for: gh {' '.join(args)}"

    def api(self, args, actor, jq, stdin):
        method, endpoint, fields, i = "GET", None, [], 0
        while i < len(args):
            arg, value = args[i], args[i + 1] if i + 1 < len(args) else ""
            if arg in ("--method", "-X"):
                method = value.upper()
            elif arg in ("-f", "-F", "--field", "--raw-field"):
                fields.append(value)
            elif arg not in ("--jq", "-q", "--input", "-H", "--header", "--template", "-t", "--hostname"):
                if not arg.startswith("-") and endpoint is None:
                    endpoint = arg.lstrip("/").split("?")[0]
                i += 1
                continue
            i += 2
        if method == "GET" and (fields or "--input" in args):
            method = "POST"
        if endpoint == "user":
            return 0, filtered({"login": OPERATOR}, jq)
        if endpoint == f"{ISSUE}/events":
            return 0, filtered([] if self.events_lag else self.events, jq)
        if endpoint == ISSUE and method == "GET":
            if self.view_fails:
                return 1, "HTTP 502: the fake GitHub is down"
            return 0, filtered({"number": 7, "state": self.state.lower(), "user": {"login": self.author},
                                "labels": [{"name": n} for n in sorted(self.labels)]}, jq)
        if endpoint == f"{ISSUE}/labels" and method == "POST":
            body = json.loads(stdin) if stdin else {}
            for name in body.get("labels", []) + [f.split("=", 1)[1] for f in fields if f.startswith("labels[]=")]:
                self.label("labeled", name, actor)
            return 0, "[]"
        if endpoint and endpoint.startswith(f"{ISSUE}/labels/") and method == "DELETE":
            self.label("unlabeled", urllib.parse.unquote(endpoint.rsplit("/", 1)[1]), actor)
            return 0, "[]"
        return 1, f"the fake gh has no answer for: gh api {' '.join(args)}"


def names(argv):
    return [Path(a.replace("\\", "/")).name.lower() for a in argv]


def refuse(*args, **kwargs):
    raise AssertionError("the code under test ran a shell command")


def configure(repo, cell=True, github_app=True):
    (repo / ".ontofactory").mkdir(parents=True, exist_ok=True)
    (repo / ".ontofactory" / "config.toml").write_text(
        f'[project]\ngithub = "o/r"\ngithub_app = {str(github_app).lower()}\n\n[intake]\nallow = ["{OPERATOR}"]\n\n'
        f'[engine]\ncell = {str(cell).lower()}\nmodel = "example-deployment"\nday_cap_usd = 5.0\n'
        "usd_per_mtok = [5.0, 6.25, 0.5, 25.0]\n", encoding="utf-8")


@pytest.fixture
def world(monkeypatch, tmp_path):
    """The operator's folder and a target repository under tmp_path. Every process start, sleep and clock is faked."""
    dot = tmp_path / ".ontofactory"
    (dot / "github-app").mkdir(parents=True)
    (dot / "github-app" / "app.json").write_text(json.dumps({"app_id": 1, "key": str(dot / "key.pem")}))
    monkeypatch.setattr(runner_mod, "STOP_FILE", dot / "STOP")
    monkeypatch.setattr(shift_mod, "LEASE", dot / "shift.lease")
    monkeypatch.setattr(shift_mod, "LOG", dot / "shift.log")
    monkeypatch.setattr(config_mod, "OPERATOR_ENV", dot / "operator.env")
    monkeypatch.setattr(claude, "CELL_SECRET", dot / "cell" / "secret" / "token")
    monkeypatch.setattr(claude, "docker_cli", lambda: str(tmp_path / "bin" / "docker"))
    monkeypatch.setattr(app, "APP_DIR", dot / "github-app")
    monkeypatch.setattr(app, "AppToken", lambda repo, *args, **kwargs: lambda: APP_TOKEN)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setenv(claude.RESOURCE_ENV, "unset")
    monkeypatch.delenv(claude.RESOURCE_ENV)  # unset again after the test, also when the code under test set it
    w = World()
    monkeypatch.setattr(subprocess, "Popen", w.popen)
    monkeypatch.setattr(os, "system", refuse)
    monkeypatch.setattr(time, "sleep", w.sleep)
    monkeypatch.setattr(time, "monotonic", lambda: REAL_MONOTONIC() + w.clock)
    monkeypatch.setattr(time, "time", lambda: REAL_TIME() + w.clock)
    w.repo = tmp_path / "r"
    configure(w.repo)
    return w


def load(script):
    """A tools/ script as a module, loaded after the fixture set the paths that it reads."""
    spec = importlib.util.spec_from_file_location(Path(script).stem, ROOT / "tools" / script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def turn(world, *args):
    """One turn of tools/drill_runner.py with probe issue 7; its exit code."""
    try:
        code = load("drill_runner.py").main(["--repo", str(world.repo), "--probe-issue", "7", *args])
    except SystemExit as exc:
        code = exc.code
    return 1 if isinstance(code, str) else code or 0


def ran(world, script):
    """The commands that ran script, in order: (argv, env)."""
    return [(argv, env) for argv, env in world.calls if script in names(argv)]


def no_drill_ran(world):
    return not ran(world, "cell_check.py") and not ran(world, "spoof_check.py") and not world.events


def log_lines():
    """The lines of the drill log: the one .log file beside the shift log whose name says drill."""
    logs = [p for p in shift_mod.LOG.parent.iterdir() if p.suffix == ".log" and "drill" in p.name.lower()]
    assert len(logs) == 1, f"want one drill log beside the shift log, found {[p.name for p in logs]}"
    return logs[0].read_text(encoding="utf-8").splitlines()


def line(drill):
    found = [text for text in log_lines() if drill in text]
    assert len(found) == 1, f"want one {drill} line in the drill log, found {found}"
    return found[0]


def stop_text():
    return runner_mod.STOP_FILE.read_text(encoding="utf-8")


def never(*args):
    raise AssertionError("the shift built a runner")


def test_the_drill_log_gets_one_line_per_drill_with_its_name_result_time_and_lease_time(world):
    turn(world)
    first = log_lines()
    for drill in ("cell_check", "spoof_check", "intake"):
        text = line(drill)
        assert "pass" in text.lower(), text
        assert re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", text), f"no time in {text!r}"
        assert re.search(r"lease\D*\d", text, re.IGNORECASE), f"no lease time in {text!r}"
    turn(world)  # a second turn appends: the first turn's lines stay
    assert log_lines()[:len(first)] == first


def test_the_drill_runner_exits_0_when_all_drills_pass(world):
    assert turn(world) == 0
    assert len(ran(world, "cell_check.py")) == 1 and len(ran(world, "spoof_check.py")) == 2
    assert not runner_mod.STOP_FILE.exists()


def test_a_failed_drill_adds_its_output_to_stop_keeps_the_text_already_there_and_the_next_shift_starts_nothing(world):
    """A person writes STOP while cell_check.py runs, so STOP has text before the drill runner adds the output."""
    world.cell = "fail"
    world.during_cell = lambda: runner_mod.STOP_FILE.write_text("a person's note\n", encoding="utf-8")
    turn(world)
    assert "a person's note" in stop_text() and CELL_FAIL.strip() in stop_text()
    assert "fail" in line("cell_check").lower()
    assert shift_mod.shift(world.repo, SHIFT_CONFIG, make_runner=never) == "STOP is set: nothing starts"


@pytest.mark.parametrize("cell", ["cannot start", "docker"])
def test_a_drill_that_cannot_start_counts_as_failed(world, cell):
    """cannot start: the drill's process does not start. docker: cell_check.py finds no Docker and exits 1."""
    world.cell = cell
    turn(world)
    assert "fail" in line("cell_check").lower()
    assert "cell_check" in stop_text()


def test_while_stop_exists_the_drill_runner_runs_no_drill(world):
    runner_mod.STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    runner_mod.STOP_FILE.write_text("a person's reason\n", encoding="utf-8")
    turn(world)
    assert no_drill_ran(world)
    assert stop_text() == "a person's reason\n"  # the drill runner never deletes STOP


def test_while_a_shift_holds_the_lease_the_drill_runner_runs_no_drill_and_writes_nothing_to_stop(world):
    with shift_mod.lease() as held:
        assert held
        turn(world)
    assert no_drill_ran(world) and not runner_mod.STOP_FILE.exists()


@pytest.mark.parametrize("left", ["token file", "cell container"])
def test_while_a_call_runs_the_drill_runner_runs_no_drill_and_writes_nothing_to_stop(world, left):
    """cell_check.py fails while a call's token file exists, so the drill runner skips its turn instead."""
    if left == "token file":
        claude.CELL_SECRET.parent.mkdir(parents=True)
        claude.CELL_SECRET.write_text("a call's token", encoding="utf-8")
    else:
        world.containers = [claude.CELL_PREFIX + "0123456789ab"]
    turn(world)
    assert no_drill_ran(world) and not runner_mod.STOP_FILE.exists()


def test_with_engine_cell_off_the_drill_runner_skips_cell_check_and_says_so_in_its_log_line(world):
    configure(world.repo, cell=False)
    turn(world)
    assert ran(world, "cell_check.py") == []
    text = line("cell_check")
    assert "skip" in text.lower() and "[engine] cell" in text


def test_with_project_github_app_off_the_drill_runner_skips_spoof_check_and_says_so_in_its_log_line(world):
    configure(world.repo, github_app=False)
    turn(world)
    assert ran(world, "spoof_check.py") == []
    text = line("spoof_check")
    assert "skip" in text.lower() and "[project] github_app" in text


def test_with_the_foundry_resource_only_in_the_operators_variables_file_cell_check_probes_its_host(world):
    """cell_check.py reads the resource from its environment only, and probes <resource>.services.ai.azure.com. The
    drill runner loads the operator's variables file, so the drill's environment has the resource. It also passes
    --model with [engine] model, because cell_check.py's default is a fixed deployment."""
    config_mod.OPERATOR_ENV.parent.mkdir(parents=True, exist_ok=True)
    config_mod.OPERATOR_ENV.write_text(f"{claude.RESOURCE_ENV}=example-foundry\n", encoding="utf-8")
    turn(world)
    [(argv, env)] = ran(world, "cell_check.py")
    assert env.get(claude.RESOURCE_ENV) == "example-foundry"
    assert argv[argv.index("--model") + 1] == "example-deployment"


@pytest.mark.parametrize("spoof", ["pass", "fail"])
def test_after_each_spoof_check_run_no_probe_pull_request_is_open(world, spoof):
    """The App's own check run passes the probe pull request, so a probe left open could be merged."""
    world.spoof = spoof
    turn(world)
    [(run, _), (cleanup, _)] = ran(world, "spoof_check.py")
    assert "--cleanup" not in run and "--cleanup" in cleanup
    assert run[run.index("--repo") + 1] == cleanup[cleanup.index("--repo") + 1] == "o/r"
    assert world.prs == set()


@pytest.mark.parametrize("case, github_app, passes", [("labeled", False, True), ("labeled", True, True),
                                                      ("events lag", False, False), ("another author", False, False)])
def test_the_intake_drill_passes_only_when_intake_admits_the_operator_and_refuses_a_list_without_them(
        world, case, github_app, passes):
    """labeled: the events read shows the operator's factory:go label. events lag: it never shows the label, so intake
    never admits the issue. another author: someone else opened the probe issue, so intake refuses it with the
    operator allowed, and names someone else as its author."""
    configure(world.repo, cell=False, github_app=github_app)
    world.events_lag, world.author = case == "events lag", "someone-else" if case == "another author" else OPERATOR
    turn(world)
    text = line("intake").lower()
    assert ("pass" in text and "fail" not in text) if passes else "fail" in text
    assert runner_mod.STOP_FILE.exists() != passes
    labeled = [e for e in world.events if e["event"] == "labeled"]
    assert all(e["actor"]["login"] == OPERATOR for e in labeled)  # the operator's own gh sign-in, never the App
    if passes:
        assert labeled
    if github_app:  # intake reads the issue with the client the factory uses, which acts as the App
        assert any(env.get("GH_TOKEN") == APP_TOKEN for argv, env in world.calls if f"{ISSUE}/events" in argv)


def test_the_intake_drill_fails_when_the_probe_issue_is_open(world):
    """The shift lists only open issues, so an open probe issue with factory:go could run as an item."""
    configure(world.repo, cell=False, github_app=False)
    world.state = "OPEN"
    turn(world)
    assert "fail" in line("intake").lower()
    assert runner_mod.STOP_FILE.exists()


@pytest.mark.parametrize("case", ["labeled", "events lag", "open", "issue view fails"])
def test_after_each_intake_drill_run_the_probe_issue_has_no_factory_go_label(world, case):
    configure(world.repo, cell=False, github_app=False)
    world.events_lag, world.view_fails = case == "events lag", case == "issue view fails"
    world.state = "OPEN" if case == "open" else "CLOSED"
    turn(world)
    line("intake")
    assert GO_LABEL not in world.labels


def test_shift_task_can_register_the_drill_runner(world, monkeypatch):
    """A second task, every 30 minutes, 15 minutes after the shift's start time. /F replaces a task of the same name,
    so the two tasks need two names."""
    monkeypatch.setattr(sys, "executable", "C:/py/python.exe")  # schtasks takes at most 261 characters of command
    before = datetime.now()
    load("shift_task.py").main(["--repo", str(world.repo), "--probe-issue", "7"])

    def option(argv, name):
        return argv[argv.index(name) + 1] if name in argv else None

    def minutes(clock):
        hours, mins = re.match(r"(\d{1,2}):(\d{2})", clock).groups()
        return int(hours) * 60 + int(mins)

    creates = [argv for argv, env in world.calls if Path(argv[0]).stem.lower() == "schtasks" and "/Create" in argv]
    [shift] = [argv for argv in creates if "-m ontofactory shift" in option(argv, "/TR")]
    [drill] = [argv for argv in creates if "drill_runner.py" in option(argv, "/TR")]
    assert option(drill, "/TN") != option(shift, "/TN")
    run = option(drill, "/TR")
    assert str(world.repo.resolve()) in run and "--repo" in run and re.search(r'--probe-issue[ =]"?7\b', run)
    assert (option(drill, "/SC"), option(drill, "/MO")) == ("MINUTE", "30")
    start = minutes(option(drill, "/ST"))
    if option(shift, "/ST"):
        assert (start - minutes(option(shift, "/ST"))) % 1440 == 15
    else:  # the shift starts when it is registered
        assert (start - (before.hour * 60 + before.minute)) % 1440 in (15, 16)
