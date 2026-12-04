"""The adapter registry (SPEC section 2): discovery, owned keys, enabling, words, idioms and migration, and a core
that names no framework."""

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from ontofactory import adapters, pyast
from ontofactory.config import from_dict
from ontofactory.ontology import NEUTRAL_WORDS, SCHEMA_VERSION, Ontology, migrate
from ontofactory.ontology.words import show_id

SRC = Path(__file__).resolve().parents[1] / "src"
FRAMEWORK_WORDS = re.compile(
    r"frappe|erpnext|doctype|docevent|docperm|submittable|allow_on_submit|no_copy|permlevel|larkspur", re.I)


def test_the_core_names_no_framework():
    """Gate check C1 (SPEC section 8.2): no file under src/ontofactory names a framework word, other than the Frappe
    adapter's own folder and the router's data."""
    core = SRC / "ontofactory"
    skip = (core / "adapters" / "frappe", core / "router" / "data")
    found = [f"{path.relative_to(SRC).as_posix()}:{n}: {line.strip()}"
             for path in sorted(core.rglob("*")) if path.is_file() and path.suffix in (".py", ".md", "")
             and not any(path.is_relative_to(s) for s in skip) and "__pycache__" not in path.parts
             for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if FRAMEWORK_WORDS.search(line)]
    assert found == []


def test_adapters_are_found_by_module_and_own_their_keys():
    found = adapters.available()
    assert "frappe" in found and all(name == a.name for name, a in found.items())
    owned = adapters.owned_keys()
    assert owned["doctype_sources"] == ("frappe", []) and owned["modules"] == ("frappe", [])
    assert found["frappe"].path_keys == ("doctype_sources",)


def test_an_owned_key_enables_its_adapter_and_adapters_lists_them_in_order():
    assert adapters.enabled(from_dict({})) == []
    assert [a.name for a in adapters.enabled(from_dict({"ontology": {"doctype_sources": ["app"]}}))] == ["frappe"]
    assert [a.name for a in adapters.enabled({"modules": ["Selling"]})] == ["frappe"]  # a build's plain dict
    namespace = SimpleNamespace(ontology=SimpleNamespace(doctype_sources=["app"], modules=[]))
    assert [a.name for a in adapters.enabled(namespace)] == ["frappe"]
    assert [a.name for a in adapters.enabled(from_dict({"ontology": {"adapters": ["frappe"]}}))] == ["frappe"]


def test_words_overlay_the_neutral_words_with_the_first_enabled_adapters():
    neutral = adapters.words(from_dict({}))
    assert neutral == NEUTRAL_WORDS and neutral["Entity"] == "Entity" and neutral["entities_key"] == "entities"
    frappe = adapters.words(from_dict({"ontology": {"doctype_sources": ["app"]}}))
    assert set(frappe) == set(NEUTRAL_WORDS)
    assert (frappe["Entity"], frappe["Entities"], frappe["Event"], frappe["entities_key"]) == (
        "DocType", "DocTypes", "DocEvent", "doctypes")
    assert show_id("Entity:Sales Order", frappe) == "DocType:Sales Order"
    assert show_id("Event:Sales Order.validate", frappe) == "DocEvent:Sales Order.validate"
    assert show_id("Field:Sales Order.customer", frappe) == "Field:Sales Order.customer"
    assert show_id("Entity:Sales Order") == "Entity:Sales Order"
    assert all(isinstance(value, str) for value in frappe.values())


def test_idioms_are_the_union_of_the_enabled_adapters():
    frappe = adapters.available()["frappe"]
    both = adapters.idioms([frappe, SimpleNamespace(idioms=pyast.Idioms(row_calls=frozenset({"all"}),
                                                                         builtin_access=True))])
    assert both.read_calls == frozenset({"get"}) and both.write_calls == frozenset({"set", "db_set", "append"})
    assert both.row_calls == frozenset({"all"}) and both.builtin_access
    assert adapters.idioms([]) == pyast.Idioms()


V1 = {"version": 1, "report": {"dropped": [{"src": "Symbol:app.h", "rel": "handles", "dst": "DocEvent:Ghost.on_update",
                                            "reason": "DocType 'Ghost' is not in the loaded metadata",
                                            "source": "frappe.hooks", "ref": "app/hooks.py#doc_events"}],
                               "warnings": ["w"]},
      "nodes": [
          {"id": "DocType:Employee", "cls": "DocType", "label": "Employee", "status": "confirmed", "confidence": 1.0,
           "props": {"module": "HR", "istable": False, "is_submittable": True},
           "prov": {"source": "frappe.doctype", "ref": "hr/doctype/employee/employee.json"}},
          {"id": "DocType:Company", "cls": "DocType", "label": "Company", "status": "confirmed", "confidence": 1.0,
           "props": {"stub": True}, "prov": {"source": "frappe.doctype", "ref": "x"}},
          {"id": "DocEvent:Employee.validate", "cls": "DocEvent", "label": "Employee.validate", "status": "confirmed",
           "confidence": 1.0, "props": {"doctype": "Employee", "event": "validate"}, "prov": {"source": "frappe.hooks",
                                                                                              "ref": "h"}},
          {"id": "Field:Employee.company", "cls": "Field", "label": "Company", "status": "confirmed", "confidence": 1.0,
           "props": {"doctype": "Employee", "fieldname": "company", "fieldtype": "Link", "options": "Company",
                     "reqd": 1, "no_copy": 0}, "prov": {"source": "frappe.doctype", "ref": "e#company"}},
          {"id": "Field:Employee.date_of_birth", "cls": "Field", "label": "Date of Birth", "status": "confirmed",
           "confidence": 1.0, "props": {"doctype": "Employee", "fieldname": "date_of_birth", "fieldtype": "Date",
                                        "allow_on_submit": 1, "permlevel": 1, "set_only_once": 0,
                                        "fetch_from": "x.y"},
           "prov": {"source": "frappe.doctype", "ref": "e#date_of_birth"}},
          {"id": "Field:Employee.personal_email", "cls": "Field", "label": "Personal Email", "status": "confirmed",
           "confidence": 1.0, "props": {"doctype": "Employee", "fieldname": "personal_email", "fieldtype": "Data",
                                        "options": "Email"},
           "prov": {"source": "frappe.doctype", "ref": "e#personal_email"}},
      ],
      "edges": [
          {"src": "DocType:Employee", "rel": "hasField", "dst": "Field:Employee.company", "status": "confirmed",
           "confidence": 1.0, "prov": {"source": "frappe.doctype", "ref": "e#company"}},
          {"src": "DocType:Employee", "rel": "hasField", "dst": "Field:Employee.date_of_birth", "status": "confirmed",
           "confidence": 1.0, "prov": {"source": "frappe.doctype", "ref": "e#date_of_birth"}},
          {"src": "DocType:Employee", "rel": "hasField", "dst": "Field:Employee.personal_email",
           "status": "confirmed", "confidence": 1.0, "prov": {"source": "frappe.doctype", "ref": "e#personal_email"}},
          {"src": "Field:Employee.company", "rel": "linksTo", "dst": "DocType:Company", "status": "confirmed",
           "confidence": 1.0, "prov": {"source": "frappe.doctype", "ref": "e#company"}},
          {"src": "DocEvent:Employee.validate", "rel": "on", "dst": "DocType:Employee", "status": "confirmed",
           "confidence": 1.0, "prov": {"source": "frappe.hooks", "ref": "h"}},
      ]}


def test_a_version_1_file_migrates_through_the_adapter_that_claims_it(tmp_path):
    """Classes, ids and props are renamed; semtype, target, table and pii come from the functions the build uses
    (SPEC section 1.7). Records, provenance and report texts stay; ids in the report are renamed too."""
    data = migrate(json.loads(json.dumps(V1)))
    assert data["version"] == SCHEMA_VERSION == 2 and data["meta"] == {"adapters": {"frappe": 1}}
    nodes = {n["id"]: n for n in data["nodes"]}
    assert nodes["Entity:Employee"]["cls"] == "Entity"
    assert nodes["Entity:Employee"]["props"] == {"module": "HR", "child": False, "lockable": True,
                                                 "table": "tabEmployee"}
    assert nodes["Entity:Company"]["props"] == {"stub": True}
    assert nodes["Event:Employee.validate"]["props"] == {"entity": "Employee", "event": "validate"}
    assert nodes["Field:Employee.company"]["props"] == {
        "entity": "Employee", "fieldname": "company", "fieldtype": "Link", "options": "Company", "semtype": "reference",
        "target": "Company", "required": 1, "copy_off": 0}
    assert nodes["Field:Employee.date_of_birth"]["props"] == {
        "entity": "Employee", "fieldname": "date_of_birth", "fieldtype": "Date", "semtype": "temporal",
        "edit_after_lock": 1, "access_level": 1, "set_once": 0, "derived_from": "x.y",
        "pii": "date_of_birth", "pii_from": "autoontology.rules"}
    assert nodes["Field:Employee.personal_email"]["props"]["pii"] == "email_address"
    assert nodes["Field:Employee.personal_email"]["props"]["pii_from"] == "declared"
    assert {(e["src"], e["rel"], e["dst"]) for e in data["edges"]} >= {
        ("Field:Employee.company", "linksTo", "Entity:Company"), ("Event:Employee.validate", "on", "Entity:Employee")}
    assert data["report"]["dropped"][0]["dst"] == "Event:Ghost.on_update"
    assert data["report"]["dropped"][0]["reason"] == V1["report"]["dropped"][0]["reason"]

    path = tmp_path / "v1.json"
    path.write_text(json.dumps(V1), encoding="utf-8")
    onto = Ontology.load(path)
    assert onto.validate() == [] and onto.meta == {"adapters": {"frappe": 1}}
    assert onto.get("Field:Employee.company")["props"]["semtype"] == "reference"


def test_a_file_of_an_unknown_version_does_not_load(tmp_path):
    with pytest.raises(ValueError, match="version 3"):
        migrate({"version": 3, "nodes": [], "edges": []})


def test_replay_maps_the_upstream_snapshot_in_every_path_key(tmp_path):
    """Replay names the untracked .ontofactory/upstream/ snapshot by its path in --repo, for code_paths, graph_paths and
    each adapter's path keys."""
    from ontofactory.lifecycle.replay import Inputs

    repo = tmp_path / "repo"
    (repo / ".ontofactory").mkdir(parents=True)
    (repo / ".ontofactory" / "config.toml").write_text(
        '[ontology]\ndoctype_sources = ["app", ".ontofactory/upstream/core"]\ncode_paths = ["app"]\n', encoding="utf-8")
    (repo / "app").mkdir()
    (repo / "app" / "x.py").write_text("X = 1\n", encoding="utf-8")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.test"], ["config", "user.name", "t"],
                 ["config", "commit.gpgsign", "false"], ["add", "-A"], ["commit", "-q", "-m", "base"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True,
                         text=True).stdout.strip()
    config = Inputs(repo, tmp_path / "work").at(sha).config
    assert config.ontology.settings["doctype_sources"] == ["app", str(repo.resolve() / ".ontofactory/upstream/core")]
    assert config.ontology.code_paths == ["app"]
