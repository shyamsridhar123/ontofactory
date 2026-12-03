"""Read Frappe metadata: DocType JSON, custom fields, hooks.py doc_events, controller naming.

Readers return plain dicts and never import app code. The adapter (this package) writes them into the ontology.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable
from pathlib import Path

# frappe.model.display_fieldtypes: layout-only field types that hold no value.
DISPLAY_FIELDTYPES = frozenset({
    "Section Break", "Column Break", "Tab Break", "HTML", "Button", "Image", "Fold", "Heading",
})
TABLE_FIELDTYPES = frozenset({"Table", "Table MultiSelect"})
# Field properties that decide copy (Duplicate, Amend), edit after submit, field-level access and derived values.
# A field keeps each one its definition states, an explicit 0 included, and no other.
FIELD_FLAGS = ("no_copy", "allow_on_submit", "reqd", "read_only", "permlevel", "set_only_once", "fetch_from",
               "default", "unique")


def scrub(name: str) -> str:
    """frappe.scrub: 'Sales Order' -> 'sales_order' (DocType folder and controller file name)."""
    return name.replace(" ", "_").replace("-", "_").lower()


def controller_class(doctype: str) -> str:
    """Frappe controller class name: 'Sales Order' -> 'SalesOrder'."""
    return doctype.replace(" ", "").replace("-", "")


def module_matches(module: str, modules: Iterable[str] | None) -> bool:
    """True when no filter is given or the Frappe module is in it (case and space/underscore folded)."""
    wanted = {scrub(m) for m in modules or ()}
    return not wanted or scrub(module) in wanted


def doctype_files(source: Path) -> list[Path]:
    """A .json path as given, or every <name>/<name>.json under a doctype/ folder of a directory."""
    if source.is_file():
        return [source]
    return sorted(p for p in source.rglob("doctype/*/*.json")
                  if p.stem == p.parent.name and "__pycache__" not in p.parts)


def _field(raw: dict, doctype: str) -> dict:
    return {
        "doctype": doctype,
        "fieldname": raw["fieldname"],
        "label": raw.get("label") or "",
        "fieldtype": raw.get("fieldtype") or "",
        "options": raw.get("options") or "",
        **{k: raw[k] for k in FIELD_FLAGS if k in raw and (raw[k] is None or isinstance(raw[k], (str, int, float)))},
    }


def _is_value_field(raw: dict) -> bool:
    return bool(raw.get("fieldname")) and raw.get("fieldtype") not in DISPLAY_FIELDTYPES


def read_doctype(path: Path) -> dict | None:
    """{name, module, istable, is_submittable, fields, permissions, path}, or None for non-DocType JSON.

    Layout fields (Section Break, Column Break, ...) are left out; permissions keep only rows with a role.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("doctype") != "DocType" or not data.get("name"):
        return None
    name = data["name"]
    return {
        "name": name,
        "module": data.get("module") or "",
        "istable": bool(data.get("istable")),
        "is_submittable": bool(data.get("is_submittable")),
        "fields": [_field(f, name) for f in data.get("fields") or [] if _is_value_field(f)],
        "permissions": [p for p in data.get("permissions") or [] if p.get("role")],
        "path": Path(path),
    }


def doc_access(permission: dict) -> list[str]:
    """Ontology relations a DocPerm row grants. Rows with permlevel > 0 only cover fields at that level."""
    if int(permission.get("permlevel") or 0) != 0:
        return []
    grants = (("read", "canRead"), ("write", "canWrite"), ("submit", "canSubmit"))
    return [rel for flag, rel in grants if permission.get(flag)]


def read_custom_fields(path: Path) -> list[dict]:
    """Rows of a custom_field.json fixture as field dicts; 'doctype' is the target DocType (`dt`)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data if isinstance(data, list) else []
    return [_field(r, r["dt"]) for r in rows if isinstance(r, dict) and r.get("dt") and _is_value_field(r)]


def custom_field_files(source: Path) -> list[Path]:
    if source.is_file():
        return []
    return sorted(p for p in source.rglob("fixtures/custom_field.json") if "__pycache__" not in p.parts)


def read_custom_field_calls(path: Path) -> dict:
    """{"fields": [...], "warnings": [...]} from the create_custom_fields({...}) calls in a .py file, read with ast.

    The first argument (or custom_fields=) must be a dict literal whose keys are a DocType or a tuple of them and
    whose values are a field dict or a list of them, all literals; an entry or a call that is not is skipped with a
    warning. Each field dict carries `line`, the line of its call, and the fieldtype create_custom_field defaults to
    (Data). Raises SyntaxError or ValueError when the file does not parse.
    """
    data = Path(path).read_bytes()
    if b"create_custom_fields" not in data:
        return {"fields": [], "warnings": []}
    calls = sorted((n for n in ast.walk(ast.parse(data)) if isinstance(n, ast.Call)
                    and getattr(n.func, "id", getattr(n.func, "attr", None)) == "create_custom_fields"),
                   key=lambda n: (n.lineno, n.col_offset))
    fields: list[dict] = []
    warnings: list[str] = []
    for call in calls:
        arg = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "custom_fields"), None)
        if not isinstance(arg, ast.Dict):
            warnings.append(f"line {call.lineno}: create_custom_fields argument is not a dict literal; skipped")
            continue
        for key, value in zip(arg.keys, arg.values):
            doctypes = _strings(_literal(key)) if key else []
            rows = _literal(value)
            rows = [rows] if isinstance(rows, dict) else rows if isinstance(rows, (list, tuple)) else None
            if not doctypes or rows is None:
                shown = ast.unparse(key) if key else f"**{ast.unparse(value)}"
                warnings.append(f"line {(key or value).lineno}: create_custom_fields entry {shown} is not a literal; "
                                "skipped")
                continue
            fields += [_field({**row, "fieldtype": row.get("fieldtype") or "Data"}, doctype) | {"line": call.lineno}
                       for doctype in doctypes for row in rows if _usable(row)]
    return {"fields": fields, "warnings": warnings}


def _usable(row: object) -> bool:
    """A value field whose name, label, type and options are text, as DocType JSON gives them."""
    return isinstance(row, dict) and _is_value_field(row) and all(
        isinstance(row.get(k), (str, type(None))) for k in ("fieldname", "label", "fieldtype", "options"))


def read_hooks(path: Path) -> dict:
    """{"doc_events": [(doctype, event, handler), ...], "warnings": [...]} from an app's hooks.py.

    doc_events is read with ast.literal_eval on its assignment. If the whole dict is not a literal
    (ERPNext uses `tuple(period_closing_doctypes)` as a key), each entry is evaluated on its own and
    the entries that are not literals are skipped with a warning. Keys may be a DocType name, "*",
    or a tuple of names; handler values may be a dotted path or a list of them.
    """
    path = Path(path)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    warnings: list[str] = []
    entries = _doc_event_entries(_assignment(tree, "doc_events"), warnings)
    return {"doc_events": _flatten(entries, warnings), "warnings": warnings}


def read_hook(path: Path, name: str) -> object:
    """The literal value hooks.py assigns to `name` (after_install, has_permission, ...); None when the file is
    missing or does not parse, or the value is no literal."""
    try:
        tree = ast.parse(Path(path).read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError):
        return None
    value = _assignment(tree, name)
    return None if value is None else _literal(value)


def _assignment(tree: ast.Module, name: str) -> ast.expr | None:
    """The value of the last top-level `name = ...`, the one in force at import time."""
    value = None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            value = node.value
    return value


def _literal(node: ast.expr) -> object:
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, RecursionError):
        return None


def _doc_event_entries(node: ast.expr | None, warnings: list[str]) -> list[tuple[object, object]]:
    if node is None:
        return []
    whole = _literal(node)
    if isinstance(whole, dict):
        return list(whole.items())
    if not isinstance(node, ast.Dict):
        warnings.append(f"line {node.lineno}: doc_events is not a dict literal; skipped")
        return []
    entries = []
    for key, value in zip(node.keys, node.values):
        if key is None:
            warnings.append(f"line {value.lineno}: doc_events ** entry skipped")
            continue
        k, v = _literal(key), _literal(value)
        if k is None or v is None:
            warnings.append(f"line {key.lineno}: doc_events key {ast.unparse(key)} is not a literal; skipped")
            continue
        entries.append((k, v))
    return entries


def _flatten(entries: list[tuple[object, object]], warnings: list[str]) -> list[tuple[str, str, str]]:
    events = set()
    for key, by_event in entries:
        doctypes = _strings(key)
        if not doctypes or not isinstance(by_event, dict):
            warnings.append(f"doc_events entry {key!r} has an unexpected shape; skipped")
            continue
        for event, handlers in by_event.items():
            events.update((d, str(event), h) for d in doctypes for h in _strings(handlers))
    return sorted(events)


def _strings(value: object) -> list[str]:
    """A string, or the strings of a tuple/list (doc_events keys and handler values take both forms)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (tuple, list)):
        return [v for v in value if isinstance(v, str)]
    return []


def controller_file(meta: dict) -> Path | None:
    """<module>/doctype/<snake>/<snake>.py beside the DocType JSON, when the JSON sits in its
    conventional <snake>/<snake>.json place and the .py exists."""
    path, snake = meta["path"], scrub(meta["name"])
    py = path.with_suffix(".py")
    return py if path.stem == snake == path.parent.name and py.is_file() else None
