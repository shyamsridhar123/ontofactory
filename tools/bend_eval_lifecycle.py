"""Local factory acceptance. Run the real Bend tests once and read only this run's JUnit."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

from ontofactory.config import _outside_git
from ontofactory.engine.claude import host_env
from ontofactory.lifecycle.bend_state import _directory
from ontofactory.pdd.bend_app_tests import PYTHON_IMAGE
from ontofactory.pdd.bend_build import CPU_IMAGE


_STAGES = "intake route plan decide implement verify pr ci approve merge deploy smoke".split()
_KERNEL = "tests_bend/test_verifier_integration.py::test_real_kernel"
_SUBJECT = "tests_bend/test_verifier_subject.py::test_"
_APP = "tests_bend/test_application_gates.py::test_"
_DISCOUNT = "tests_bend/test_discount_component.py::test_"
_SMOKE = "tests_bend/test_release_smoke.py::test_"
_DELETE = "tests/test_bend_cli.py::test_ci_forces_every_operator_enrollment_after_candidate_deletion"
PHASE_NODES = {
    "release": "tests_bend/test_factory_end_to_end.py::test_actual_release_round_waits_for_the_review_and_deploys_the_ci_bytes",
    "wrapper": "tests_bend/test_authoring_loop.py::test_real_kernel_repair_and_application_gate_across_runner_cli_and_ci",
    "rollback": _SMOKE + "real_deployed_bridge_and_policy_then_failed_edge_restores_other_items_good_release",
}

# For these controls, a passing exact node attests its assertions, not a separately captured raw kernel verdict.
_CASES = {
    "valid_proof": _KERNEL + "[valid-kernel-accepted]",
    **{label: f"{_KERNEL}[{case}-invalid-or-incomplete]" for label, case in (
        ("wrong_implementation", "wrong-implementation"), ("unfinished_proof", "hole"), ("omitted_law", "unfilled"),
        ("missing_law_import", "missing-law-import"), ("unsafe", "unsafe"), ("undeclared_dependency", "undeclared-import"),
        ("wrong_subject", "model-not-subject"), ("foreign_dependency", "foreign"),
    )},
    "missing_tool": "tests_bend/test_verifier_integration.py::test_missing_image_never_falls_back_to_installed_checker",
    "deleted_manifest": _DELETE + "[names0]",
    "deleted_manifest_unrelated_selection": _DELETE + "[names1]",
    "deleted_manifest_duplicate_selection": _DELETE + "[names2]",
    "unrelated_repository_test": _APP + "nonmanifest_repository_regression_blocks_a_real_accepted_artifact",
    "native_app_and_wrapper": _DISCOUNT + "artifact_through_actual_python_app",
    "off_by_one": _DISCOUNT + "off_by_one_policy_is_rejected_with_unchanged_laws",
    "detached_runtime": _DISCOUNT + "detached_runtime_cannot_bind_an_accepted_proof",
    "no_last_good": _SMOKE + "first_failed_real_adapter_leaves_no_active_release[python-only-is-not-a-native-smoke]",
}


def _params(test, ids):
    return {f"{test}[{case}]" for case in ids}


# Pin the entire baseline, not just a count. Additional cases must also run and pass.
REQUIRED_NODES = {
    *_CASES.values(), *PHASE_NODES.values(), _KERNEL + "[startup-files-kernel-accepted]",
    _DISCOUNT + "runtime_timeout_removes_only_its_container_id",
    _SMOKE + "first_failed_real_adapter_leaves_no_active_release[non-discount-interface]",
    *_params(_SUBJECT + "entrypoint_body_belongs_to_production", ["production", "requirements"]),
    *_params(_SUBJECT + "requirement_dependencies_keep_their_approved_role", ["law_helpers", "proof_helpers"]),
    *_params(_SUBJECT + "policy_in_premise_does_not_identify_the_result", ["Policy.permit", "Model.expected"]),
    *_params(_APP + "real_prechange_product_against_frozen_head_checks",
             ["absent-product", "independently-compiled-base", "adapter-only"]),
    *_params(_APP + "real_pytest_nonpassing_phases_do_not_become_success_or_infrastructure_witnesses", [
        r"import pytest\n@pytest.mark.skip(reason='fixture')\ndef test_probe(): pass-skipped",
        r"import pytest\n@pytest.mark.xfail\ndef test_probe(): assert False-xfail",
        "def test_probe(missing_fixture): pass-setup",
        r"import unavailable_fixture_dependency\ndef test_probe(): pass-collection",
        "def test_probe(): assert False-assertion",
    ]),
}


def _environment(private):
    home, docker, tmp = (private / name for name in ("home", "docker", "tmp"))
    for path in (home, docker, tmp):
        path.mkdir(mode=0o700)
    env = host_env()  # allowlisted OS settings, not GitHub, model, Python, pytest, Docker or proxy overrides
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
               XDG_CONFIG_HOME=str(home), TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file",
               GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
               DOCKER_CONFIG=str(docker), DOCKER_HOST="npipe:////./pipe/docker_engine" if os.name == "nt"
               else "unix:///var/run/docker.sock",
               ONTOFACTORY_TEST_BEND_IMAGE=CPU_IMAGE, ONTOFACTORY_TEST_PYTHON_IMAGE=PYTHON_IMAGE,
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    if os.name == "nt":
        env.update(HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):])
    return env


def _read_junit(path, run_id):
    xml = ET.parse(path).getroot()
    if xml.tag != "testsuites" or len(xml) != 1 or xml[0].tag != "testsuite" or xml[0].get("name") != run_id:
        raise ValueError("JUnit does not identify this factory run")
    suite = xml[0]
    nodes, phases = set(), {}
    for case in suite:
        if case.tag != "testcase" or any(child.tag != "properties" for child in case):
            raise ValueError(f"nonpassing or unexpected JUnit case: {case.get('name')}")
        file = case.get("file", "").replace("\\", "/")
        module = file.removesuffix(".py").replace("/", ".")
        cls, name = case.get("classname", ""), case.get("name")
        if not file.endswith(".py") or not name or not (cls == module or cls.startswith(module + ".")):
            raise ValueError("JUnit case has no matching module and test name")
        node = file + cls[len(module):].replace(".", "::") + "::" + name
        if node in nodes:
            raise ValueError(f"duplicate JUnit case: {node}")
        nodes.add(node)
        for phase, owner in PHASE_NODES.items():
            if owner == node:
                properties = case.findall("./properties/property[@name='factory-observation']")
                if len(properties) == 1:
                    phases[phase] = json.loads(properties[0].get("value", ""))
    counts = {k: int(suite.attrib[k]) for k in ("tests", "skipped", "errors", "failures")}
    if counts != dict(tests=len(nodes), skipped=0, errors=0, failures=0):
        raise ValueError(f"inconsistent or nonpassing JUnit counts: {counts}")
    if missing := REQUIRED_NODES - nodes:
        raise ValueError(f"missing required JUnit cases: {sorted(missing)}")
    return {**counts, "passed": len(nodes), "nodeids": sorted(nodes)}, phases


def _assess(phases):
    if set(phases) != PHASE_NODES.keys() or not all(isinstance(p, dict) for p in phases.values()):
        raise ValueError("missing or ambiguous release, rollback or wrapper observations")
    release, rollback, wrapper = (phases[key] for key in ("release", "rollback", "wrapper"))
    controls = {label: {"nodeid": node, "observed": "passed", "expected": "passed", "source": "JUnit assertions"}
                for label, node in _CASES.items()}
    for row in controls.values():
        if row["nodeid"].startswith(_KERNEL):
            row["asserts"] = ("kernel-accepted" if row["nodeid"].endswith("-kernel-accepted]") else "invalid-or-incomplete")
        elif row["nodeid"].startswith(_DELETE):
            row["asserts"] = "deleted enrolled manifest blocks CLI CI; no legacy fallback"
    controls["missing_tool"]["asserts"] = "unavailable; no accepted laws"
    controls["unrelated_repository_test"]["asserts"] = "a non-manifest regression blocks an otherwise accepted artifact"

    def control(label, phase, observed, expected):
        # Compare JSON types too: a boolean cannot stand in for a count or process exit code.
        if json.dumps(observed, sort_keys=True) != json.dumps(expected, sort_keys=True):
            raise ValueError(f"{label}: expected {expected!r}, observed {observed!r}")
        controls[label] = dict(nodeid=PHASE_NODES[phase], observed=observed, expected=expected, source="phase observation")

    def hex_id(value, size):
        if not isinstance(value, str) or not re.fullmatch(f"[0-9a-f]{{{size}}}", value):
            raise ValueError(f"invalid {size}-hex identity: {value!r}")
        return value

    stages = release["stages"]
    control("twelve_stages", "release", stages, dict.fromkeys(_STAGES, "passed"))
    for label, status in {"moved_pr_head": "failed", "dismissed_review": "waiting", "wrong_approval": "failed",
                          "changed_artifact": "failed", "later_main": "failed"}.items():
        control(label, "release", release["branches"][label], status)
    control("local_actors", "release", release["actors"],
            {"author": "Author", "github": "LocalHub", "reviewer": "fixture-reviewer"})
    approval = hex_id(release["approved_native_sha256"], 64)
    control("repair", "release", {k: release[k] for k in ("repairs_before", "repair_attempts", "repair_limit")},
            dict(repairs_before=0, repair_attempts=1, repair_limit=1))
    control("repair_rounds", "release", release["repair_rounds"], [["invalid-or-incomplete", 0, approval],
                                                                  ["kernel-accepted", 1, approval]])
    control("unchanged_laws", "release", release["laws_after"], hex_id(release["laws_before"], 64))
    control("accepted_laws", "release", release["accepted_laws"], ["approved_allowed", "unapproved_limit"])
    ids = {k: hex_id(release[k], 40) for k in ("source_revision", "receipt_head", "squash_commit")}
    if len(set(ids.values())) != 3:
        raise ValueError("expected distinct source, original receipt and squash commits")
    ids.update({k: hex_id(release[k], 64) for k in ("source_gate", "ci_gate", "elf_sha256", "snapshot_sha256",
                                                    "deployed_release")})
    control("same_elf", "release", [release["ci_elf_sha256"], release["deployed_elf_sha256"]], [ids["elf_sha256"]] * 2)
    control("release", "release", {k: release[k] for k in ("pull_requests_created", "merges_observed", "smoked")},
            dict(pull_requests_created=1, merges_observed=1, smoked=ids["deployed_release"]))
    control("application_counts", "release", [release["suite"], release["ci_suite"]], ["28 passed"] * 2)
    good, bad = (hex_id(rollback[k], 64) for k in ("last_good", "bad"))
    if good == bad:
        raise ValueError("rollback did not exercise a different release")
    control("rollback", "rollback", {k: rollback[k] for k in ("active_before_bad", "active_pending",
            "active_after_failure", "good_status", "bad_status")},
            dict(active_before_bad=good, active_pending=bad, active_after_failure=good, good_status="passed", bad_status="failed"))
    control("wrapper_regression", "wrapper", [wrapper["kernel"], wrapper["verify"], wrapper["prove_exit"], wrapper["ci_exit"]],
            ["kernel-accepted", "failed", 1, 1])
    control("stale_receipt", "wrapper", [wrapper["current_receipt"], wrapper["historical_replay_exit"]], [False, 0])
    return {**ids, "complete": True, "live_complete": False, "live_model_cost_usd": None,
            "scope": "Local acceptance only: real pinned Docker verifier/runtime and Git; scripted author, reviewer and GitHub.",
            "stages": stages, "controls": controls, "repair_attempts": release["repair_attempts"],
            "verifier_image": CPU_IMAGE, "runtime_image": PYTHON_IMAGE}


def run_lifecycle(root: Path, work: Path) -> dict:
    """Run the full offline tier in a private reservation. A failed or incomplete run raises."""
    root, work = Path(root).resolve(strict=True), Path(work).resolve(strict=True)
    _outside_git(work)
    tmp = Path(tempfile.gettempdir()).resolve(strict=True)
    _outside_git(tmp)
    if work.is_relative_to(root) or tmp.is_relative_to(root):
        raise ValueError("lifecycle observations and temporary files must be outside the factory checkout")
    # Never point --basetemp (which pytest can recursively erase) at an operator-supplied path.
    run = Path(tempfile.mkdtemp(prefix="lifecycle-", dir=work))
    _directory(run, private=True)
    junit = run / "junit.xml"
    with tempfile.TemporaryDirectory(prefix="bfx-", dir=tmp) as raw:
        private = _directory(Path(raw) / "p", create=True, private=True)
        command = [sys.executable, "-I", "-B", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
                   "-o", "addopts=", "-o", "pythonpath=src", "-o", "xfail_strict=true", "-o", "junit_family=xunit1",
                   "-o", f"junit_suite_name={run.name}", f"--junitxml={junit}", f"--basetemp={private / 'bt'}",
                   "tests_bend", _DELETE]
        with (run / "pytest.log").open("xb") as log:
            try:
                result = subprocess.run(command, cwd=root, env=_environment(private), timeout=3600,
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"local lifecycle pytest timed out; evidence: {run}") from exc
    if result.returncode:
        raise RuntimeError(f"local lifecycle pytest exited {result.returncode}; evidence: {run}")
    try:
        summary, phases = _read_junit(junit, run.name)
    except (OSError, ET.ParseError, KeyError, ValueError) as exc:
        raise ValueError(f"unusable local lifecycle JUnit at {junit}: {exc}") from exc
    observations = run / "phase-observations.json"
    with observations.open("x", encoding="utf-8") as out:
        json.dump(phases, out, indent=2)
        out.write("\n")
    try:
        report = _assess(phases)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"incomplete local lifecycle evidence in {run}: {exc}") from exc
    return {**report, "pytest": summary, "artifacts": {"junit": junit.relative_to(work).as_posix(),
                                                      "observations": observations.relative_to(work).as_posix()}}
