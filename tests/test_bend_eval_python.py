import base64
import csv
import hashlib
import importlib.util
import json
import shutil
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
FIX = Path("tests/fixtures/bend/incumbent")


def _wire(case, variant, method):
    """Synthetic driver output for transport tests, not measurement evidence."""
    sampled = method == "sampled"
    refused = case == "natural" and not sampled
    status = "refused" if refused else "refuted" if variant == "mutant" else "checked" if sampled else "proved"
    witness = {"n": 1} if variant == "mutant" else None
    count = 0 if refused else 1
    clause = dict(clause="C1", status=status, method=method, inputs_checked=count, counterexample=witness,
                  requirement="R1", text="test", detail="", target_raised=False)
    return json.dumps(dict(target="policy:test", domain="test", domain_size=4, max_exhaustive=2_000_000,
                           examples=2000 if sampled else None, seed=0 if sampled else None, wall_s=.1,
                           cpu_s=.1, peak_rss_kib=100, startup_wall_s=.01, python_version="3.13",
                           status=status, method=method, inputs_checked=count, inputs_skipped=0,
                           clauses=[] if refused else [clause], counterexample=witness, detail="")).encode()


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("failure", ["nonzero", "invalid-json", "invalid-object", "overflow"])
def test_late_failure_preserves_captures_and_completed_observations(bench, tmp_path, monkeypatch, failure):
    records = tmp_path / "cells"
    broken = {"nonzero": (17, b"partial\x00\xff", b"failure\r\n", None),
              "invalid-json": (0, b'{"missing":\n', b"", None),
              "invalid-object": (0, b'{}', b"", None),
              "overflow": (0, b"x" * 60_000, b"e" * 10_000, "protocol-error")}[failure]
    monkeypatch.setattr(bench.cell, "_docker_cli", lambda *_: Path("trusted-docker"))
    monkeypatch.setattr(bench.cell, "_remove_owned", lambda *_: None)
    calls = []
    loads = json.loads
    before_decode = []
    if failure == "invalid-json":
        def watch_decode(data, *args, **kwargs):
            if data in (broken[1], broken[1].decode()):
                path = records / "natural.mutant.capture.json"
                index = loads((records / "artifacts.json").read_bytes())
                before_decode.append(index["cells/" + path.name] == _digest(path))
            return loads(data, *args, **kwargs)

        monkeypatch.setattr(bench.json, "loads", watch_decode)

    def capture(argv, cwd, env, deadline, limit):
        if argv[1] == "image":
            return bench.cell.CellResult(0, (bench.PYTHON_IMAGE + " linux/amd64\n").encode(), b"", None)
        assert limit == 65_536
        case, variant, method = argv[-3:]
        calls.append(case)
        Path(argv[argv.index("--cidfile") + 1]).write_bytes(b"a" * 64)
        if len(calls) == 10:
            assert len(list(records.glob("*.observation.json"))) == 9
            return bench.cell.CellResult(*broken)
        return bench.cell.CellResult(0, _wire(case, variant, method), b"", None)

    monkeypatch.setattr(bench.cell, "_capture", capture)
    with pytest.raises((RuntimeError, ValueError)):
        bench.run_python(ROOT, tmp_path)
    assert len(calls) == 10
    if failure == "invalid-json":
        assert before_decode == [True]
    index = json.loads((records / "artifacts.json").read_bytes())
    assert set(index) == {p.relative_to(tmp_path).as_posix() for p in records.iterdir() if p.name != "artifacts.json"}
    assert all(_digest(tmp_path / relative) == digest for relative, digest in index.items())
    captures = list(records.glob("*.capture.json"))
    assert len(captures) == 10 and len(list(records.glob("*.observation.json"))) == 9
    for path in captures:
        raw = json.loads(path.read_bytes())
        key = f"{raw['fixture']}.{raw['attempt']}"
        assert path.name == f"{key}.capture.json"
        out, err = (base64.b64decode(raw[k], validate=True) for k in ("stdout_b64", "stderr_b64"))
        assert len(out) + len(err) <= 65_536
        assert raw["cell_wall_s"] >= 0
        completed = records / f"{key}.observation.json"
        if key == "natural.mutant":
            assert (out, err) == (broken[1][:65_536], broken[2][:65_536 - len(out)])
            assert (raw["returncode"], raw["capture_error"]) == (broken[0], broken[3])
            assert raw["method"] == "sampled" and raw["variant"] == "mutant"
            assert not completed.exists()
            fail = json.loads((records / f"{key}.failure.json").read_bytes())
            assert fail["reason"] == ("cell-failed" if failure in ("nonzero", "overflow") else "invalid-observation")
        else:
            obs = json.loads(completed.read_bytes())
            assert obs == dict(json.loads(out), cell_wall_s=raw["cell_wall_s"])
            assert err == b"" and raw["returncode"] == 0 and raw["capture_error"] is None
    assert (records / "discount.first.observation.json").is_file()
    assert (records / "discount.repeat.observation.json").is_file()
    # A retry cannot append to, or overwrite, the previous attempt's evidence.
    before = _digest(records / "artifacts.json")
    with pytest.raises(FileExistsError):
        bench.run_python(ROOT, tmp_path)
    assert _digest(records / "artifacts.json") == before and len(calls) == 10


def test_capture_exception_is_not_a_confirmed_empty_response(bench, tmp_path, monkeypatch):
    monkeypatch.setattr(bench.cell, "_docker_cli", lambda *_: Path("trusted-docker"))
    monkeypatch.setattr(bench.cell, "_remove_owned", lambda *_: None)

    def capture(argv, *_):
        if argv[1] == "image":
            return bench.cell.CellResult(0, (bench.PYTHON_IMAGE + " linux/amd64\n").encode(), b"", None)
        raise OSError("private client diagnostic canary")

    monkeypatch.setattr(bench.cell, "_capture", capture)
    with pytest.raises(RuntimeError, match="capture failed") as err:
        bench.run_python(ROOT, tmp_path)
    folder = tmp_path / "cells"
    raw = json.loads((folder / "discount.first.capture.json").read_bytes())
    assert raw["capture_error"] == "no-capture-result" and raw["returncode"] is None
    assert raw["stdout_b64"] == raw["stderr_b64"] == ""
    fail = json.loads((folder / "discount.first.failure.json").read_bytes())
    assert (fail["reason"], fail["exception_type"]) == ("capture-raised", "OSError")
    assert "private client diagnostic" not in str(err.value)
    assert all(b"private client diagnostic" not in path.read_bytes() for path in folder.iterdir())


@pytest.fixture
def bench():
    spec = importlib.util.spec_from_file_location("bend_eval_python", ROOT / "tools/bend_eval_python.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stages_only_named_bytes_and_keeps_docker_local(bench, tmp_path, monkeypatch):
    root, work = tmp_path / "input", tmp_path / "scratch,with comma"
    work.mkdir()
    shutil.copytree(ROOT / FIX, root / FIX)
    (root / FIX / "discount" / "sitecustomize.py").write_text("raise AssertionError()")
    (root / FIX / "driver.py").write_text("raise AssertionError('not the trusted driver')")
    (work / "operator.env").write_text("synthetic canary")
    monkeypatch.setenv("DOCKER_HOST", "tcp://invalid:2375")
    monkeypatch.setenv("DOCKER_CONFIG", str(work))
    monkeypatch.setenv("HTTPS_PROXY", "http://synthetic.invalid")
    monkeypatch.setattr(bench.cell, "_docker_cli", lambda *_: Path("trusted-docker"))
    calls = []

    def capture(argv, cwd, env, deadline, limit):
        calls.append(argv[1])
        assert Path(env["DOCKER_CONFIG"]).is_relative_to(cwd)
        assert not list(Path(env["DOCKER_CONFIG"]).iterdir())
        assert env["DOCKER_HOST"].startswith(("npipe://", "unix://"))
        assert "HTTPS_PROXY" not in env
        if argv[1] == "image":
            return bench.cell.CellResult(0, (bench.PYTHON_IMAGE + " linux/amd64\n").encode(), b"", None)
        assert argv[1] == "run" and argv.count("--mount") == 1
        assert {"--platform=linux/amd64", "--network=none", "--pull=never", "--read-only",
                "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--no-healthcheck", bench.PYTHON_IMAGE} <= set(argv)
        fields = next(csv.reader([argv[argv.index("--mount") + 1]]))
        assert {"type=bind", "readonly", "bind-recursive=disabled"} <= set(fields)
        staged = Path(next(f.removeprefix("source=") for f in fields if f.startswith("source=")))
        assert staged.is_relative_to(cwd) and staged != cwd
        files = {f.relative_to(staged).as_posix() for f in staged.rglob("*") if f.is_file()}
        assert files == {
            "src/ontofactory/__init__.py",
            *("src/ontofactory/pdd/" + n + ".py" for n in
              ("__init__", "spec", "verify", "intent", "landscape", "mutate", "receipt")),
            (FIX / "driver.py").as_posix(),
            *((FIX / name / file).as_posix() for name in ("discount", "access", "natural")
              for file in ("contracts.py", "policy.py", "mutant/policy.py")),
        }
        assert (staged / FIX / "driver.py").read_bytes() == (ROOT / FIX / "driver.py").read_bytes()
        return bench.cell.CellResult(125, b"", b"synthetic launch failure", None)

    monkeypatch.setattr(bench.cell, "_capture", capture)
    monkeypatch.setattr(bench.cell, "_remove_owned", lambda *_: None)
    with pytest.raises(RuntimeError, match="cell failed"):
        bench.run_python(root, work)
    assert calls == ["image", "run"]
    assert {p.name for p in work.iterdir()} == {"operator.env", "cells"}
    assert (work / "operator.env").read_text() == "synthetic canary"
    records = work / "cells"
    for path in records.iterdir():
        data = path.read_bytes()
        assert b"synthetic canary" not in data and b"DOCKER_CONFIG" not in data and b"--entrypoint" not in data


def test_changed_contract_is_not_the_fixed_experiment(bench, tmp_path, monkeypatch):
    shutil.copytree(ROOT / FIX, tmp_path / FIX)
    path = tmp_path / FIX / "natural/contracts.py"
    path.write_bytes(path.read_bytes() + b"\n# changed\n")
    monkeypatch.setattr(bench.cell, "_capture", lambda *_: pytest.fail("must reject before Docker"))
    with pytest.raises(ValueError, match="fixture"):
        bench.run_python(tmp_path, tmp_path)


def test_wrong_or_missing_image_never_runs(bench, tmp_path, monkeypatch):
    monkeypatch.setattr(bench.cell, "_docker_cli", lambda *_: Path("trusted-docker"))

    def inspect(argv, *_):
        assert argv[1:3] == ["image", "inspect"]
        return bench.cell.CellResult(0, (bench.PYTHON_IMAGE + " linux/amd64 volumes\n").encode(), b"", None)

    monkeypatch.setattr(bench.cell, "_capture", inspect)
    with pytest.raises(RuntimeError, match="image"):
        bench.run_python(ROOT, tmp_path)


def test_fixed_requests_repeat_and_keep_the_same_contract(bench, tmp_path, monkeypatch):
    monkeypatch.setattr(bench.cell, "_docker_cli", lambda *_: Path("trusted-docker"))
    calls = []

    def record(argv, *_):
        if argv[1] == "image":
            return bench.cell.CellResult(0, (bench.PYTHON_IMAGE + " linux/amd64\n").encode(), b"", None)
        Path(argv[argv.index("--cidfile") + 1]).write_bytes(b"a" * 64)
        calls.append(tuple(argv[-3:]))
        return bench.cell.CellResult(0, _wire(*calls[-1]), b"", None)

    monkeypatch.setattr(bench.cell, "_capture", record)
    report = bench.run_python(ROOT, tmp_path)
    index = tmp_path / "cells/artifacts.json"
    assert report["artifacts"] == {**json.loads(index.read_bytes()), "cells/artifacts.json": _digest(index)}
    assert all(_digest(tmp_path / rel) == sha for rel, sha in report["artifacts"].items())
    assert report["image"] == bench.PYTHON_IMAGE
    workloads = report["workloads"]
    assert set(workloads) == {"discount", "access", "natural"}
    assert len(calls) == 10
    for name in workloads:
        w = workloads[name]
        method = "sampled" if name == "natural" else "exhaustive"
        assert calls.count((name, "valid", method)) == 2
        for attempt in ("first", "repeat", "mutant"):
            obs = w[attempt]
            assert obs["method"] == method
            assert json.loads((tmp_path / f"cells/{name}.{attempt}.observation.json").read_bytes()) == obs
        for role, filename in (("contract", "contracts.py"), ("valid", "policy.py"), ("mutant", "mutant/policy.py")):
            data = (ROOT / FIX / name / filename).read_bytes()
            source = w["fixture"][role]
            assert (source["sha256"], source["bytes"], source["lines"]) == (
                hashlib.sha256(data).hexdigest(), len(data), len(data.splitlines()))
    assert workloads["natural"]["exhaustive_refusal"]["status"] == "refused"
