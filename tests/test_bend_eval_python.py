import csv
import hashlib
import importlib.util
import shutil
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
FIX = Path("tests/fixtures/bend/incumbent")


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
    assert list(work.iterdir()) == [work / "operator.env"]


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
    monkeypatch.setattr(bench.cell, "_capture", lambda *_: bench.cell.CellResult(
        0, (bench.PYTHON_IMAGE + " linux/amd64\n").encode(), b"", None))
    calls = []

    def record(*args):
        case, variant, method = args[-3:]
        calls.append((case, variant, method))
        return (variant, method)

    monkeypatch.setattr(bench, "_run_cell", record)
    report = bench.run_python(ROOT, tmp_path)
    assert report["image"] == bench.PYTHON_IMAGE
    workloads = report["workloads"]
    assert set(workloads) == {"discount", "access", "natural"}
    assert len(calls) == 10
    for name in workloads:
        w = workloads[name]
        method = "sampled" if name == "natural" else "exhaustive"
        assert calls.count((name, "valid", method)) == 2
        assert w["first"] == w["repeat"] == ("valid", method)
        assert w["mutant"] == ("mutant", method)
        for role, filename in (("contract", "contracts.py"), ("valid", "policy.py"), ("mutant", "mutant/policy.py")):
            data = (ROOT / FIX / name / filename).read_bytes()
            source = w["fixture"][role]
            assert (source["sha256"], source["bytes"], source["lines"]) == (
                hashlib.sha256(data).hexdigest(), len(data), len(data.splitlines()))
    assert workloads["natural"]["exhaustive_refusal"] == ("valid", "exhaustive")
