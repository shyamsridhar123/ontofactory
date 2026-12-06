"""ast_index on the fixture package. graphify never runs here: subprocess.run is replaced by a fake
that answers --version and writes graph.json, a real capture of graphify 0.9.112
(`graphify update <staged copy of tests/fixtures/pycode> --force --no-cluster`)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ontofactory import ast_index
from ontofactory.ast_index import CodeGraph, GraphifyUnavailable, affected, build_code_graph, find_graphify

FIXTURE = Path(__file__).parent / "fixtures" / "pycode"
GRAPH_JSON = FIXTURE / "graphify-0.9.112-graph.json"
SO = "lfs.overrides.sales_order"
ERP_SO = "erpnext.selling.doctype.sales_order.sales_order"
SYMBOL_KINDS = ("module", "class", "function", "method")
REQUIRED_APPROVAL_IMPACT = [
    ("lfs.policy.approval", 1, "imports"),
    ("lfs.policy.approval.validate", 1, "calls"),
    ("lfs.overrides.sales_order", 2, "imports_from"),
    (f"{SO}.LarkspurSalesOrder.apply_discount_policy", 2, "calls"),
    (f"{SO}.LarkspurSalesOrder.validate", 3, "calls"),
]


class FakeGraphify:
    """Stands in for subprocess.run: answers --version and, for update, writes graph into GRAPHIFY_OUT."""

    def __init__(self, version="graphify 0.9.112", graph=GRAPH_JSON, returncode=0):
        self.version, self.graph, self.returncode = version, graph, returncode
        self.calls = []
        self.staged = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((cmd, kwargs))
        if cmd[1] == "--version":
            # graphify prints its stale-skill warning on stderr; only stdout carries the version
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{self.version}\n", stderr="warning: skill is from graphify 0.9.17\n")
        stage = Path(cmd[2])
        self.staged = sorted(p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file())
        if self.returncode == 0 and self.graph:
            out = Path(kwargs["env"]["GRAPHIFY_OUT"])
            shutil.copy(self.graph, out / "graph.json")
        return subprocess.CompletedProcess(cmd, self.returncode, stdout="", stderr="boom" if self.returncode else "")


@pytest.fixture
def exe(tmp_path):
    path = tmp_path / "graphify.exe"
    path.write_text("")
    return path


def by_id(graph):
    return {n["id"]: n for n in graph.nodes}


def edge_labels(graph):
    return {(e["src"], e["rel"], e["dst"]): e["confidence_label"] for e in graph.edges}


def symbols(graph):
    return {n["id"] for n in graph.nodes if n["kind"] in SYMBOL_KINDS}


def fixture_file(rel):
    return (FIXTURE / rel).resolve().as_posix()


def test_pyast_graph_of_the_fixture():
    graph = build_code_graph([FIXTURE], backend="pyast")
    assert graph.backend == "pyast" and graph.notes == [] and graph.paths == [FIXTURE.resolve().as_posix()]
    nodes = by_id(graph)
    assert nodes[f"{SO}.LarkspurSalesOrder.validate"] == {
        "id": f"{SO}.LarkspurSalesOrder.validate",
        "kind": "method",
        "label": "validate",
        "file": fixture_file("lfs/overrides/sales_order.py"),
        "line": 10,
    }
    assert nodes["lfs.policy"]["kind"] == "module" and nodes["lfs.policy"]["file"] == fixture_file("lfs/policy/__init__.py")
    assert nodes["lfs.policy.discount.required_approval"]["kind"] == "function"
    assert nodes[f"{SO}.LarkspurSalesOrder"]["kind"] == "class"
    assert nodes["frappe.get_roles"] == {"id": "frappe.get_roles", "kind": "external", "label": "frappe.get_roles", "file": None, "line": None}
    # log.info is a module-level variable inside an indexed module: no edge and no invented node
    assert not [n for n in nodes if n.startswith("lfs.policy.audit.log")]
    edges = edge_labels(graph)
    assert edges[("lfs.policy.discount", "contains", "lfs.policy.discount.required_approval")] == "EXTRACTED"
    assert edges[(f"{SO}.LarkspurSalesOrder", "method", f"{SO}.LarkspurSalesOrder.validate")] == "EXTRACTED"
    assert edges[("lfs.policy.approval.validate", "calls", "lfs.policy.discount.required_approval")] == "EXTRACTED"
    assert edges[(f"{SO}.LarkspurSalesOrder.validate", "calls", "lfs.policy.base.PolicyMixin.log_policy")] == "EXTRACTED"
    assert edges[(f"{SO}.LarkspurSalesOrder.validate", "calls", f"{ERP_SO}.SalesOrder.validate")] == "INFERRED"
    assert edges[(f"{SO}.LarkspurSalesOrder", "inherits", f"{ERP_SO}.SalesOrder")] == "EXTRACTED"
    assert edges[("lfs.policy.approval", "imports", "frappe")] == "EXTRACTED"
    assert edges[("lfs.policy.approval", "imports_from", "lfs.policy.discount")] == "EXTRACTED"
    assert edges[("lfs.policy.approval", "imports", "lfs.policy.discount.required_approval")] == "EXTRACTED"
    assert edges[("lfs.policy.approval", "imports_from", "lfs.policy.audit")] == "EXTRACTED"  # from . import audit
    assert build_code_graph([FIXTURE], backend="pyast") == graph


def test_auto_without_graphify_runs_pyast_and_says_why(monkeypatch, tmp_path):
    monkeypatch.setattr(ast_index, "DEFAULT_GRAPHIFY", tmp_path / "missing" / "graphify.exe")
    monkeypatch.setattr(ast_index, "on_path", lambda name: None)
    graph = build_code_graph([FIXTURE])
    assert graph.backend == "pyast"
    assert graph.notes[0].startswith("graphify not used:")
    assert "not found" in graph.notes[0] and "not on PATH" in graph.notes[0]
    with pytest.raises(GraphifyUnavailable, match="not on PATH"):
        build_code_graph([FIXTURE], backend="graphify")


def test_graphify_backend_maps_real_graphify_output(monkeypatch, tmp_path, exe):
    monkeypatch.setattr(ast_index.subprocess, "run", FakeGraphify())
    graph = build_code_graph([FIXTURE], cache_dir=tmp_path / "cache", graphify_exe=exe)
    assert (graph.backend, graph.backend_version) == ("graphify", "0.9.112")
    assert graph.notes == [f"graphify 0.9.112 at {exe.resolve()}"]
    nodes = by_id(graph)
    assert nodes[f"{SO}.LarkspurSalesOrder.apply_discount_policy"] == {
        "id": f"{SO}.LarkspurSalesOrder.apply_discount_policy",
        "kind": "method",
        "label": "apply_discount_policy",
        "file": fixture_file("lfs/overrides/sales_order.py"),
        "line": 15,
    }
    assert nodes["lfs.policy"] == {"id": "lfs.policy", "kind": "module", "label": "policy", "file": fixture_file("lfs/policy/__init__.py"), "line": 1}
    assert nodes["lfs.policy.base.PolicyMixin"]["kind"] == "class"
    assert nodes["lfs.policy.discount._role_limit"]["kind"] == "function"
    assert nodes["frappe"]["kind"] == "external"
    assert nodes["salesorder"] == {"id": "salesorder", "kind": "external", "label": "SalesOrder", "file": None, "line": None}
    assert nodes["lfs_policy_discount_rationale_16"]["kind"] == "rationale"
    raw = json.loads(GRAPH_JSON.read_text(encoding="utf-8"))
    assert len(graph.edges) == len(raw["links"])  # every graphify edge kept, none invented
    assert sorted(e["confidence_label"] for e in graph.edges) == sorted(e["confidence"] for e in raw["links"])
    edges = edge_labels(graph)
    assert edges[("lfs.policy.approval.validate", "calls", "lfs.policy.discount.required_approval")] == "EXTRACTED"
    assert edges[(f"{SO}.LarkspurSalesOrder", "uses", "lfs.policy.base.PolicyMixin")] == "INFERRED"
    assert edges[(f"{SO}.LarkspurSalesOrder", "inherits", "salesorder")] == "EXTRACTED"


def test_both_backends_agree_on_symbols_and_impact(monkeypatch, tmp_path, exe):
    monkeypatch.setattr(ast_index.subprocess, "run", FakeGraphify())
    from_graphify = build_code_graph([FIXTURE], graphify_exe=exe)
    from_pyast = build_code_graph([FIXTURE], backend="pyast")
    assert from_graphify.backend == "graphify"
    assert symbols(from_graphify) == symbols(from_pyast)
    assert affected(from_graphify, "lfs.policy.discount.required_approval") == REQUIRED_APPROVAL_IMPACT
    assert affected(from_pyast, "lfs.policy.discount.required_approval") == REQUIRED_APPROVAL_IMPACT


def test_graphify_reads_only_a_temp_copy_and_writes_only_the_cache(monkeypatch, tmp_path, exe):
    before = sorted(p.relative_to(FIXTURE).as_posix() for p in FIXTURE.rglob("*"))
    fake = FakeGraphify()
    monkeypatch.setattr(ast_index.subprocess, "run", fake)
    cache = tmp_path / "cache"
    build_code_graph([FIXTURE / "lfs"], cache_dir=cache, graphify_exe=exe)  # package dir: staged as lfs/...
    cmd, kwargs = fake.calls[-1]
    stage = Path(cmd[2])
    assert cmd == [str(exe.resolve()), "update", str(stage), "--force", "--no-cluster"]
    assert not stage.exists()  # the copy is gone afterwards
    assert FIXTURE.resolve() not in stage.parents and cache.resolve() not in stage.parents
    assert Path(kwargs["cwd"]) == stage.parent
    assert fake.staged == [
        "lfs/__init__.py",
        "lfs/overrides/__init__.py",
        "lfs/overrides/sales_order.py",
        "lfs/policy/__init__.py",
        "lfs/policy/approval.py",
        "lfs/policy/audit.py",
        "lfs/policy/base.py",
        "lfs/policy/discount.py",
    ]
    out = Path(kwargs["env"]["GRAPHIFY_OUT"])
    assert out.parent == (cache / "graphify-out").resolve()
    assert all(kw["env"]["GRAPHIFY_NO_AUTO_REFRESH"] == "1" for _, kw in fake.calls)
    assert (out / "graph.json").is_file()
    assert sorted(p.relative_to(FIXTURE).as_posix() for p in FIXTURE.rglob("*")) == before


def test_a_stale_graph_json_is_never_read(monkeypatch, tmp_path, exe):
    fake = FakeGraphify()
    monkeypatch.setattr(ast_index.subprocess, "run", fake)
    cache = tmp_path / "cache"
    build_code_graph([FIXTURE], backend="graphify", cache_dir=cache, graphify_exe=exe)
    out = Path(fake.calls[-1][1]["env"]["GRAPHIFY_OUT"])
    assert (out / "graph.json").is_file()  # left behind by the first run
    fake.graph = None  # the next run exits 0 but writes nothing
    with pytest.raises(GraphifyUnavailable, match="exited 0"):
        build_code_graph([FIXTURE], backend="graphify", cache_dir=cache, graphify_exe=exe)
    fake.graph = GRAPH_JSON
    build_code_graph([FIXTURE / "lfs"], backend="graphify", cache_dir=cache, graphify_exe=exe)
    assert Path(fake.calls[-1][1]["env"]["GRAPHIFY_OUT"]) != out  # another path set, another output dir


def test_old_graphify_is_refused(monkeypatch, exe):
    monkeypatch.setattr(ast_index.subprocess, "run", FakeGraphify(version="graphify 0.9.17"))
    graph = build_code_graph([FIXTURE], graphify_exe=exe)
    assert graph.backend == "pyast"
    assert "is graphify 0.9.17, need >= 0.9.91" in graph.notes[0]
    with pytest.raises(GraphifyUnavailable, match="0.9.17"):
        find_graphify(exe)


def test_failed_graphify_run_falls_back_under_auto_and_raises_when_forced(monkeypatch, exe):
    monkeypatch.setattr(ast_index.subprocess, "run", FakeGraphify(returncode=1))
    graph = build_code_graph([FIXTURE], graphify_exe=exe)
    assert graph.backend == "pyast" and "exited 1: boom" in graph.notes[0]
    with pytest.raises(GraphifyUnavailable, match="exited 1"):
        build_code_graph([FIXTURE], backend="graphify", graphify_exe=exe)


def test_find_graphify_prefers_the_factory_install_over_path(monkeypatch, tmp_path):
    default = tmp_path / "tools" / "graphify.exe"
    on_path = tmp_path / "bin" / "graphify.exe"
    for path in (default, on_path):
        path.parent.mkdir()
        path.write_text("")
    versions = {str(default): "graphify 0.9.112", str(on_path): "graphify 0.9.17"}
    monkeypatch.setattr(ast_index, "DEFAULT_GRAPHIFY", default)
    monkeypatch.setattr(ast_index, "on_path", lambda name: str(on_path))
    monkeypatch.setattr(
        ast_index.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=versions[cmd[0]], stderr="")
    )
    assert find_graphify() == (str(default.resolve()), "0.9.112")
    with pytest.raises(GraphifyUnavailable, match="0.9.17"):
        find_graphify(on_path)  # an explicit choice is never swapped for another install
    default.unlink()
    with pytest.raises(GraphifyUnavailable) as err:
        find_graphify()
    assert "not found" in str(err.value) and "is graphify 0.9.17" in str(err.value)


def test_graphify_mapping_handles_edges_key_labels_and_dangling_endpoints(monkeypatch, tmp_path, exe):
    """graphify extract writes "edges" rather than "links"; AMBIGUOUS must survive; duplicates keep the surest label."""
    code = {"file_type": "code", "source_file": "lfs/policy/discount.py"}
    data = {
        "nodes": [
            {"id": "d", "label": "discount.py", "source_location": "L1", **code},
            {"id": "d_req", "label": "required_approval()", "source_location": "L15", **code},
            {"id": "d_lim", "label": "_role_limit()", "source_location": "L7", **code},
        ],
        "edges": [
            {"source": "d_req", "target": "d_lim", "relation": "calls", "confidence": "INFERRED"},
            {"source": "d_lim", "target": "d_req", "relation": "calls", "confidence": "AMBIGUOUS"},
            {"source": "d", "target": "d_req", "relation": "contains"},
            {"source": "d", "target": "d_lim", "relation": "contains", "confidence": "AMBIGUOUS"},
            {"source": "d", "target": "d_lim", "relation": "contains", "confidence": "EXTRACTED"},
            {"source": "d_req", "target": "ghost", "relation": "calls", "confidence": "EXTRACTED"},
        ],
    }
    graph_file = tmp_path / "synthetic-graph.json"
    graph_file.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(ast_index.subprocess, "run", FakeGraphify(graph=graph_file))
    graph = build_code_graph([FIXTURE], backend="graphify", graphify_exe=exe)
    req, lim = "lfs.policy.discount.required_approval", "lfs.policy.discount._role_limit"
    assert graph.edges == [
        {"src": "lfs.policy.discount", "rel": "contains", "dst": lim, "confidence_label": "EXTRACTED"},
        {"src": "lfs.policy.discount", "rel": "contains", "dst": req, "confidence_label": "EXTRACTED"},
        {"src": lim, "rel": "calls", "dst": req, "confidence_label": "AMBIGUOUS"},
        {"src": req, "rel": "calls", "dst": "ghost", "confidence_label": "EXTRACTED"},
        {"src": req, "rel": "calls", "dst": lim, "confidence_label": "INFERRED"},
    ]
    assert by_id(graph)["ghost"] == {"id": "ghost", "kind": "external", "label": "ghost", "file": None, "line": None}
    assert by_id(graph)[req]["file"] == fixture_file("lfs/policy/discount.py")


def test_affected_walks_callers_importers_and_subclasses():
    graph = build_code_graph([FIXTURE], backend="pyast")
    assert affected(graph, "lfs.policy.discount.required_approval") == REQUIRED_APPROVAL_IMPACT
    assert affected(graph, "discount.required_approval", depth=1) == REQUIRED_APPROVAL_IMPACT[:2]
    assert affected(graph, "lfs.policy.base.PolicyMixin") == [
        ("lfs.overrides.sales_order", 1, "imports"),
        (f"{SO}.LarkspurSalesOrder", 1, "inherits"),
    ]
    with pytest.raises(KeyError):
        affected(graph, "no_such_symbol")
    with pytest.raises(ValueError, match="ambiguous"):
        affected(graph, "validate")


def test_save_and_load_round_trip(tmp_path):
    graph = build_code_graph([FIXTURE], backend="pyast")
    graph.save(tmp_path / "code-graph.json")
    assert CodeGraph.load(tmp_path / "code-graph.json") == graph


def test_path_specs(tmp_path):
    by_root = build_code_graph([FIXTURE], backend="pyast")
    by_package_dir = build_code_graph(FIXTURE / "lfs", backend="pyast")  # package name found from __init__.py
    assert by_package_dir.nodes == by_root.nodes and by_package_dir.edges == by_root.edges
    renamed = tmp_path / "lfs-src"
    shutil.copytree(FIXTURE / "lfs", renamed)
    by_tuple = build_code_graph([(renamed, "lfs")], backend="pyast")
    assert symbols(by_tuple) == symbols(by_root)
    with pytest.raises(ValueError, match="not a directory"):
        build_code_graph([FIXTURE / "lfs" / "__init__.py"], backend="pyast")
    with pytest.raises(ValueError, match="unknown backend"):
        build_code_graph([FIXTURE], backend="tree-sitter")


def test_graphify_comes_from_path_never_the_working_folder(monkeypatch, tmp_path):
    """The factory runs from the checkout that agents write, and shutil.which looks in the working folder first on
    Windows, so a graphify.bat planted there would run as the operator (2026-12-05 review)."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "graphify.bat").write_text("@echo graphify 9.9.9 > ran.txt\n@echo graphify 9.9.9\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)  # a shift does not set it
    monkeypatch.setattr(ast_index, "DEFAULT_GRAPHIFY", tmp_path / "missing" / "graphify.exe")
    with pytest.raises(GraphifyUnavailable, match="not on PATH"):
        find_graphify()
    assert not (tmp_path / "ran.txt").exists()
