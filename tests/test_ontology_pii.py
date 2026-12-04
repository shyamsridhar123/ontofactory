"""NVIDIA Auto Ontology's PII rules, vendored unchanged but for one import line, and the pii they give a build."""

import hashlib
from pathlib import Path

from ontofactory.ontology import Ontology
from ontofactory.ontology.autoontology import ColumnInput, evaluate_rules
from ontofactory.ontology.build import fill_pii

AO = Path(__file__).resolve().parents[1] / "src" / "ontofactory" / "ontology" / "autoontology"
MODELS_BLOB = "6ae1b5a2859ebff14c4b5d39b633684647658c94"  # auto_ontology/pii_detection/models.py at d5217e0
RULES_BLOB = "e98e5c98e1177c224fcb78ba54314b69fd36e132"  # auto_ontology/pii_detection/rules.py at d5217e0


def blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def lf(name: str) -> bytes:
    return (AO / name).read_bytes().replace(b"\r\n", b"\n")


def test_the_vendored_files_are_auto_ontologys_own():
    """models.py is the upstream blob. rules.py is too once line 10 imports from auto_ontology again."""
    assert blob(lf("models.py")) == MODELS_BLOB
    lines = lf("rules.py").split(b"\n")
    assert lines[9] == b"from .models import ColumnInput, PiiDecision, PiiStatus"
    lines[9] = b"from auto_ontology.pii_detection.models import ColumnInput, PiiDecision, PiiStatus"
    assert blob(b"\n".join(lines)) == RULES_BLOB
    assert b"Apache License" in lf("LICENSE")
    assert all(lf(name).startswith(b"# SPDX-FileCopyrightText: Copyright (c) 2026, NVIDIA") for name in ("models.py",
                                                                                                        "rules.py"))


def test_rules_read_the_column_and_table_names_only():
    birth = evaluate_rules(ColumnInput(column_name="date_of_birth", table_name="Employee"))
    assert (birth.category, birth.confidence, birth.should_auto_tag()) == ("date_of_birth", 0.99, True)
    assert evaluate_rules(ColumnInput(column_name="first_name", table_name="Customer")).category == "person_name"
    assert evaluate_rules(ColumnInput(column_name="first_name", table_name="Sales Order")) is None
    assert not evaluate_rules(ColumnInput(column_name="product_name", table_name="Item")).should_auto_tag()


def field(onto: Ontology, entity: str, name: str, semtype: str, **props) -> str:
    fid = f"Field:{entity}.{name}"
    onto.add_node(fid, props={"entity": entity, "fieldname": name, "fieldtype": "x", "semtype": semtype, **props})
    onto.add_edge(f"Entity:{entity}", "hasField", fid)
    return fid


def test_fill_pii_tags_what_the_rules_decide_at_09_and_leaves_declarations():
    """The rules run on the column name, else the field name, with the entity's label as the table name. A declared
    pii stays as declared. Booleans, references, children and other values are left out (SPEC section 1.4)."""
    onto = Ontology()
    onto.add_node("Entity:emp", label="Employee", props={"module": "HR"})
    tagged = field(onto, "emp", "dob", "temporal", column="date_of_birth")
    named = field(onto, "emp", "first_name", "text")
    declared = field(onto, "emp", "mail", "text", pii="email_address", pii_from="declared")
    flag = field(onto, "emp", "email", "boolean")
    link = field(onto, "emp", "phone", "reference")
    plain = field(onto, "emp", "grade", "enum")
    fill_pii(onto.nodes.values())
    props = {fid: onto.get(fid)["props"] for fid in (tagged, named, declared, flag, link, plain)}
    assert (props[tagged]["pii"], props[tagged]["pii_from"]) == ("date_of_birth", "autoontology.rules")
    assert (props[named]["pii"], props[named]["pii_from"]) == ("person_name", "autoontology.rules")
    assert (props[declared]["pii"], props[declared]["pii_from"]) == ("email_address", "declared")
    assert all("pii" not in props[fid] for fid in (flag, link, plain))
