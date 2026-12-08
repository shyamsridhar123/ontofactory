"""Regression tier of the local acceptance campaign. Never treat missing tests as an empty pass."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from xml.etree import ElementTree as ET

from ontofactory.pdd import bend_cell as cell
from ontofactory.pdd.bend_app_tests import PYTHON_IMAGE, _mount


CORE_SKIPS = {
    "test_agent_code_isolation.test_a_configured_program_comes_from_path_and_never_from_the_current_folder",
    "test_bend_host_git.test_require_clean_never_launches_candidate_batch_git[.cmd]",
    "test_bend_host_git.test_require_clean_never_launches_candidate_batch_git[.bat]",
    "test_bend_state.test_windows_rejects_directory_or_ancestor_writable_by_other_accounts",
    "test_engine_claude.test_a_child_that_never_reads_its_stdin_is_still_killed_at_the_limit",
}
CORE_REQUIRED = {"test_router_local.test_training_200_examples_with_four_questions_under_5_cpu_seconds",
                 "test_ontology_build.test_three_real_erpnext_doctypes_by_path"}
EXTRAS = {"semantica": "0.7.0", "pyshacl": "0.40.2", "rdflib": "7.6.0", "owlrl": "7.6.2"}
EXTRAS_REQUIRED = {"test_semantica." + name for name in (
    "test_shacl_names_each_planted_fault_as_validate_does", "test_shacl_conforms_on_the_fixture_apps",
    "test_shacl_rejects_what_validate_rejects_beyond_the_planted_faults", "test_the_shacl_command_exits_1_on_a_violation",
    "test_turtle_and_json_ld_parse_back_to_the_ntriples", "test_the_owl_closure_types_nothing_wrongly_on_a_valid_graph",
    "test_the_core_loads_no_extra")}


def _windows(root, scratch, work, env):
    if os.name != "nt":
        return {"status": "not-run", "reason": "requires Windows; Linux results do not cover native launch behavior"}
    # Harmless native probe; no Scheduler job, service or browser is started or modified.
    code = ("import ctypes as c,json,os,sys; u=c.windll.user32; k=c.windll.kernel32; k.GetConsoleWindow.restype=c.c_void_p;"
            "h=k.GetConsoleWindow(); print(json.dumps([os.getcwd(),sys.argv[1:],bool(h and u.IsWindowVisible(c.c_void_p(h)))]));"
            "sys.exit(23)")
    args = ["space and quote \"", "two words"]
    probe = cell._capture([sys.executable, "-I", "-B", "-c", code, *args], scratch, env, time.monotonic()+30, 4096)
    if probe.error or probe.returncode != 23 or probe.stderr:
        raise RuntimeError("native Windows argument/exit probe did not complete as expected")
    cwd, received, visible = json.loads(probe.stdout)
    if Path(cwd).resolve() != scratch or received != args or visible is not False:
        raise RuntimeError("Windows working directory, arguments or console visibility did not match")
    nodes = [str(root / "tests" / (module + ".py")) + "::" + name
             for module, name in (n.split(".", 1) for n in sorted(CORE_SKIPS))]
    xml = work / "windows.xml"
    result = cell._capture([sys.executable, "-I", "-B", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
                            "-c", str(root / "pyproject.toml"), "-o", "pythonpath=src", "-o", "addopts=",
                            f"--junitxml={xml}", f"--basetemp={scratch / 'windows-tests'}", *nodes],
                           scratch, env, time.monotonic()+300, 1024**2)
    (work / "windows.log").write_bytes(result.stdout + result.stderr)
    if result.error or result.returncode:
        raise RuntimeError("native Windows regression failed; see windows.log")
    return {"status": "passed", **read_suite(xml, required=CORE_SKIPS, allowed_skips=set(), minimum=len(CORE_SKIPS)),
            "probe": {"visible_console_observed": visible, "arguments_preserved": True,
                      "cwd_preserved": True, "child_exit": probe.returncode}}


def read_suite(path, *, required, allowed_skips, minimum):
    if path.stat().st_size > 8 * 1024**2:
        raise ValueError("unexpectedly large JUnit report")
    root = ET.parse(path).getroot()
    suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
    if len(suites) != 1 or suites[0].tag != "testsuite":
        raise ValueError("expected one complete pytest suite")
    suite = suites[0]
    cases, skipped = set(), set()
    for case in suite.findall("testcase"):
        cls, name = case.get("classname", ""), case.get("name", "")
        node = cls.removeprefix("tests.").removeprefix("tests_extras.") + "." + name
        if not cls or not name or node in cases:
            raise ValueError("incomplete or duplicate JUnit identity")
        cases.add(node)
        if case.find("failure") is not None or case.find("error") is not None:
            raise ValueError("nonpassing regression: " + node)
        if case.find("skipped") is not None:
            skipped.add(node)
    if ([int(suite.get(k, "-1")) for k in ("tests", "errors", "failures", "skipped")] !=
            [len(cases), 0, 0, len(skipped)] or skipped != allowed_skips
            or not required <= cases - skipped or len(cases) - len(skipped) < minimum):
        raise ValueError("missing, skipped or inconsistent regression evidence")
    return {"tests": len(cases), "passed": len(cases) - len(skipped), "skipped": sorted(skipped),
            "junit": path.name}


def run_regressions(root, work, extras_python, make_archive):
    work = Path(work)
    with tempfile.TemporaryDirectory(prefix="ontofactory-regressions-") as raw:
        scratch = Path(raw).resolve()
        archive = scratch / "source.tar"
        make_archive(root, archive)
        archive.chmod(0o644)
        folders = [Path(p).resolve() for p in os.get_exec_path() if Path(p).is_absolute()
                   and cell._outside_inputs(Path(p).resolve(), root)]
        docker = cell._docker_cli(root, folders)
        if not docker:
            raise RuntimeError("local Docker required for core regressions")
        env = cell.host_env()
        env.update(PATH=os.pathsep.join(map(str, folders)), DOCKER_CONFIG=str(scratch),
                   DOCKER_HOST="npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
        tag = "ontofactory.eval.core=" + uuid.uuid4().hex
        cid = scratch / "core.cid"
        shell = ("tar --no-same-owner -xf /inputs.tar || exit 91; "
                 "python -I -B /opt/pilot/test-entrypoint.py >&2; s=$?; "
                 "test -s /tmp/core.xml || exit 92; cat /tmp/core.xml; exit \"$s\"")
        command = [str(docker), "run", "--rm", "--label", tag, "--cidfile", str(cid), "--platform=linux/amd64",
                   "--pull=never", "--network=none", "--read-only", "--user=65534:65534", "--cpuset-cpus=0",
                   "--pids-limit=384", "--memory=3g", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                   "--tmpfs=/tmp:rw,exec,nosuid,nodev,size=2g,mode=1777",
                   "--tmpfs=/work:rw,exec,nosuid,nodev,size=160m,mode=1777", "--mount", _mount(archive, "/inputs.tar"),
                   "--workdir=/work", "--env", "PYTEST_ADDOPTS=--junitxml=/tmp/core.xml",
                   "--entrypoint=sh", PYTHON_IMAGE, "-c", shell]
        start = time.monotonic()
        try:
            result = cell._capture(command, scratch, env, start + 1800, 8 * 1024**2)
            (work / "core.log").write_bytes(result.stderr)
            (work / "core.xml").write_bytes(result.stdout)
            if result.error or result.returncode or not cell._owned_id(cid):
                raise RuntimeError(f"core regressions did not pass ({result.error or result.returncode}); see core.log")
        except BaseException:
            cell._remove_owned(docker, scratch, env, tag, cell._owned_id(cid))
            raise
        core = read_suite(work / "core.xml", required=CORE_REQUIRED, allowed_skips=CORE_SKIPS, minimum=1725)
        core.update(wall_s=time.monotonic() - start, image=PYTHON_IMAGE, erpnext="v16.61.0 image fixture")

        py = Path(extras_python or sys.executable).absolute()
        if not py.is_file():
            raise ValueError("supply the RDF environment interpreter with --extras-python")
        home = scratch / "home"
        home.mkdir()
        env = cell.host_env()
        env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
                   XDG_CONFIG_HOME=str(home), XDG_CACHE_HOME=str(home), TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch),
                   PYTHONPATH=str(root / "src"), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
        probe = ("import importlib.metadata as m,json,sys; print(json.dumps({n:m.version(n) for n in sys.argv[1:]}))")
        versions = cell._capture([str(py), "-I", "-B", "-c", probe, *EXTRAS], scratch, env, time.monotonic()+60, 8192)
        if versions.error or versions.returncode or json.loads(versions.stdout) != EXTRAS:
            raise RuntimeError("pinned RDF extra unavailable; supply its interpreter with --extras-python")
        xml = work / "extras.xml"
        start = time.monotonic()
        result = cell._capture([str(py), "-B", "-P", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
                                "-c", str(root / "pyproject.toml"), "-o", "addopts=", f"--junitxml={xml}",
                                f"--basetemp={scratch / 'rdf'}", str(root / "tests_extras")],
                               scratch, env, start + 900, 2 * 1024**2)
        (work / "extras.log").write_bytes(result.stdout + result.stderr)
        if result.error or result.returncode:
            raise RuntimeError(f"RDF regressions did not pass ({result.error or result.returncode}); see extras.log")
        extra = read_suite(xml, required=EXTRAS_REQUIRED, allowed_skips=set(), minimum=len(EXTRAS_REQUIRED))
        extra.update(wall_s=time.monotonic() - start, versions=EXTRAS)
        return {"core": core, "extras": extra, "windows": _windows(root, scratch, work, env)}
