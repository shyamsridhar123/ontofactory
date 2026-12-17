"""Host commands get host_env() and the names that their config section lists in pass_env, never the factory's whole
environment (issue #35). The tests put a sentinel variable in the factory's environment and run the real commands: the
trusted test run, the test suite, the configured commands and the host branch of prove."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory.config import from_dict
from ontofactory.lifecycle import runner as runner_mod
from ontofactory.lifecycle.model import Item
from ontofactory.lifecycle.runner import Runner

SENTINEL, VALUE = "ONTOFACTORY_TEST_SENTINEL", "operator-only-value"
ITEM = Item(id="LFS-1", type="feature", title="t", issue_url="https://github.com/o/r/issues/1")
TEST = "tests/test_roles.py::test_roles"
SEE = ("import os, pathlib, sys\n"  # writes what the command sees of the sentinel to the file that argv[1] names
       f"pathlib.Path(sys.argv[1]).write_text(os.environ.get({SENTINEL!r}, 'unset'))\n"
       "print('1 passed in 0.01s')\n")
CONTRACTS = '''
from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="toy.discount:needs_approval", item="T-1")
spec.domain(discount_bp=finite(range(0, 2001)))


@spec.ensures("C1", requirement="R1", text="above 10% needs approval")
def c1(discount_bp, result):
    return result == (discount_bp > 1000)


spec.trusted("T1", guards="frappe.get_roles", assumes="returns roles", test="tests/test_roles.py::test_roles")
'''
# each command and the file its see.py writes; the host prove runs [tests] trusted_command for its trusted test
CALLS = {"trusted test run": "trusted.txt", "test suite": "suite.txt", "smoke command": "smoke.txt",
         "deploy good_command": "good.txt", "host prove": "trusted.txt"}


@pytest.fixture(autouse=True)
def factory_checkout(monkeypatch):
    """Log lines name a fixed ontofactory commit: the checkout under test may have uncommitted changes."""
    monkeypatch.setattr(runner_mod, "_default_commit", lambda: "0" * 40, raising=False)


def posix(path):
    return Path(path).as_posix()


def make_runner(tmp: Path, lists=()) -> Runner:
    """A Runner on a toy checkout in tmp. Its [tests] commands, smoke command and good_command run see.py. Each section
    in lists names the sentinel in its pass_env."""
    (tmp / "toy").mkdir(parents=True)
    (tmp / "toy" / "__init__.py").write_text("")
    (tmp / "toy" / "discount.py").write_text("def needs_approval(discount_bp):\n    return discount_bp > 1000\n")
    spec = tmp / "specs" / "T-1"
    spec.mkdir(parents=True)
    (spec / "intent.md").write_text("## Requirements\n- R1: a discount above 10% needs approval\n\n"
                                    "## Intent map\n- R1 -> C1, T1\n")
    (spec / "contracts.py").write_text(CONTRACTS)
    (tmp / "see.py").write_text(SEE)
    see = f'"{posix(sys.executable)}" "{posix(tmp / "see.py")}"'
    data = {"tests": {"command": f'{see} "{posix(tmp / "suite.txt")}"',
                      "trusted_command": f'{see} "{posix(tmp / "trusted.txt")}"'},
            "smoke": {"command": f'{see} "{posix(tmp / "smoke.txt")}"'},
            "deploy": {"good_command": f'{see} "{posix(tmp / "good.txt")}"'}}
    for section in lists:
        data[section]["pass_env"] = [SENTINEL]
    return Runner(tmp, from_dict(data), engine=object(), github=object(), ontology_fn=lambda work_item: None)


def seen(tmp: Path, lists=()) -> dict[str, str]:
    """What each host command saw of the sentinel, run for real on a fresh toy checkout."""
    runner, out = make_runner(tmp, lists), {}

    def saw(call):
        path = tmp / CALLS[call]
        out[call] = path.read_text() if path.is_file() else "not run"
        path.unlink(missing_ok=True)

    runner._one_test(TEST)
    saw("trusted test run")
    runner._repo_tests()
    saw("test suite")
    runner._smoke(ITEM)
    saw("smoke command")
    saw("deploy good_command")
    runner.prover.prove(tmp / "specs" / "T-1")
    saw("host prove")
    return out


def test_each_host_command_passes_an_explicit_env(tmp_path, monkeypatch):
    """Acceptance 1: each call that #35 names passes env, which holds host_env() and not the factory's other names."""
    from ontofactory.engine.claude import host_env

    monkeypatch.setenv(SENTINEL, VALUE)
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        out = json.dumps({"receipt": {}, "receipt_md": ""}) if argv[1:2] == ["-I"] else "1 passed in 0.01s"
        return subprocess.CompletedProcess(argv, 0, out, "")

    runner = make_runner(tmp_path)
    monkeypatch.setattr(runner_mod.subprocess, "run", fake_run)
    runner._one_test(TEST)
    runner._repo_tests()
    runner._smoke(ITEM)
    runner.prover.prove(tmp_path / "specs" / "T-1")
    assert len(calls) == 5  # the trusted test run, the test suite, smoke, good_command and the host prove
    kept = host_env().items()
    assert [argv for argv, kw in calls if not isinstance(kw.get("env"), dict) or not kept <= kw["env"].items()
            or SENTINEL in kw["env"]] == []


def test_no_host_command_sees_a_parent_variable_unless_its_section_lists_it(tmp_path, monkeypatch):
    """Acceptance 2: the sentinel reaches a command only when [tests], [smoke] or [deploy] pass_env, the section that
    configures the command, names it. A name in [deploy] pass_env stays out of the tests and the smoke command."""
    monkeypatch.setenv(SENTINEL, VALUE)
    assert seen(tmp_path / "unlisted") == dict.fromkeys(CALLS, "unset")
    assert seen(tmp_path / "deploy", ["deploy"]) == {**dict.fromkeys(CALLS, "unset"), "deploy good_command": VALUE}
    assert seen(tmp_path / "listed", ["tests", "smoke", "deploy"]) == dict.fromkeys(CALLS, VALUE)
