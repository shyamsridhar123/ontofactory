"""Read Frappe metadata: DocType JSON, custom_field fixtures, hooks.py doc_events, controller naming.

Readers return plain dicts and never import app code. build.py turns them into ontology nodes.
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


def read_hooks(path: Path) -> dict:
    """{"doc_events": [(doctype, event, handler), ...], "warnings": [...]} from an app's hooks.py.

    doc_events is read with ast.literal_eval on its assignment. If the whole dict is not a literal
    (ERPNext uses `tuple(period_closing_doctypes)` as a key), each entry is evaluated on its own and
    the entries that are not literals are skipped with a warning. Keys may be a DocType name, "*",
    or a tuple of names; handler values may be a dotted path or a list of them.
    """
    path = Path(path)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    value = None  # the last top-level `doc_events = ...` wins, as at import time
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "doc_events" for t in targets):
            value = node.value
    warnings: list[str] = []
    entries = _doc_event_entries(value, warnings)
    return {"doc_events": _flatten(entries, warnings), "warnings": warnings}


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
