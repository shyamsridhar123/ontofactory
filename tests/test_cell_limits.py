"""CPU and memory limits on the agent cell and the prove cell (engine/claude.py, #34). Each `docker run` passes --cpus,
--memory and a --memory-swap equal to --memory, as the Bend cell does (pdd/bend_cell.py). Then one call cannot take all
of the host's CPU and memory, and no call swaps past its memory limit. The values get resized from docker stats once a
real item runs, so these tests pin the flags and not the numbers."""

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

from test_engine_cell import DOCKER, Cell, checkout, engine, through
from test_engine_claude import MODEL, OK, FakeProc
from test_lifecycle_prover import toy_repo
from test_lifecycle_runner import factory_checkout  # noqa: F401  (fixture: Runner names a fixed factory commit)

from ontofactory.config import from_dict
from ontofactory.engine import claude
from ontofactory.engine.claude import CELL_IMAGE, CHECK_IMAGE, cell_argv, cell_env
from ontofactory.lifecycle.runner import CODE_TOOLS, Runner

LIMITS = ("--cpus", "--memory", "--memory-swap")
CPUS = r"[0-9]+(\.[0-9]+)?"
MEMORY = r"[1-9][0-9]*[bkmg]?"  # a docker size such as 512m


def limits(argv: list[str], image: str) -> dict[str, list[str]]:
    """The values of each limit flag in the `docker run` options, which end at the image. A flag may come as --flag
    value or as --flag=value."""
    options = argv[:argv.index(image)]
    found: dict[str, list[str]] = {}
    for i, arg in enumerate(options):
        flag, equals, value = arg.partition("=")
        if flag in (*LIMITS, "--pids-limit"):
            found.setdefault(flag, []).append(value if equals else "".join(options[i + 1:i + 2]))
    return found


def size(value: str) -> int:
    """The bytes in a docker size such as 512m."""
    number, unit = re.fullmatch(r"([0-9]+)([bkmg]?)", value.lower()).groups()
    return int(number) * 1024 ** "bkmg".index(unit or "b")


def assert_limited(argv: list[str], image: str) -> None:
    """argv sets each limit once, before the image, keeps today's limit of 1024 processes, and sets --memory-swap equal
    to --memory, so the container gets no swap."""
    found = limits(argv, image)
    assert all(len(found.get(flag, [])) == 1 for flag in LIMITS), f"want each of {LIMITS} once before {image}: {found}"
    (cpus,), (memory,), (swap,) = (found[flag] for flag in LIMITS)
    assert re.fullmatch(CPUS, cpus) and float(cpus) > 0, cpus
    assert re.fullmatch(MEMORY, memory.lower()) and re.fullmatch(MEMORY, swap.lower()), (memory, swap)
    assert size(swap) == size(memory), (memory, swap)
    assert found.get("--pids-limit") == ["1024"]


def test_cell_argv_caps_cpu_and_memory_with_no_swap(tmp_path):
    argv = cell_argv("ontofactory-cell-call-x", tmp_path, cell_env(MODEL), ["claude", "-p"])
    assert_limited(argv, CELL_IMAGE)
    assert argv[-3:] == [CELL_IMAGE, "claude", "-p"]  # the limits go to docker, never to the command


def test_check_argv_caps_cpu_and_memory_with_no_swap(tmp_path):
    argv = claude.check_argv(tmp_path, ["python", "-I", "-c", "pass"])
    assert_limited(argv, CHECK_IMAGE)
    assert argv[-5:] == [CHECK_IMAGE, "python", "-I", "-c", "pass"]


def test_a_cell_call_hands_docker_the_cpu_and_memory_limits(monkeypatch, tmp_path):
    Cell(monkeypatch, tmp_path)  # fakes the gateway, the token, az and the container list
    monkeypatch.setattr(claude.subprocess, "Popen", through(proc := FakeProc(OK)))
    assert engine().run("the prompt", checkout(tmp_path), CODE_TOOLS).ok
    (argv, _), = proc.calls
    assert argv[:2] == [DOCKER, "run"]
    assert_limited(argv, CELL_IMAGE)


def test_prove_in_cell_mode_hands_docker_the_cpu_and_memory_limits(monkeypatch, tmp_path):
    repo = checkout(tmp_path)
    spec = toy_repo(repo, ">")
    config = from_dict({"project": {"name": "toy"}, "engine": {"cell": True}})
    runner = Runner(repo, config, engine=SimpleNamespace(), github=SimpleNamespace(calls=[]),
                    ontology_fn=lambda work_item: None)
    monkeypatch.setattr(claude, "docker_cli", lambda: DOCKER)
    calls, real = [], subprocess.run

    def run(argv, **kwargs):
        argv = list(argv)
        if Path(argv[0]).stem.lower() == "git":  # the copy lists the checkout's files with git
            return real(argv, **kwargs)
        calls.append(argv)
        proof = {"receipt": {"proved": 1}, "receipt_md": "## Receipt\n", "mutation_score": 1.0}
        return SimpleNamespace(returncode=0, stdout=json.dumps(proof) + "\n", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert runner.prover.prove(spec).receipt == {"proved": 1}
    (argv,) = calls
    assert argv[:2] == [DOCKER, "run"]
    assert_limited(argv, CHECK_IMAGE)
