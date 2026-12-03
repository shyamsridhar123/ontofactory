"""The Frappe adapter: its metadata readers against the fixture app (DocType JSON, custom fields, hooks.py doc_events),
the semantic type of each fieldtype, declared personal data and its display words."""

import json
from pathlib import Path

import pytest

from ontofactory.adapters.frappe import ADAPTER, declared_pii, semtype
from ontofactory.adapters.frappe import reader as frappe

APP = Path(__file__).parent / "fixtures" / "frappe_app"
FIELD_ORDER = APP / "field_sales" / "doctype" / "field_order" / "field_order.json"


def test_naming_conventions_match_frappe():
    assert frappe.scrub("Sales Order") == "sales_order"
    assert frappe.scrub("Sales-Order Item") == "sales_order_item"
    assert frappe.controller_class("Sales Order Item") == "SalesOrderItem"
    assert frappe.controller_class("Item-Price") == "ItemPrice"


def test_module_filter_folds_case_and_spaces():
    assert frappe.module_matches("Field Sales", None)
    assert frappe.module_matches("Field Sales", ["field_sales"])
    assert frappe.module_matches("Field Sales", ["FIELD SALES", "Stock"])
    assert not frappe.module_matches("Field Stock", ["Field Sales"])


def test_doctype_files_follow_the_folder_convention():
    assert [p.name for p in frappe.doctype_files(APP)] == ["field_order.json", "field_order_item.json"]
    assert frappe.doctype_files(FIELD_ORDER) == [FIELD_ORDER]


def test_read_doctype_keeps_value_fields_and_role_rows():
    meta = frappe.read_doctype(FIELD_ORDER)
    assert (meta["name"], meta["module"], meta["is_submittable"], meta["istable"]) == \
        ("Field Order", "Field Sales", True, False)
    assert [f["fieldname"] for f in meta["fields"]] == [
        "customer", "order_date", "items", "discount_percent", "approved_by", "grand_total",
        "party_type", "party", "amended_from",
    ]
    by_name = {f["fieldname"]: f for f in meta["fields"]}
    assert (by_name["items"]["fieldtype"], by_name["items"]["options"]) == ("Table", "Field Order Item")
    assert by_name["discount_percent"] == {"doctype": "Field Order", "fieldname": "discount_percent",
                                           "label": "Discount Percent", "fieldtype": "Percent", "options": ""}
    assert [p["role"] for p in meta["permissions"]] == [
        "Field Sales User", "Field Sales Manager", "Field Sales Manager", "Auditor", "Guest"]


def test_doc_access_uses_document_level_rows_only():
    rows = frappe.read_doctype(FIELD_ORDER)["permissions"]
    assert [frappe.doc_access(p) for p in rows] == [
        ["canRead", "canWrite"],
        ["canRead", "canWrite", "canSubmit"],
        [],  # permlevel 1 covers fields at that level, not the document
        ["canRead"],
        [],  # select only
    ]


def test_read_doctype_returns_none_for_other_json(tmp_path):
    path = tmp_path / "report.json"
    path.write_text('{"doctype": "Report", "name": "Sales Analytics"}', encoding="utf-8")
    assert frappe.read_doctype(path) is None


FLAGS = {"no_copy": 1, "allow_on_submit": 0, "reqd": 1, "read_only": 0, "permlevel": 1, "set_only_once": 1,
         "fetch_from": "customer.customer_name", "default": "Today", "unique": 0}


def test_field_flags_are_kept_exactly_as_the_json_states_them(tmp_path):
    """R-COPY asks whether a field sets no_copy and allow_on_submit explicitly, so an explicit 0 stays and a flag
    the JSON leaves out stays out (gates/MISSION.md, phase 2)."""
    path = tmp_path / "x.json"
    path.write_text(json.dumps({"doctype": "DocType", "name": "X", "fields": [
        {"fieldname": "a", "fieldtype": "Data", "hidden": 1, "in_list_view": 1, **FLAGS},
        {"fieldname": "b", "fieldtype": "Data"}]}), encoding="utf-8")
    a, b = frappe.read_doctype(path)["fields"]
    assert a == {"doctype": "X", "fieldname": "a", "label": "", "fieldtype": "Data", "options": "", **FLAGS}
    assert b == {"doctype": "X", "fieldname": "b", "label": "", "fieldtype": "Data", "options": ""}
    by_name = {f["fieldname"]: f for f in frappe.read_doctype(FIELD_ORDER)["fields"]}
    assert {k: by_name["approved_by"][k] for k in frappe.FIELD_FLAGS if k in by_name["approved_by"]} == {
        "permlevel": 1, "read_only": 1, "no_copy": 1, "allow_on_submit": 1}
    assert by_name["grand_total"]["no_copy"] == 0


def test_literal_create_custom_fields_calls_give_fields_and_the_rest_warnings():
    """Larkspur makes its custom fields in after_install code, not in a fixture (gates/MISSION.md, phase 2). A
    key may be a DocType or a tuple of them, a value one field or a list; create_custom_fields' fieldtype is Data."""
    found = frappe.read_custom_field_calls(APP / "install.py")
    assert [(f["doctype"], f["fieldname"], f["fieldtype"], f["line"]) for f in found["fields"]] == [
        ("Field Order", "order_source", "Select", 7), ("Field Order", "region", "Data", 7),
        ("Customer", "region", "Data", 7)]
    assert found["fields"][0] == {
        "doctype": "Field Order", "fieldname": "order_source", "label": "Order Source", "fieldtype": "Select",
        "options": "\nPhone\nEmail", "no_copy": 1, "allow_on_submit": 0, "reqd": 0, "default": None, "line": 7}
    assert found["fields"][1]["unique"] == 1
    assert found["warnings"] == [
        "line 32: create_custom_fields entry 'Field Order' is not a literal; skipped",
        "line 34: create_custom_fields argument is not a dict literal; skipped"]


def test_custom_field_fixture_rows_skip_layout_fields():
    files = frappe.custom_field_files(APP)
    assert files == [APP / "fixtures" / "custom_field.json"]
    fields = frappe.read_custom_fields(files[0])
    assert [(f["doctype"], f["fieldname"], f["fieldtype"], f["label"]) for f in fields] == [
        ("Field Order", "approval_status", "Select", "Approval Status"),
        ("Customer", "credit_hold", "Check", "Credit Hold"),
    ]


def test_hooks_doc_events_take_strings_lists_tuples_and_wildcards():
    hooks = frappe.read_hooks(APP / "hooks.py")
    assert hooks["doc_events"] == [
        ("*", "on_trash", "frappe_app.handlers.audit_trash"),
        ("Field Order", "on_submit", "frappe_app.handlers.missing_handler"),
        ("Field Order", "on_submit", "frappe_app.handlers.record_submit"),
        ("Field Order", "validate", "frappe_app.handlers.check_discount"),
        ("Field Order Item", "validate", "frappe_app.handlers.check_item"),
        ("Ghost DocType", "on_update", "frappe_app.handlers.record_submit"),
    ]
    assert hooks["warnings"] == ["line 25: doc_events key tuple(period_doctypes) is not a literal; skipped"]


def test_hooks_last_assignment_wins_and_missing_doc_events_is_empty(tmp_path):
    path = tmp_path / "hooks.py"
    path.write_text('app_name = "x"\n', encoding="utf-8")
    assert frappe.read_hooks(path) == {"doc_events": [], "warnings": []}
    path.write_text('doc_events = {"Item": {"validate": ["x.a", "x.b"]}}\n'
                    'doc_events = {"Item": {"on_update": "x.c"}}\n', encoding="utf-8")
    assert frappe.read_hooks(path)["doc_events"] == [("Item", "on_update", "x.c")]


def test_controller_file_by_convention():
    assert frappe.controller_file(frappe.read_doctype(FIELD_ORDER)) == FIELD_ORDER.with_suffix(".py")


@pytest.mark.parametrize(("fieldname", "fieldtype", "options", "want"), [
    ("naming_series", "Select", "SO-.YYYY.-", ("identifier", "")),
    ("grand_total", "Currency", "currency", ("money", "")),
    ("discount", "Percent", "", ("percent", "")),
    ("customer", "Link", "Customer", ("reference", "Customer")),
    ("party", "Dynamic Link", "party_type", ("reference", "")),
    ("items", "Table", "Sales Order Item", ("children", "Sales Order Item")),
    ("taxes", "Table MultiSelect", "Tax Row", ("children", "Tax Row")),
    ("status", "Select", "Draft\nOpen", ("status", "")),
    ("workflow_state", "Select", "", ("status", "")),
    ("delivery_status", "Select", "a\nb", ("enum", "")),
    ("brand", "Autocomplete", "", ("enum", "")),
    ("posting_date", "Date", "", ("temporal", "")), ("modified", "Datetime", "", ("temporal", "")),
    ("start", "Time", "", ("temporal", "")),
    ("is_return", "Check", "", ("boolean", "")),
    ("qty", "Float", "", ("number", "")), ("idx", "Int", "", ("number", "")),
    ("lead_time", "Duration", "", ("number", "")), ("score", "Rating", "", ("number", "")),
    ("barcode", "Barcode", "", ("identifier", "")),
    ("image", "Attach Image", "", ("other", "")), ("file", "Attach", "", ("other", "")),
    ("meta", "JSON", "", ("other", "")), ("sign", "Signature", "", ("other", "")),
    ("location", "Geolocation", "", ("other", "")),
    ("title", "Data", "", ("text", "")), ("notes", "Text Editor", "", ("text", "")),
    ("customer_name", "Read Only", "", ("text", "")),
])
def test_each_fieldtype_maps_to_one_semtype(fieldname, fieldtype, options, want):
    assert semtype(fieldname, fieldtype, options) == want


def test_declared_personal_data_comes_from_data_options_and_the_password_type():
    assert declared_pii("Data", "Email") == "email_address"
    assert declared_pii("Data", "Phone") == "phone_number"
    assert declared_pii("Data", "IBAN") == "banking"
    assert declared_pii("Password", "") == "credential"
    assert declared_pii("Data", "URL") == "" and declared_pii("Link", "Email") == ""


def test_the_frappe_words_are_the_text_agents_read_today():
    words = ADAPTER.words
    assert (words["Entity"], words["Entities"], words["Event"], words["entities_key"]) == (
        "DocType", "DocTypes", "DocEvent", "doctypes")
    assert (words["lockable"], words["child"], words["implements_note"]) == ("submittable", "child table",
                                                                             "controller of")
    assert (words["copy_off"], words["edit_after_lock"], words["copy_ops"], words["access_level"]) == (
        "no_copy", "allow_on_submit", "Duplicate and Amend", "permlevel")
    assert words["reach"] == "calls, DocEvent dispatch, after_install or patches.txt"
    assert words["pseudo_roles"].split("\n") == ["All", "Guest"]
    assert words["copy_intent"].split("\n") == [r"\bduplicat", r"\bamend"]
    assert words["test_site"] == "a Frappe test site" and words["framework_imports"] == "frappe or erpnext"
    assert words["worked_example"].startswith('"""Contracts for EX-9:')
    assert 'guards="frappe.get_roles",' in words["worked_example"]
