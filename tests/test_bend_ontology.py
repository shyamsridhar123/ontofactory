"""Native graphs describe declarations, but only the host's current receipt supplies evidence."""
import json
import shutil
from types import SimpleNamespace

import pytest

from ontofactory.config import from_dict
from ontofactory.lifecycle import bend_receipt
from ontofactory.ontology import Ontology, build_ontology, promote_evidenced, rdf, record_evidence
from ontofactory.pdd import bend_manifest
from ontofactory.pdd.intent import spec_dir_hash
from test_bend_receipt_authority import checked
from test_bend_state import paths


SPECS = "design/work/specs"
ITEM = "SALE"
SUBJECT = "bend:app/policy.bend#permit"
TEST = "tests/test_bridge.py::test_limit"
OTHER_TEST = "tests/test_bridge.py::test_adapter"
LAW = "Contract:bend:SALE:law:limit"
RUNTIME = "Contract:bend:SALE:runtime:" + TEST
BOUNDARY = "Test:bend:SALE:" + TEST
REQ = "Requirement:SALE."
SCHEMA = "ontofactory.bend-receipt/v1"


def legacy(directory):
    return {"spec_hash": spec_dir_hash(directory),
            "clauses": [{"clause": "limit", "status": "proved", "method": "exhaustive"}],
            "trusted": [{"test": TEST, "status": "passed"}]}


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "live"
    spec = root / SPECS / ITEM
    spec.mkdir(parents=True)
    home = tmp_path / "operator"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(bend_manifest, "OPERATOR_REGISTRY", home / "enrolled.json")
    config = from_dict({"pdd": {"specs_dir": SPECS, "bend_items": [ITEM]}})
    manifest = dict(version=1, item=ITEM, subject="app/policy.bend", entrypoint="permit", domain="U32",
                    interface="permit(bp) -> Bool", proof="proofs/SALE/PROOF.bend", sources=["app/main.bend"],
                    glue=[], law_helpers=[], proof_helpers=[], laws={"R1": ["limit"], "R2": ["mixed"]},
                    boundary_tests={"R2": [TEST], "R3": [OTHER_TEST]})
    (spec / "bend.json").write_text(json.dumps(manifest))
    (spec / "LAWS.bend").write_text("// fixture\n")
    (spec / "intent.md").write_text("- R1: formal\n- R2: mixed\n- R3: runtime\n")
    (spec / "contracts.py").write_text(
        's = Spec("app.policy:permit")\n@s.ensures("limit", requirement="R1")\ndef limit(): pass\n'
        f's.trusted("T1", guards="app.policy.permit", test="{TEST}")\n')
    py = spec.parent / "PY"
    py.mkdir()
    for name in ("contracts.py", "intent.md"):
        shutil.copyfile(spec / name, py / name)
    return root, config, spec


def accepted(checkout, monkeypatch):
    root, config, spec = checkout
    receipt = dict(schema=SCHEMA, item=ITEM, subject=SUBJECT, proof="proofs/SALE/PROOF.bend", domain="U32",
                   interface="permit(bp) -> Bool", gate_sha256="a" * 64,
                   gate=dict(kernel_sha256="b" * 64, revision="c" * 40, binary_sha256="d" * 64),
                   kernel=dict(outcome="kernel-accepted", diagnostics_sha256="e" * 64),
                   requirements={
                       "R1": dict(status="bend-proved", laws=["limit"], tests=[]),
                       "R2": dict(status="runtime-tested", laws=["mixed"], tests=[TEST]),
                       "R3": dict(status="runtime-tested", laws=[], tests=[OTHER_TEST]),
                   })
    (spec / "receipt.json").write_text(json.dumps(receipt))
    monkeypatch.setattr(bend_receipt, "authenticated_receipt",
                        lambda repo, cfg, item: receipt if (repo, cfg, item) == (root, config, ITEM) else None)


def test_authenticated_claims_and_weakest_requirement_survive_graph_exports(checkout, monkeypatch, tmp_path):
    root, config, _ = checkout
    accepted(checkout, monkeypatch)
    onto = build_ontology(config, root=root)
    onto.save(tmp_path / "graph.json")
    for graph in (onto, Ontology.load(tmp_path / "graph.json"), rdf.from_ntriples(rdf.to_ntriples(onto))):
        promote_evidenced(graph)
        assert graph.validate() == []
        assert graph.nodes[LAW]["status"] == "confirmed"
        assert graph.nodes["Verification:bend:SALE:law:limit"]["props"]["status"] == "bend-proved"
        assert graph.edges[LAW, "constrains", "Symbol:" + SUBJECT]["status"] == "confirmed"
        assert graph.edges[BOUNDARY, "verifies", RUNTIME]["status"] == "confirmed"
        assert graph.nodes["Contract:bend:SALE:law:mixed"]["props"]["evidence"] == "bend-proved"
        assert graph.nodes[RUNTIME]["props"]["evidence"] == "runtime-tested"
        assert not graph.inn(RUNTIME, "evidences")
        for rid, strength in (("R1", "bend-proved"), ("R2", "runtime-tested"), ("R3", "runtime-tested")):
            req = graph.nodes[REQ + rid]
            assert req["status"] == "confirmed" and strength in req["label"]
            assert req["prov"]["gate_sha256"] == "a" * 64
        assert graph.nodes["Contract:PY.limit"]["status"] == "proposed"
        assert graph.nodes["Symbol:app.policy.permit"]["status"] == "proposed"
        assert graph.nodes["Test:" + TEST]["status"] == "proposed"


@pytest.mark.parametrize("damage", ["missing-receipt", "no-ledger", "failed", "unknown", "invalid-manifest",
                                    "missing-manifest", "unenrolled-manifest", "registry-only", "orphan-receipt"])
def test_native_obligation_never_falls_through_to_python(checkout, damage):
    root, config, spec = checkout
    if damage in {"missing-manifest", "registry-only", "orphan-receipt"}:
        (spec / "bend.json").unlink()
    if damage == "invalid-manifest":
        (spec / "bend.json").write_text("not JSON")
    if damage in {"registry-only", "orphan-receipt", "unenrolled-manifest"}:
        config.pdd.bend_items.clear()
    if damage == "registry-only":
        bend_manifest.OPERATOR_REGISTRY.write_text(json.dumps({str(root): [ITEM]}))
    if damage != "missing-receipt":
        raw = legacy(spec)
        if damage in {"no-ledger", "orphan-receipt", "failed", "unknown"}:
            raw.update(schema=SCHEMA if damage != "unknown" else SCHEMA.replace("v1", "v99"),
                       kernel={"outcome": "invalid-or-incomplete" if damage == "failed" else "kernel-accepted"})
        (spec / "receipt.json").write_text(json.dumps(raw))
    py = spec.parent / "PY"
    (py / "receipt.json").write_text(json.dumps(legacy(py)))
    onto = build_ontology(config, root=root)
    assert onto.validate() == []
    assert onto.nodes["Contract:PY.limit"]["status"] == "confirmed"
    assert onto.nodes[REQ + "R1"]["status"] == "proposed"
    assert not onto.nodes_of("Receipt")
    if damage in {"missing-receipt", "no-ledger", "failed", "unknown"}:
        assert onto.nodes[LAW]["status"] == "proposed"
        assert onto.nodes[BOUNDARY]["status"] == "proposed"
        assert not onto.inn(LAW, "evidences")


def test_python_evidence_cannot_repromote_a_native_law_or_consume_its_test(checkout):
    root, config, spec = checkout
    # Python's DSL accepts free-form test strings, including a spelling reserved for a native test.
    with (spec.parent / "PY/contracts.py").open("a") as out:
        out.write(f's.trusted("T2", guards="app.policy.permit", test="{BOUNDARY.removeprefix("Test:")}")\n')
    graph = build_ontology(config, root=root)
    assert graph.nodes[LAW]["status"] == "proposed"
    clause = SimpleNamespace(clause="limit", status="proved", method="python")
    record_evidence(graph, "PY", [clause], [SimpleNamespace(test=BOUNDARY.removeprefix("Test:"), status="passed")])
    graph.add_edge("Verification:PY.limit", "evidences", LAW)
    promote_evidenced(graph)
    assert graph.nodes[LAW]["status"] == graph.nodes[REQ + "R1"]["status"] == "proposed"
    assert graph.nodes[BOUNDARY]["props"].get("result") != "passed"
    assert graph.nodes["Trusted:PY.T2"]["status"] == "proposed"


def test_copied_checkout_foreign_specs_and_configless_build_cannot_borrow_authority(checkout, tmp_path, monkeypatch):
    root, config, _ = checkout
    accepted(checkout, monkeypatch)
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    for graph in (build_ontology(config, root=copy), build_ontology(config, root=root, specs_dir=copy / SPECS),
                  build_ontology(root=root, specs_dir=SPECS)):
        assert graph.validate() == []
        assert graph.nodes[REQ + "R1"]["status"] == "proposed"
        assert all(node["status"] == "proposed" for node in graph.nodes_of("Contract"))


@pytest.mark.parametrize("old_backend", ["bend", "python"])
def test_rebuild_does_not_inherit_historical_evidence_from_code_graph(checkout, tmp_path, monkeypatch, old_backend):
    root, config, spec = checkout
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    if old_backend == "bend":
        accepted(checkout, monkeypatch)
    else:
        config.pdd.bend_items.clear()
        (spec / "bend.json").unlink()
        (spec / "receipt.json").write_text(json.dumps(legacy(spec)))
    old = build_ontology(config, root=root)
    assert old.nodes[REQ + "R1"]["status"] == "confirmed"
    config.pdd.bend_items = [ITEM]
    historical = rdf.from_ntriples(rdf.to_ntriples(old))
    rebuilt = build_ontology(config, root=copy, code_graph=historical)
    assert rebuilt.validate() == []
    assert rebuilt.nodes[REQ + "R1"]["status"] == rebuilt.nodes[LAW]["status"] == "proposed"
    assert not rebuilt.inn(LAW, "evidences") and not rebuilt.nodes_of("Receipt")
    assert historical.nodes[REQ + "R1"]["status"] == "confirmed"  # input snapshot is unchanged


def test_code_graph_cannot_supply_an_edge_to_a_future_bend_node(checkout):
    root, config, _ = checkout
    graph = Ontology()
    graph.add_node("Verification:PY.limit", props={"status": "proved"})
    graph.add_edge("Verification:PY.limit", "evidences", LAW)
    graph.add_edge(LAW, "constrains", "Symbol:app.policy.permit")
    # Even a preexisting requirement whose props omit the item is not authority for the native requirement.
    graph.add_node(REQ + "R1", props={"text": "old claim"}, prov={"source": "historical"})
    rebuilt = build_ontology(config, root=root, code_graph=graph)
    assert rebuilt.validate() == []
    assert not rebuilt.inn(LAW, "evidences")
    assert [e["dst"] for e in rebuilt.out(LAW, "constrains")] == ["Symbol:" + SUBJECT]
    assert rebuilt.nodes[REQ + "R1"]["status"] == "proposed"


@pytest.mark.parametrize("enrollment", ["project", "operator"])
def test_standalone_specs_cannot_hide_enrollment_by_omitting_config_or_root(checkout, monkeypatch, tmp_path, enrollment):
    root, _, spec = checkout
    (root / ".git").mkdir()  # identifies the owner of the detached specs argument, never a proof credential
    (spec / "bend.json").unlink()
    (spec / "receipt.json").write_text(json.dumps(legacy(spec)))
    if enrollment == "operator":
        bend_manifest.OPERATOR_REGISTRY.write_text(json.dumps({str(root): [ITEM]}))
    else:
        (root / ".ontofactory").mkdir()
        (root / ".ontofactory/config.toml").write_text(f'[pdd]\nspecs_dir = "{SPECS}"\nbend_items = ["SALE"]\n')
    caller = tmp_path / "elsewhere"
    caller.mkdir()
    monkeypatch.chdir(caller)
    graph = build_ontology(specs_dir=spec.parent)
    assert graph.nodes[REQ + "R1"]["status"] == "proposed"
    assert graph.validate() == []
    empty_config = from_dict({"pdd": {"specs_dir": SPECS}})
    assert build_ontology(empty_config, root=root).nodes[REQ + "R1"]["status"] == "proposed"


def test_real_receipt_reader_only_confirms_the_unchanged_fixture_checkout(checked):
    root, config, _, _, pin, _ = checked  # disposable local checkout and ledger
    bend_receipt.direct_receipt(root, config, ITEM)
    graph = build_ontology(config, root=root)
    assert graph.nodes[REQ + "R1"]["prov"]["gate_sha256"] == pin
    assert graph.nodes[REQ + "R1"]["props"]["evidence"] == "bend-proved"
    assert graph.nodes[REQ + "R3"]["props"]["evidence"] == "runtime-tested"
    (root / "app/policy.bend").write_bytes(b"// changed after verification\n")
    stale = build_ontology(config, root=root)
    assert stale.nodes[REQ + "R1"]["status"] == "proposed" and not stale.nodes_of("Verification")
    assert graph.validate() == stale.validate() == []
