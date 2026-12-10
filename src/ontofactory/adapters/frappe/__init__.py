"""The Frappe adapter: DocType metadata, custom fields, hooks.py doc_events and controllers, as the neutral ontology.

An Entity is a DocType, keyed by its name; an Event is a doc_events entry. reader.py reads the files and never imports
app code; this module writes what it reads through ontology.build.Emit, gives the check rules what only Frappe
states (DocPerm rows, permission hooks, after_install, patches.txt), and holds the words agents read for a Frappe app.
It also migrates a version 1 ontology, which only this adapter wrote.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from ... import pyast
from ...ontology.build import Emit, source
from .. import Adapter
from . import reader

# frappe.model.default_fields, child-table fields and Document attributes. Attribute access on these is not field
# access, so it is never proposed as readsField / writesField.
DOCUMENT_ATTRS = frozenset({
    "doctype", "name", "owner", "creation", "modified", "modified_by", "docstatus", "idx",
    "parent", "parentfield", "parenttype", "flags", "meta",
})
# DocField flag -> the neutral Field flag (ontology/build.py FIELD_FLAGS)
FLAGS = {"no_copy": "copy_off", "allow_on_submit": "edit_after_lock", "reqd": "required", "read_only": "read_only",
         "permlevel": "access_level", "set_only_once": "set_once", "fetch_from": "derived_from", "default": "default",
         "unique": "unique"}
PERMISSION_HOOKS = ("has_permission", "permission_query_conditions")
FIELDTYPES = {"Currency": "money", "Percent": "percent", "Link": "reference", "Dynamic Link": "reference",
            "Table": "children", "Table MultiSelect": "children", "Autocomplete": "enum", "Date": "temporal",
            "Datetime": "temporal", "Time": "temporal", "Check": "boolean", "Int": "number", "Float": "number",
            "Duration": "number", "Rating": "number", "Barcode": "identifier", "Attach": "other",
            "Attach Image": "other", "JSON": "other", "Signature": "other", "Geolocation": "other"}
DECLARED_PII = {"Email": "email_address", "Phone": "phone_number", "IBAN": "banking"}  # Data fields' options


def semtype(fieldname: str, fieldtype: str, options: str) -> tuple[str, str]:
    """(semtype, target) of a DocField. A Link names its target DocType in options, and so does a Table; a Dynamic
    Link names a field, so it has no target. The build and the version 1 migration both call this."""
    if fieldname == "naming_series":
        return "identifier", ""
    if fieldtype == "Select":
        return ("status" if fieldname in ("status", "workflow_state") else "enum"), ""
    kind = FIELDTYPES.get(fieldtype, "text")
    target = (options or "").strip() if fieldtype in ("Link", *reader.TABLE_FIELDTYPES) else ""
    return kind, target


def declared_pii(fieldtype: str, options: str) -> str:
    """The personal data a DocField declares: a Data field with options Email, Phone or IBAN, or a Password."""
    if fieldtype == "Password":
        return "credential"
    return DECLARED_PII.get((options or "").strip(), "") if fieldtype == "Data" else ""


class Frappe(Adapter):
    def qualification_backend(self):
        from . import qualification

        return qualification

    name = "frappe"
    VERSION = 1
    owns = {"doctype_sources": [], "modules": []}  # dirs with */doctype/<name>/<name>.json; Frappe modules to keep
    path_keys = ("doctype_sources",)
    words = {
        "Entity": "DocType", "Entities": "DocTypes", "Event": "DocEvent", "entities_key": "doctypes",
        "lockable": "submittable", "child": "child table", "implements_note": "controller of",
        "copy_off": "no_copy", "edit_after_lock": "allow_on_submit", "copy_ops": "Duplicate and Amend",
        "copy_intent": "\\bduplicat\n\\bamend", "access_level": "permlevel",
        "reach": "calls, DocEvent dispatch, after_install or patches.txt", "pseudo_roles": "All\nGuest",
        "entities_word": "DocTypes", "entity_word": "DocType", "metadata_files": "DocType JSON files, hooks.py",
        "framework_imports": "frappe or erpnext", "framework": "Frappe", "framework_names": "Frappe or ERPNext",
        "guard_forms": "a framework or repository function as a dotted path (`frappe.get_roles`, "
                       "`larkspur.stock.glue.check_adjustment`), a DocType (`Stock Entry`), a DocType event as "
                       "DocType.event (`Stock Entry.before_submit`), or a field as DocType.fieldname "
                       "(`Sales Order.additional_discount_percentage`)",
        "glue_forms": "hook handler, controller method or whitelisted method",
        "boundaries": "hook wiring in hooks.py, document fields and their values, database reads, the session user's "
                      "roles, permission checks, docstatus changes, validation errors that block a save or submit",
        "boundary_kinds": "hook wiring, document fields, roles, permissions, database reads, submit and cancel",
        "test_site": "a Frappe test site",
        "copy_rule": "R-COPY: a new field on a submittable DocType leaves no_copy or allow_on_submit unset, or "
                     "intent.md does not say what Duplicate and Amend do with it.",
        "worked_example": Path(__file__).with_name("worked_example.md").read_text(encoding="utf-8").removesuffix("\n"),
    }
    idioms = pyast.Idioms(read_calls=frozenset({"get"}), write_calls=frozenset({"set", "db_set", "append"}))
    ignored_attrs = DOCUMENT_ATTRS
    framework = ("frappe", "erpnext")
    ignored_calls = frozenset({"frappe._", "frappe.throw", "frappe._dict"})
    access_calls = frozenset({"get_roles", "has_role", "only_for"})

    # ---------------------------------------------------------------- the build
    def read(self, emit: Emit, settings: dict[str, list[str]], root: Path) -> None:
        """A directory source is scanned for <module>/doctype/<name>/<name>.json and fixtures/custom_field.json, and
        its hooks.py doc_events are read. The .py files under each code path add the custom fields of their literal
        create_custom_fields calls. A .json source loads that DocType only."""
        sources = [source(entry, root) for entry in settings["doctype_sources"]]
        metas = self.doctypes(emit, sources, settings["modules"])
        self.custom_fields(emit, sources)
        for meta in metas:  # Frappe convention: <module>/doctype/<snake>/<snake>.py defines class <PascalName>
            py = reader.controller_file(meta)
            if py is not None:
                src = meta["source"]
                emit.implements(f"{src.module(py)}.{reader.controller_class(meta['name'])}", meta["name"],
                                prov={"source": "frappe.convention", "ref": src.ref(py)}, path=py)
        self.hooks(emit, sources)

    def doctypes(self, emit: Emit, sources: list, modules: list[str]) -> list[dict]:
        metas: dict[str, dict] = {}
        for src in sources:
            if not src.path.exists():
                emit.warn(f"doctype source {src.path.as_posix()} does not exist")
            for path in reader.doctype_files(src.path):
                try:
                    meta = reader.read_doctype(path)
                except (ValueError, UnicodeDecodeError) as exc:
                    emit.warn(f"{src.ref(path)}: unreadable DocType JSON ({exc})")
                    continue
                if meta is None or not reader.module_matches(meta["module"], modules):
                    continue
                if meta["name"] in metas:
                    emit.warn(f"{src.ref(path)}: DocType {meta['name']!r} seen before; kept the first")
                    continue
                metas[meta["name"]] = meta | {"source": src, "ref": src.ref(path)}
        for meta in metas.values():  # every loaded DocType exists before links and children need targets
            emit.entity(meta["name"], prov={"source": "frappe.doctype", "ref": meta["ref"]}, label=meta["name"],
                        module=meta["module"], child=meta["istable"], lockable=meta["is_submittable"],
                        table=f"tab{meta['name']}")
        for meta in metas.values():
            prov = {"source": "frappe.doctype", "ref": meta["ref"]}
            for field in meta["fields"]:
                self.field(emit, field, prov)
            for perm in meta["permissions"]:
                for rel in reader.doc_access(perm):
                    emit.role(perm["role"], prov=prov)
                    emit.grant(perm["role"], rel, meta["name"], prov={**prov, "ref": f"{meta['ref']}#permissions"})
        return list(metas.values())

    def custom_fields(self, emit: Emit, sources: list) -> None:
        """Custom fields from each source's fixtures/custom_field.json and from the literal create_custom_fields
        calls in the .py files under each code path (an app's after_install and patches make them in code)."""
        for src in sources:
            for path in reader.custom_field_files(src.path):
                prov = {"source": "frappe.custom_field", "ref": src.ref(path)}
                try:
                    fields = reader.read_custom_fields(path)
                except (ValueError, UnicodeDecodeError) as exc:
                    emit.warn(f"{src.ref(path)}: unreadable custom_field fixture ({exc})")
                    continue
                for field in fields:
                    emit.stub(field["doctype"], prov=prov)
                    self.field(emit, field, prov, custom=True)
        for src in emit.code_paths:
            for path in [src.path] if src.path.is_file() else pyast.python_files(src.path):
                try:
                    found = reader.read_custom_field_calls(path)
                except (SyntaxError, ValueError, RecursionError) as exc:
                    emit.warn(f"{src.ref(path)}: cannot parse ({exc})")
                    continue
                for warning in found["warnings"]:
                    emit.warn(f"{src.ref(path)}: {warning}")
                for field in found["fields"]:
                    prov = {"source": "frappe.create_custom_fields", "ref": f"{src.ref(path)}:{field['line']}"}
                    emit.stub(field["doctype"], prov=prov)
                    self.field(emit, field, prov, custom=True)

    def field(self, emit: Emit, field: dict, prov: dict, custom: bool = False) -> None:
        here = {**prov, "ref": f"{prov['ref']}#{field['fieldname']}"}
        kind, target = semtype(field["fieldname"], field["fieldtype"], field["options"])
        emit.field(field["doctype"], field["fieldname"], prov=here, fieldtype=field["fieldtype"], semtype=kind,
                   label=field["label"], options=field["options"], target=target, custom=custom,
                   pii=declared_pii(field["fieldtype"], field["options"]),
                   **{FLAGS[k]: field[k] for k in reader.FIELD_FLAGS if k in field})
        if kind == "children" and target:
            emit.child(field["doctype"], target, prov=here)

    def hooks(self, emit: Emit, sources: list) -> None:
        """doc_events: an event on a DocType the metadata does not hold is dropped; a handler's first parameter is
        the document, so field flow starts there."""
        for src in sources:
            path = src.path / "hooks.py"
            if not src.path.is_dir() or not path.is_file():
                continue
            try:
                data = reader.read_hooks(path)
            except (SyntaxError, ValueError) as exc:
                emit.warn(f"{src.ref(path)}: cannot parse ({exc})")
                continue
            for warning in data["warnings"]:
                emit.warn(f"{src.ref(path)}: {warning}")
            for doctype, event, handler in data["doc_events"]:
                prov = {"source": "frappe.hooks", "ref": f"{src.ref(path)}#doc_events"}
                if doctype != "*" and f"Entity:{doctype}" not in emit.onto.nodes:
                    reason = f"DocType {doctype!r} is not in the loaded metadata"
                    emit.drop(f"Event:{doctype}.{event}", "on", f"Entity:{doctype}", reason, prov)
                    emit.drop(f"Symbol:{handler}", "handles", f"Event:{doctype}.{event}", reason, prov)
                    continue
                fn = emit.event(doctype, event, handler, prov=prov)
                if fn is not None and doctype != "*" and fn.params:
                    emit.seed(fn, emit.code.facts(fn.module)[1], {fn.params[0]: doctype})

    # ---------------------------------------------------------------- the check rules
    def mentions(self, path: Path, onto) -> set[str]:
        """The DocTypes a test module names as strings: frappe.get_doc({"doctype": "Sales Order"}) and the like."""
        return {f"Entity:{s}" for s in pyast.string_constants(path) if f"Entity:{s}" in onto.nodes}

    def reach_roots(self, change) -> set[str]:
        """The after_install hooks and the execute of each patches.txt module: the test site runs them when it
        installs and migrates the app."""
        found: set[str] = set()
        for root, _ in change.packages:
            folder = change.tree.joinpath(*root)
            found |= set(_paths(reader.read_hook(folder / "hooks.py", "after_install")))
            found |= {f"{module}.execute" for module in _patches(folder / "patches.txt")}
        return found

    def changed_fields(self, change) -> set[tuple[str, str]]:
        """Fields from DocType JSON and custom_field fixtures under doctype_sources and from literal
        create_custom_fields calls under code_paths, that the change adds or alters."""
        now, before = self._fields(change, change.tree), self._fields(change, change.old)
        return {key for key, field in now.items() if before.get(key) != field}

    def _fields(self, change, tree: Path) -> dict[tuple[str, str], dict]:
        found: dict[tuple[str, str], dict] = {}
        for _, path in change.files:
            file = tree / path
            if not file.is_file():
                continue
            try:
                if change.under(path, "doctype_sources") and _doctype_json(path):
                    rows = (reader.read_doctype(file) or {}).get("fields", [])
                elif change.under(path, "doctype_sources") and \
                        PurePosixPath(path).parts[-2:] == ("fixtures", "custom_field.json"):
                    rows = reader.read_custom_fields(file)
                elif change.under(path, "code_paths") and path.endswith(".py"):
                    rows = reader.read_custom_field_calls(file)["fields"]
                else:
                    continue
            except (ValueError, SyntaxError, RecursionError):  # the ontology build reports what does not read
                continue
            found |= {(f["doctype"], f["fieldname"]): {k: v for k, v in f.items() if k != "line"} for f in rows}
        return found

    def access_changes(self, change) -> tuple[list[str], list[str], set[str]]:
        """Changed DocPerm rows; changed has_permission and permission_query_conditions hooks; the functions those
        hooks name in the head's hooks.py."""
        declared = [f"{path}: its DocPerm rows changed" for _, path in change.files
                    if change.under(path, "doctype_sources") and _doctype_json(path)
                    and _perms(change.old / path) != _perms(change.tree / path)]
        hooks = [f"{path}: {name} changed" for _, path in change.files if PurePosixPath(path).name == "hooks.py"
                 for name in PERMISSION_HOOKS
                 if reader.read_hook(change.old / path, name) != reader.read_hook(change.tree / path, name)]
        hooked = {p for root, _ in change.packages for name in PERMISSION_HOOKS
                  for p in _paths(reader.read_hook(change.tree.joinpath(*root) / "hooks.py", name))}
        return declared, hooks, hooked

    # ---------------------------------------------------------------- version 1 files
    def migrate(self, data: dict) -> dict | None:
        """A version 1 ontology, which only the Frappe code wrote, as version 2: DocType and DocEvent ids, classes and
        props renamed, and semtype, target, table and declared pii computed as the build computes them. Records,
        provenance and report texts stay as they are."""
        if data.get("version", 1) != 1:
            return None
        nodes = [{**n, "id": _id(n["id"]), **({"cls": CLASSES.get(n["cls"], n["cls"])} if n.get("cls") else {}),
                  "props": _props(n["id"], dict(n.get("props") or {}))} for n in data.get("nodes", [])]
        edges = [{**e, "src": _id(e["src"]), "dst": _id(e["dst"])} for e in data.get("edges", [])]
        report = data.get("report") or {}
        return {"version": 2, "meta": {"adapters": {self.name: self.VERSION}},
                "report": {"dropped": [{**d, "src": _id(d["src"]), "dst": _id(d["dst"])}
                                       for d in report.get("dropped", [])],
                           "warnings": list(report.get("warnings", []))},
                "nodes": nodes, "edges": edges}


CLASSES = {"DocType": "Entity", "DocEvent": "Event"}  # version 1 class -> version 2
RENAMED = {"doctype": "entity", "istable": "child", "is_submittable": "lockable", **FLAGS}


def _id(nid: str) -> str:
    cls, sep, key = nid.partition(":")
    return f"{CLASSES[cls]}:{key}" if sep and cls in CLASSES else nid


def _props(nid: str, props: dict) -> dict:
    cls, _, key = nid.partition(":")
    if cls not in ("DocType", "DocEvent", "Field"):
        return props
    out = {RENAMED.get(k, k): v for k, v in props.items()}
    if cls == "DocType" and not out.get("stub"):
        out["table"] = f"tab{key}"
    elif cls == "Field":
        kind, target = semtype(out.get("fieldname") or "", out.get("fieldtype") or "", out.get("options") or "")
        out |= {"semtype": kind} | ({"target": target} if target else {})
        if pii := declared_pii(out.get("fieldtype") or "", out.get("options") or ""):
            out |= {"pii": pii, "pii_from": "declared"}
    return out


def _doctype_json(path: str) -> bool:
    """<module>/doctype/<name>/<name>.json, where Frappe keeps a DocType's metadata."""
    parts = PurePosixPath(path).parts
    return len(parts) >= 3 and parts[-3] == "doctype" and parts[-1] == f"{parts[-2]}.json"


def _paths(value: object) -> list[str]:
    """The dotted paths in a hooks.py value: a string, or the strings in a list, a tuple or a dict's values."""
    if isinstance(value, str):
        return [value]
    values = value.values() if isinstance(value, dict) else value if isinstance(value, (list, tuple)) else ()
    return [p for v in values for p in _paths(v)]


def _patches(path: Path) -> list[str]:
    """The modules patches.txt lists; section headers, comments and inline `execute:` lines are left out."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return []
    return [line.split()[0] for line in lines if line.strip() and not line.lstrip().startswith(("#", "[", "execute:"))]


def _perms(path: Path) -> list:
    """The DocPerm rows of a DocType JSON; none when the file is missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return (data.get("permissions") or []) if isinstance(data, dict) else []


ADAPTER = Frappe()
