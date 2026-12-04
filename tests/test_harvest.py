"""The host side of the Auto Ontology harvest (tools/autoontology/harvest.py, SPEC section 3.3): the join evidence it
measures with read-only SELECTs, the joins it reads from Auto Ontology's export, and the row values it keeps out of the
committed files. No docker, az or model runs here."""

import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools" / "autoontology"
spec = importlib.util.spec_from_file_location("ao_harvest", TOOLS / "harvest.py")
harvest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harvest)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "shop.sqlite"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE PARTY (ID INTEGER PRIMARY KEY, NM VARCHAR(20));
        CREATE TABLE SALE (PARTY_REF INTEGER, AMT NUMERIC(8,2));
        INSERT INTO PARTY VALUES (1, 'Alpha Feed'), (2, 'Bravo'), (3, 'Cy'), (4, NULL);
        INSERT INTO SALE VALUES (1, 12.5), (1, 12.5), (2, 2500.0), (9, NULL), (NULL, 3.0);
    """)
    con.commit()
    con.close()
    con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    yield con
    con.close()


def digest(values) -> str:
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def test_the_evidence_of_a_join_is_measured_over_distinct_non_null_values(db):
    m = harvest.measure(db, ("SALE", "PARTY_REF"), ("PARTY", "ID"))
    assert m == {"source_table": "SALE", "source_column": "PARTY_REF", "target_table": "PARTY", "target_column": "ID",
                 "containment": 2 / 3, "joined_rows": 3, "source_distinct": 3, "target_distinct": 4,
                 "source_values_sha256": digest([1, 2, 9]), "target_values_sha256": digest([1, 2, 3, 4])}


def test_the_joins_are_the_semantic_foreign_keys_of_the_export_by_table_and_column():
    export = {
        "data_layer": {"databases": [{"schemas": [{"name": "main", "tables": [
            {"id": "t1", "name": "SALE", "columns": [{"id": "c1", "name": "PARTY_REF"}, {"id": "c2", "name": "AMT"}]},
            {"id": "t2", "name": "PARTY", "columns": [{"id": "c3", "name": "ID"}]}]}]}]},
        "semantic_layer": {
            "terms": [{"columns_attributes": [{"id": "a1", "column_id": "c3"}, {"id": "a2", "column_id": "c2"}]}],
            "semantic_fks": [{"column_id": "c1", "column_attribute_id": "a1"},
                             {"column_id": "c2", "column_attribute_id": "a2"},  # a column to itself: not a join
                             {"column_id": "c9", "column_attribute_id": "a1"}]}}  # no such column
    assert harvest.joins(export) == [(("SALE", "PARTY_REF"), ("PARTY", "ID"))]


def test_row_values_of_4_or_more_characters_leave_the_text_and_names_stay(db):
    values = harvest.row_values(db)
    assert {"Alpha Feed", "Bravo", "12.5", "12.50", "2500"} <= values  # NUMERIC keeps 2500.0 and 3.0 as integers
    assert not values & {"Cy", "12", "3", "3.00", "PARTY", "NM"}
    doc = {"description": "Names such as Alpha Feed, ALPHA FEED or Bravo-x; Bravos stay; 12.5 and 12.50 too",
           "terms": [{"name": "Party", "synonyms": ["Bravo"]}], "PARTY": "the PARTY table"}
    clean, n = harvest.scrub(doc, values)
    assert clean == {"description": "Names such as [value], [value] or [value]-x; Bravos stay; [value] and [value] too",
                     "terms": [{"name": "Party", "synonyms": ["[value]"]}], "PARTY": "the PARTY table"}
    assert n == 6
