"""A successful subprocess (or an old green JUnit file) is not lifecycle evidence."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest


ROOT = Path(__file__).resolve().parents[1]
STAGES = "intake route plan decide implement verify pr ci approve merge deploy smoke".split()


@pytest.fixture
def evaluator():
    spec = importlib.util.spec_from_file_location("bend_eval_lifecycle", ROOT / "tools/bend_eval_lifecycle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def phases():
    return {
        "release": {
            "stages": dict.fromkeys(STAGES, "passed"),
            "branches": {"moved_pr_head": "failed", "dismissed_review": "waiting", "wrong_approval": "failed",
                         "changed_artifact": "failed", "later_main": "failed"},
            "repairs_before": 0, "repair_attempts": 1, "repair_limit": 1,
            "repair_rounds": [["invalid-or-incomplete", 0, "f" * 64], ["kernel-accepted", 1, "f" * 64]],
            "approved_native_sha256": "f" * 64,
            "actors": {"author": "Author", "github": "LocalHub", "reviewer": "fixture-reviewer"},
            "laws_before": "a" * 64, "laws_after": "a" * 64,
            "accepted_laws": ["approved_allowed", "unapproved_limit"],
            "source_revision": "a" * 40, "receipt_head": "b" * 40, "squash_commit": "c" * 40,
            "source_gate": "a" * 64, "ci_gate": "b" * 64, "snapshot_sha256": "c" * 64,
            "elf_sha256": "d" * 64, "ci_elf_sha256": "d" * 64, "deployed_elf_sha256": "d" * 64,
            "deployed_release": "e" * 64, "smoked": "e" * 64,
            "pull_requests_created": 1, "merges_observed": 1, "suite": "28 passed", "ci_suite": "28 passed",
        },
        "rollback": {"last_good": "1" * 64, "active_before_bad": "1" * 64, "bad": "2" * 64,
                     "active_pending": "2" * 64, "active_after_failure": "1" * 64,
                     "good_status": "passed", "bad_status": "failed"},
        "wrapper": {"verify": "failed", "kernel": "kernel-accepted", "current_receipt": False,
                    "prove_exit": 1, "ci_exit": 1, "historical_replay_exit": 0},
    }


def junit(module, path, run_id, phases):
    root = ET.Element("testsuites")
    cases = sorted(module.REQUIRED_NODES)
    suite = ET.SubElement(root, "testsuite", name=run_id, tests=str(len(cases)), skipped="0", failures="0", errors="0")
    for node in cases:
        file, name = node.split("::")
        case = ET.SubElement(suite, "testcase", file=file, classname=file[:-3].replace("/", "."), name=name)
        for key, owner in module.PHASE_NODES.items():
            if owner == node and key in phases:
                ET.SubElement(ET.SubElement(case, "properties"), "property",
                              name="factory-observation", value=json.dumps(phases[key]))
    ET.ElementTree(root).write(path, encoding="utf-8")
    return root, suite


@pytest.mark.parametrize("fault", ["absent", "cached", "wrong_run", "missing_case", "skipped_case", "bad_count",
                                   "duplicate_case", "no_rollback", "same_head", "false_restore", "stage_skipped",
                                   "bad_elf", "wrong_repairs", "changed_laws", "wrong_pr_count", "false_accept",
                                   "nonzero", "timeout"])
def test_zero_exit_cannot_certify_stale_missing_or_inconsistent_evidence(evaluator, tmp_path, monkeypatch, phases, fault):
    if fault == "cached":
        junit(evaluator, tmp_path / "junit.xml", "old-run", phases)
    elif fault == "no_rollback":
        del phases["rollback"]
    elif fault == "same_head":
        phases["release"]["squash_commit"] = phases["release"]["receipt_head"]
    elif fault == "false_restore":
        phases["rollback"]["active_after_failure"] = phases["rollback"]["bad"]
    elif fault == "stage_skipped":
        phases["release"]["stages"]["decide"] = "skipped"
    elif fault == "bad_elf":
        phases["release"]["deployed_elf_sha256"] = "0" * 64
    elif fault == "wrong_repairs":
        phases["release"]["repair_attempts"] = 0
    elif fault == "changed_laws":
        phases["release"]["laws_after"] = "0" * 64
    elif fault == "wrong_pr_count":
        phases["release"]["pull_requests_created"] = 2
    elif fault == "false_accept":
        phases["release"]["branches"]["changed_artifact"] = "passed"

    def run(argv, **kwargs):
        if fault == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if fault not in {"absent", "cached"}:
            path = Path(next(a.split("=", 1)[1] for a in argv if a.startswith("--junitxml=")))
            run_id = next(a.split("=", 1)[1] for a in argv if a.startswith("junit_suite_name="))
            root, suite = junit(evaluator, path, "old-run" if fault == "wrong_run" else run_id, phases)
            if fault == "missing_case":
                # Counts and phase records still match. Only a pinned, non-phase control has gone missing.
                name = "test_real_kernel[wrong-implementation-invalid-or-incomplete]"
                next(c for c in suite if c.get("name") == name).set("name", name + "-different")
            if fault == "skipped_case":  # even if the claimed suite counters are green
                ET.SubElement(suite.find("testcase"), "skipped")
            elif fault == "bad_count":
                suite.set("tests", str(len(suite) + 1))
            elif fault == "duplicate_case":
                suite.append(suite.find("testcase"))
                suite.set("tests", str(len(suite)))
            ET.ElementTree(root).write(path, encoding="utf-8")
        return subprocess.CompletedProcess(argv, int(fault == "nonzero"), "100 passed", "")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises((ValueError, RuntimeError, FileNotFoundError)):
        evaluator.run_lifecycle(ROOT, tmp_path)


def test_only_new_run_artifacts_and_pinned_local_inputs_are_used(evaluator, tmp_path, monkeypatch, phases):
    from ontofactory.pdd.bend_app_tests import PYTHON_IMAGE
    from ontofactory.pdd.bend_build import CPU_IMAGE
    monkeypatch.setenv("GH_TOKEN", "host-only-fixture")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--collect-only")
    monkeypatch.setenv("DOCKER_CONTEXT", "not-local")
    bases = []

    def run(argv, *, cwd, env, timeout, **kwargs):
        assert Path(cwd) == ROOT and 0 < timeout <= 3600
        assert "tests_bend" in argv and any("test_ci_forces_every_operator_enrollment" in a for a in argv)
        assert not {"GH_TOKEN", "PYTEST_ADDOPTS", "DOCKER_CONTEXT"}.intersection(env)
        assert env["ONTOFACTORY_TEST_BEND_IMAGE"] == CPU_IMAGE and env["ONTOFACTORY_TEST_PYTHON_IMAGE"] == PYTHON_IMAGE
        assert env["DOCKER_HOST"] == ("npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock")
        base = Path(next(a.split("=", 1)[1] for a in argv if a.startswith("--basetemp=")))
        assert not base.is_relative_to(ROOT) and not base.exists()
        assert Path(env["HOME"]).is_dir() and Path(env["HOME"]) != Path.home()
        assert Path(env["DOCKER_CONFIG"]).is_dir() and not list(Path(env["DOCKER_CONFIG"]).iterdir())
        bases.append(base)
        output = next(a.split("=", 1)[1] for a in argv if a.startswith("--junitxml="))
        name = next(a.split("=", 1)[1] for a in argv if a.startswith("junit_suite_name="))
        junit(evaluator, output, name, phases)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    reports = [evaluator.run_lifecycle(ROOT, tmp_path) for _ in range(2)]
    assert bases[0] != bases[1]
    assert reports[0]["artifacts"] != reports[1]["artifacts"]
    for report in reports:
        assert report["complete"] is True and report["live_complete"] is False
        assert report["live_model_cost_usd"] is None and report["repair_attempts"] == 1
        assert report["stages"] == dict.fromkeys(STAGES, "passed")
        assert report["pytest"]["passed"] == report["pytest"]["tests"] >= 37 and report["pytest"]["skipped"] == 0
        assert report["receipt_head"] != report["squash_commit"]
        assert {"wrong_implementation", "unfinished_proof", "omitted_law", "unsafe", "undeclared_dependency",
                "wrong_subject", "missing_tool", "deleted_manifest", "wrapper_regression", "stale_receipt",
                "unrelated_repository_test", "moved_pr_head", "wrong_approval", "changed_artifact", "repair",
                "unchanged_laws", "release", "rollback"}.issubset(report["controls"])
        for row in report["controls"].values():
            assert row["observed"] == row["expected"] and row["nodeid"] in report["pytest"]["nodeids"]
        for path in report["artifacts"].values():
            assert not Path(path).is_absolute() and (tmp_path / path).is_file()
        assert json.loads((tmp_path / report["artifacts"]["observations"]).read_text()) == phases
