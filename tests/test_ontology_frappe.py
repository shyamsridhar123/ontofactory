"""Frappe metadata readers against the fixture app: DocType JSON, custom fields, hooks.py doc_events."""

from pathlib import Path

from ontofactory.ontology import frappe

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
