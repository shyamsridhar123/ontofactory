"""Build the lifecycle ontology from Frappe metadata, hooks.py, Python source, the code graph and specs.

Status rule (NVIDIA Auto Ontology, docs/DESIGN.md): facts read from DocType metadata are confirmed, and
so are custom fields read from fixtures and from literal create_custom_fields calls in source.
Edges that come from name matching (hooks.py dotted paths, the controller naming convention,
attribute access on a handler's doc, on the rows it loops over and in the helpers it passes them to)
or that the code graph only inferred (graphify INFERRED and AMBIGUOUS) start proposed; a deterministic
check against the source promotes them to confirmed or drops them, and each drop lands in
onto.report["dropped"] with its reason. Spec edges (refinedBy, constrains, guards, verifies) stay
proposed until verification evidence exists: the receipt.json that verify writes next to a spec,
when it was made for the spec as it is now.
Source is read with ontofactory.pyast and never imported.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from ontofactory import pyast
from ontofactory.pdd.intent import parse_intent, spec_dir_hash

from . import frappe
from .schema import GRAPHIFY_STATUS, validate_triple
from .store import Ontology

GOOD = ("confirmed", "certified")
EVIDENCE = ("proved", "checked")
SPEC_PROPOSED = {"status": "proposed", "confidence": 0.5}
RECEIPT_JSON = "receipt.json"  # verify's evidence for one spec (lifecycle runner, `ontofactory receipt`)

# frappe.model.default_fields, child-table fields and Document attributes. Attribute access on these
# is not DocType field access, so it is never proposed as readsField / writesField.
DOCUMENT_ATTRS = frozenset({
    "doctype", "name", "owner", "creation", "modified", "modified_by", "docstatus", "idx",
    "parent", "parentfield", "parenttype", "flags", "meta",
})

# ast_index.CodeGraph vocabulary -> ontology classes and relations.
CODE_CLASSES = {"module": "Module", "class": "Symbol", "function": "Symbol", "method": "Symbol", "external": "Symbol"}
CODE_RELATIONS = {"contains": "defines", "method": "defines", "calls": "calls", "imports": "imports",
                  "imports_from": "imports"}

PathSpec = str | Path | tuple[str | Path, str]


@dataclass(frozen=True)
class Source:
    path: Path  # a directory, or one DocType .json
    root: Path  # the directory `package` names: path itself, or the folder of the .json
    package: str  # dotted package of root, "" for a plain source root
    base: Path  # refs are relative to this: the parent of the outermost package around root

    def module(self, py: Path) -> str:
        parts = list(py.relative_to(self.root).with_suffix("").parts)
        if parts[-1:] == ["__init__"]:
            parts.pop()
        return ".".join([self.package, *parts] if self.package else parts)

    def ref(self, path: Path) -> str:
        return _rel(path, self.base)


def build_ontology(config: object = None, *, root: str | Path | None = None,
                   doctype_sources: Iterable[PathSpec] | None = None, modules: Iterable[str] | None = None,
                   specs_dir: str | Path | None = None, code_paths: Iterable[PathSpec] | None = None,
                   code_graph: object = None) -> Ontology:
    """Metadata + code + specs -> Ontology; the drop report is onto.report. Explicit arguments win.

    `config` is a dict or an object (ontofactory.config.Config) read at the top level and under its
    `ontology` and `pdd` sections: doctype_sources, modules, code_paths, specs_dir, root. Paths are
    relative to `root`. A source or code path is a path or a (path, package) tuple, as in ast_index;
    the package defaults to the dotted __init__.py chain of the directory (e.g. pass
    (".ontofactory/upstream/frappe-core", "frappe.core") for an extracted subpackage).

    A directory source is scanned for <module>/doctype/<name>/<name>.json and
    fixtures/custom_field.json, its hooks.py doc_events are read, and it resolves handler paths for
    its package, like every code path. The .py files under each code path add the custom fields of
    their literal create_custom_fields calls. A .json source loads that DocType only. `code_graph` is an
    ast_index.CodeGraph or an Ontology, merged first; a handler whose Symbol it confirms resolves
    even without source.
    """
    base = Path(root or _setting(config, "root") or ".")
    sources = [_source(e, base) for e in _pick(doctype_sources, config, "doctype_sources")]
    modules = modules if modules is not None else _setting(config, "modules")
    specs = specs_dir if specs_dir is not None else _setting(config, "specs_dir")
    code = [_source(p, base) for p in _pick(code_paths, config, "code_paths")]
    code_roots = [(s.package, s.root) for s in sources if s.path.is_dir()] + [(s.package, s.root) for s in code]

    onto = Ontology()
    if code_graph is not None:
        onto.merge(code_graph if isinstance(code_graph, Ontology) else from_code_graph(code_graph))
    build = _Build(onto, _Code(code_roots))
    build.code_edges()
    metas = build.doctypes(sources, modules)
    build.custom_fields(sources, code)
    build.controllers(metas)
    build.hooks(sources)
    if specs:
        build.specs(_abs(specs, base))
    promote_evidenced(onto)
    onto.report["dropped"].sort(key=lambda d: (d["src"], d["rel"], d["dst"], d["reason"]))
    return onto


def from_code_graph(graph: object) -> Ontology:
    """An ast_index.CodeGraph (nodes {id, kind, file, line}; edges {src, rel, dst, confidence_label})
    as Module and Symbol nodes with defines, calls and imports edges.

    graphify labels map EXTRACTED -> confirmed, INFERRED -> proposed, AMBIGUOUS -> ambiguous. External
    symbols (referenced, not indexed) are proposed. class -> method becomes `Module defines Symbol`
    for the class's module; edges with no allowed triple (inherits, module imports symbol) are left out.
    A node's ref names its file relative to the folder that holds the graph root it lies under, as metadata
    refs do, so one commit's ontology saves to the same bytes in any checkout (replay builds it in a
    temporary one).
    """
    onto = Ontology()
    source = "code_graph." + str(getattr(graph, "backend", "") or "unknown")
    roots = [Path(p) for p in getattr(graph, "paths", None) or []]
    ids: dict[str, str] = {}
    for n in graph.nodes:
        cls = CODE_CLASSES.get(n.get("kind"))
        if cls is None:
            continue
        ids[n["id"]] = f"{cls}:{n['id']}"
        where = f"{_graph_ref(n['file'], roots)}:{n.get('line') or 1}" if n.get("file") else ""
        onto.add_node(ids[n["id"]], label=n["id"], props={"kind": n["kind"]}, prov={"source": source, "ref": where},
                      status="proposed" if n["kind"] == "external" else "confirmed")
    module_of = {e["dst"]: e["src"] for e in graph.edges if e["rel"] == "contains"}
    for e in graph.edges:
        rel = CODE_RELATIONS.get(e["rel"])
        src = module_of.get(e["src"]) if e["rel"] == "method" else e["src"]
        if rel is None or src not in ids or e["dst"] not in ids:
            continue
        a, b = ids[src], ids[e["dst"]]
        if validate_triple(onto.nodes[a]["cls"], rel, onto.nodes[b]["cls"]):
            status = GRAPHIFY_STATUS.get(e.get("confidence_label", ""), "proposed")
            onto.add_edge(a, rel, b, prov={"source": source, "ref": e["rel"]}, status=status,
                          confidence=1.0 if status == "confirmed" else 0.5)
    return onto


def promote_evidenced(onto: Ontology) -> None:
    """Recompute the status of spec-derived records from the evidence in the graph.

    A Contract with an `evidences` edge (confirmed or certified) from a Verification whose
    props.status is proved or checked is confirmed, with its refinedBy and constrains edges; otherwise
    they are proposed. A Requirement is confirmed when it has contracts and all are confirmed. A
    Trusted entry, its guards edge, its test and the verifies edge are confirmed when the test node's
    props.result is "passed". Records not from a spec, and certified or ambiguous ones, are untouched.
    """
    for contract in onto.nodes_of("Contract"):
        ok = any(_proves(onto, e) for e in onto.inn(contract["id"], "evidences"))
        _settle([contract, *onto.inn(contract["id"], "refinedBy"), *onto.out(contract["id"], "constrains")], ok)
    for req in onto.nodes_of("Requirement"):
        contracts = [onto.nodes[e["dst"]] for e in onto.out(req["id"], "refinedBy") if e["dst"] in onto.nodes]
        _settle([req], bool(contracts) and all(c["status"] in GOOD for c in contracts))
    for trusted in onto.nodes_of("Trusted"):
        checks = onto.inn(trusted["id"], "verifies")
        tests = [onto.nodes[e["src"]] for e in checks if e["src"] in onto.nodes]
        ok = any(t["props"].get("result") == "passed" for t in tests)
        _settle([trusted, *onto.out(trusted["id"], "guards"), *checks, *tests], ok)


def record_evidence(onto: Ontology, item: str, clause_results: Iterable = (), trusted_results: Iterable = ()) -> None:
    """Add verification evidence for a work item, then promote_evidenced.

    clause_results: objects with .clause, .status (proved|checked|refuted|error), .method and
    optionally .inputs_checked (pdd ClauseResult). trusted_results: objects with .test and .status
    (passed|failed|missing|not run) (pdd TrustedResult). Clauses with no Contract node are skipped.
    """
    for r in clause_results:
        contract = f"Contract:{item}.{r.clause}"
        if contract not in onto.nodes:
            continue
        ver = f"Verification:{item}.{r.clause}"
        prov = {"source": "pdd.verify", "ref": f"{item}.{r.clause}"}
        onto.add_node(ver, label=f"{r.clause} {r.status} ({r.method})", prov=prov, props={
            "status": r.status, "method": r.method, "inputs_checked": getattr(r, "inputs_checked", 0)})
        onto.add_edge(ver, "evidences", contract, prov=prov)
    for t in trusted_results:
        if f"Test:{t.test}" in onto.nodes:
            onto.add_node(f"Test:{t.test}", props={"result": t.status}, status="proposed")
    promote_evidenced(onto)


def _proves(onto: Ontology, edge: dict) -> bool:
    src = onto.nodes.get(edge["src"])
    return (edge["status"] in GOOD and src is not None and src["cls"] == "Verification"
            and src["props"].get("status") in EVIDENCE)


def _settle(records: Iterable[dict], ok: bool) -> None:
    for rec in records:
        if rec["prov"].get("source", "").startswith("spec") and rec["status"] in ("proposed", "confirmed"):
            rec["status"] = "confirmed" if ok else "proposed"


class _Build:
    def __init__(self, onto: Ontology, code: _Code) -> None:
        self.onto, self.code = onto, code
        self.flowed: set[tuple] = set()  # (function, its typed names) whose field access doc_flow recorded

    def drop(self, src: str, rel: str, dst: str, reason: str, prov: dict) -> None:
        self.onto.report["dropped"].append({"src": src, "rel": rel, "dst": dst, "reason": reason, **prov})

    def warn(self, message: str) -> None:
        self.onto.report["warnings"].append(message)

    # ---------------------------------------------------------------- code graph (checked)
    def code_edges(self) -> None:
        """Confirm-or-drop for code-graph edges the indexer only inferred (graphify INFERRED or
        AMBIGUOUS): confirmed when pyast finds the same fact in source under the code paths."""
        unsure = [e for e in self.onto.edges.values()
                  if e["status"] in ("proposed", "ambiguous") and e["prov"].get("source", "").startswith("code_graph.")]
        for edge in unsure:
            reason = self.code_fact_missing(edge)
            if reason:
                self.onto.remove_edge(edge["src"], edge["rel"], edge["dst"])
                self.drop(edge["src"], edge["rel"], edge["dst"], reason, edge["prov"])
            else:
                edge["status"], edge["confidence"] = "confirmed", 1.0

    def code_fact_missing(self, edge: dict) -> str:
        """Why the source does not show this edge; "" when it does."""
        src, dst = edge["src"].split(":", 1)[1], edge["dst"].split(":", 1)[1]
        if edge["rel"] == "calls":
            fn = self.code.function(src)
            if fn is None:
                return f"no source for {src} under the code paths to confirm the call"
            return "" if any(c.target == dst for c in fn.calls) else f"{src} has no call to {dst} in its source"
        facts, _, reason = self.code.facts(src)
        if facts is None:
            return reason
        if edge["rel"] == "imports":
            found = any(i.module == dst or f"{i.module}.{i.name}" == dst for i in facts.imports)
            return "" if found else f"{src} does not import {dst}"
        if edge["rel"] == "defines":
            found = pyast.resolve_dotted([facts], dst) or any(c.qualname == dst for c in facts.classes)
            return "" if found else f"{src} defines no {dst}"
        return f"no source check for {edge['rel']} edges"

    # ---------------------------------------------------------------- metadata (confirmed)
    def doctypes(self, sources: list[Source], modules: Iterable[str] | None) -> list[dict]:
        metas: dict[str, dict] = {}
        for src in sources:
            if not src.path.exists():
                self.warn(f"doctype source {src.path.as_posix()} does not exist")
            for path in frappe.doctype_files(src.path):
                try:
                    meta = frappe.read_doctype(path)
                except (ValueError, UnicodeDecodeError) as exc:
                    self.warn(f"{src.ref(path)}: unreadable DocType JSON ({exc})")
                    continue
                if meta is None or not frappe.module_matches(meta["module"], modules):
                    continue
                if meta["name"] in metas:
                    self.warn(f"{src.ref(path)}: DocType {meta['name']!r} seen before; kept the first")
                    continue
                metas[meta["name"]] = meta | {"source": src, "ref": src.ref(path)}
        for meta in metas.values():  # every loaded DocType exists before links and children need targets
            self.onto.add_node(f"DocType:{meta['name']}", label=meta["name"],
                               prov={"source": "frappe.doctype", "ref": meta["ref"]},
                               props={"module": meta["module"], "istable": meta["istable"],
                                      "is_submittable": meta["is_submittable"]})
        for meta in metas.values():
            prov = {"source": "frappe.doctype", "ref": meta["ref"]}
            for field in meta["fields"]:
                self.field(field, prov)
            for perm in meta["permissions"]:
                for rel in frappe.doc_access(perm):
                    self.onto.add_node(f"Role:{perm['role']}", label=perm["role"], prov=prov)
                    self.onto.add_edge(f"Role:{perm['role']}", rel, f"DocType:{meta['name']}",
                                       prov={**prov, "ref": f"{meta['ref']}#permissions"})
        return list(metas.values())

    def custom_fields(self, sources: list[Source], code: list[Source]) -> None:
        """Custom fields from each source's fixtures/custom_field.json and from the literal create_custom_fields
        calls in the .py files under each code path (an app's after_install and patches make them in code)."""
        for src in sources:
            for path in frappe.custom_field_files(src.path):
                prov = {"source": "frappe.custom_field", "ref": src.ref(path)}
                try:
                    fields = frappe.read_custom_fields(path)
                except (ValueError, UnicodeDecodeError) as exc:
                    self.warn(f"{src.ref(path)}: unreadable custom_field fixture ({exc})")
                    continue
                for field in fields:
                    self.doctype(field["doctype"], prov)
                    self.field(field, prov, custom=True)
        for src in code:
            for path in [src.path] if src.path.is_file() else pyast.python_files(src.path):
                try:
                    found = frappe.read_custom_field_calls(path)
                except (SyntaxError, ValueError, RecursionError) as exc:
                    self.warn(f"{src.ref(path)}: cannot parse ({exc})")
                    continue
                for warning in found["warnings"]:
                    self.warn(f"{src.ref(path)}: {warning}")
                for field in found["fields"]:
                    prov = {"source": "frappe.create_custom_fields", "ref": f"{src.ref(path)}:{field['line']}"}
                    self.doctype(field["doctype"], prov)
                    self.field(field, prov, custom=True)

    def doctype(self, name: str, prov: dict) -> str:
        """The DocType node id; a stub when metadata for `name` was not loaded (link target, custom field)."""
        dt = f"DocType:{name}"
        if dt not in self.onto.nodes:
            self.onto.add_node(dt, label=name, props={"stub": True}, prov=prov)
        return dt

    def field(self, field: dict, prov: dict, custom: bool = False) -> None:
        fid = f"Field:{field['doctype']}.{field['fieldname']}"
        here = {**prov, "ref": f"{prov['ref']}#{field['fieldname']}"}
        props = {k: field[k] for k in ("doctype", "fieldname", "fieldtype")}
        props |= {"options": field["options"]} if field["options"] else {}
        props |= {"custom": True} if custom else {}
        props |= {k: field[k] for k in frappe.FIELD_FLAGS if k in field}
        self.onto.add_node(fid, label=field["label"] or field["fieldname"], props=props, prov=here)
        self.onto.add_edge(f"DocType:{field['doctype']}", "hasField", fid, prov=here)
        target = field["options"].strip()
        if field["fieldtype"] == "Link" and target:
            self.onto.add_edge(fid, "linksTo", self.doctype(target, here), prov=here)
        elif field["fieldtype"] in frappe.TABLE_FIELDTYPES and target:
            self.onto.add_edge(f"DocType:{field['doctype']}", "hasChild", self.doctype(target, here), prov=here)

    # ---------------------------------------------------------------- name matching (checked)
    def controllers(self, metas: list[dict]) -> None:
        """Frappe convention: <module>/doctype/<snake>/<snake>.py defines class <PascalName>."""
        for meta in metas:
            py = frappe.controller_file(meta)
            if py is None:
                continue
            src: Source = meta["source"]
            module, cls_name = src.module(py), frappe.controller_class(meta["name"])
            sym, dt = f"Symbol:{module}.{cls_name}", f"DocType:{meta['name']}"
            prov = {"source": "frappe.convention", "ref": src.ref(py)}
            facts, reason = self.code.parse(py, module)
            found = next((c for c in facts.classes if c.qualname == f"{module}.{cls_name}"), None) if facts else None
            if found is None:
                self.drop(sym, "implements", dt, reason or f"{py.name} defines no class {cls_name!r}", prov)
                continue
            self.symbol(sym, "class", module, f"{src.ref(py)}:{found.lineno}")
            self.onto.add_edge(sym, "implements", dt, prov=prov)

    def hooks(self, sources: list[Source]) -> None:
        for src in sources:
            path = src.path / "hooks.py"
            if not src.path.is_dir() or not path.is_file():
                continue
            try:
                data = frappe.read_hooks(path)
            except (SyntaxError, ValueError) as exc:
                self.warn(f"{src.ref(path)}: cannot parse ({exc})")
                continue
            for warning in data["warnings"]:
                self.warn(f"{src.ref(path)}: {warning}")
            for doctype, event, handler in data["doc_events"]:
                prov = {"source": "frappe.hooks", "ref": f"{src.ref(path)}#doc_events"}
                self.doc_event(doctype, event, handler, prov)

    def doc_event(self, doctype: str, event: str, handler: str, prov: dict) -> None:
        ev, dt, sym = f"DocEvent:{doctype}.{event}", f"DocType:{doctype}", f"Symbol:{handler}"
        if doctype != "*" and dt not in self.onto.nodes:
            reason = f"DocType {doctype!r} is not in the loaded metadata"
            self.drop(ev, "on", dt, reason, prov)
            self.drop(sym, "handles", ev, reason, prov)
            return
        self.onto.add_node(ev, label=f"{doctype}.{event}", props={"doctype": doctype, "event": event}, prov=prov)
        if doctype != "*":
            self.onto.add_edge(ev, "on", dt, prov=prov)
        module, _, name = handler.rpartition(".")  # frappe.get_attr: module path, then one attribute
        facts, ref, reason = self.code.facts(module)
        fn = next((f for f in facts.functions if f.name == name), None) if facts else None
        if fn is None and self.in_code_graph(sym):
            self.onto.add_edge(sym, "handles", ev, prov=prov)  # the code index has it; no source to read fields from
            return
        if fn is None:
            self.drop(sym, "handles", ev, reason or f"{module} defines no function {name!r}", prov)
            return
        self.symbol(sym, "function", module, f"{ref}:{fn.lineno}")
        self.onto.add_edge(sym, "handles", ev, prov=prov)
        if doctype != "*" and fn.params:
            self.doc_flow(fn, ref, {fn.params[0]: doctype})

    def doc_flow(self, fn: pyast.FunctionFacts, ref: str, doctypes: dict[str, str]) -> None:
        """readsField / writesField for fn's access on the names whose DocType is known (doctypes: parameter ->
        DocType; a handler's doc first), on the rows it loops over (the child DocType of the Table field), and in
        each module-level function with source under the sources or code paths that it passes one of them to,
        followed the same way. Each function and typing is followed once per build."""
        key = (fn.qualname, tuple(sorted(doctypes.items())))
        if key in self.flowed:
            return
        self.flowed.add(key)
        typed = dict(doctypes)
        for var, (owner, table) in fn.rows.items():  # a row variable comes after the name it iterates
            child = self.child_doctype(typed[owner], table) if owner in typed else None
            if child:
                typed[var] = child
        prov = {"source": "ast", "ref": f"{ref}:{fn.lineno}"}
        for name, doctype in sorted(typed.items()):
            reads, writes = pyast.field_access(fn, name)
            self.field_access(f"Symbol:{fn.qualname}", reads - DOCUMENT_ATTRS, writes - DOCUMENT_ATTRS, doctype, prov)
        for call in fn.calls:
            passed = {k: typed[v] for k, v in call.passes.items() if v in typed}
            callee = self.code.function(call.target) if passed and call.target else None
            if callee is None or callee.cls is not None:
                continue
            params = {k if isinstance(k, str) else callee.params[k]: dt for k, dt in passed.items()
                      if (isinstance(k, str) and k in callee.params) or (isinstance(k, int) and k < callee.positional)}
            if params:
                where = self.code.facts(callee.module)[1]
                self.symbol(f"Symbol:{callee.qualname}", "function", callee.module, f"{where}:{callee.lineno}")
                self.doc_flow(callee, where, params)

    def child_doctype(self, doctype: str, table: str) -> str | None:
        """The DocType of the rows in doctype's Table field `table`, when the metadata has that field."""
        node = self.onto.nodes.get(f"Field:{doctype}.{table}")
        props = node["props"] if node else {}
        target = props.get("options", "").strip() if props.get("fieldtype") in frappe.TABLE_FIELDTYPES else ""
        return target or None

    def in_code_graph(self, sym: str) -> bool:
        node = self.onto.nodes.get(sym)
        return node is not None and node["status"] in GOOD and not node["prov"].get("source", "").startswith("spec")

    def field_access(self, sym: str, reads: set[str], writes: set[str], doctype: str, prov: dict) -> None:
        """readsField / writesField proposed from attribute access on a name of DocType doctype (doc_flow); kept
        only when the field exists on that DocType (metadata or custom field)."""
        stub = self.onto.nodes[f"DocType:{doctype}"]["props"].get("stub")
        for rel, names in (("readsField", reads), ("writesField", writes)):
            for name in sorted(names):
                fid = f"Field:{doctype}.{name}"
                if fid in self.onto.nodes:
                    self.onto.add_edge(sym, rel, fid, prov=prov)
                elif stub:
                    reason = f"metadata for {doctype!r} is not loaded; cannot check field {name!r}"
                    self.drop(sym, rel, fid, reason, prov)
                else:
                    self.drop(sym, rel, fid, f"{doctype!r} has no field {name!r}", prov)

    def symbol(self, sym: str, kind: str, module: str, ref: str) -> None:
        self.onto.add_node(sym, label=sym.split(":", 1)[1], props={"kind": kind, "module": module},
                           prov={"source": "ast", "ref": ref})

    # ---------------------------------------------------------------- specs (proposed until evidence)
    def specs(self, specs_dir: Path) -> None:
        if not specs_dir.is_dir():
            self.warn(f"specs dir {specs_dir.as_posix()} does not exist")
            return
        for item_dir in sorted(p for p in specs_dir.iterdir() if p.is_dir()):
            reqs = self.requirements(item_dir, specs_dir.parent)
            path = item_dir / "contracts.py"
            if path.is_file():
                self.contracts(item_dir.name, path, reqs, specs_dir.parent)
                self.evidence(item_dir, specs_dir.parent)

    def evidence(self, item_dir: Path, base: Path) -> None:
        """Clause and trusted-test results from receipt.json, used only when verify wrote it for the
        spec exactly as it is now (its spec_hash matches)."""
        path = item_dir / RECEIPT_JSON
        if not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            self.warn(f"{_rel(path, base)}: unreadable ({exc})")
            return
        if data.get("spec_hash") != spec_dir_hash(item_dir):
            self.warn(f"{_rel(path, base)}: written for another version of the spec; its evidence is not used")
            return
        record_evidence(self.onto, item_dir.name, [SimpleNamespace(**c) for c in data.get("clauses", [])],
                        [SimpleNamespace(**t) for t in data.get("trusted", [])])

    def requirements(self, item_dir: Path, base: Path) -> set[str]:
        path = item_dir / "intent.md"
        if not path.is_file():
            return set()
        prov = {"source": "spec.intent", "ref": _rel(path, base)}
        found = parse_intent(path.read_text(encoding="utf-8")).requirements
        for rid, text in found.items():
            self.onto.add_node(f"Requirement:{item_dir.name}.{rid}", label=text or rid, prov=prov, **SPEC_PROPOSED,
                               props={"item": item_dir.name, "requirement": rid, "text": text})
        return set(found)

    def contracts(self, item: str, path: Path, reqs: set[str], base: Path) -> None:
        ref = _rel(path, base)
        prov = {"source": "spec.contracts", "ref": ref}
        try:
            spec = read_contracts(path)
        except (SyntaxError, ValueError) as exc:
            self.warn(f"{ref}: cannot parse ({exc})")
            return
        for warning in spec["warnings"]:
            self.warn(f"{ref}: {warning}")
        for c in spec["clauses"]:
            cid = f"Contract:{item}.{c['id']}"
            props = {"item": item, "clause": c["id"], "kind": c["kind"], "relational": c["relational"]}
            props |= {k: c[k] for k in ("requirement", "text", "target") if c[k]}
            self.onto.add_node(cid, label=c["text"] or c["id"], props=props, prov=prov, **SPEC_PROPOSED)
            if c["requirement"] and c["requirement"] in reqs:
                req = f"Requirement:{item}.{c['requirement']}"
                self.onto.add_edge(req, "refinedBy", cid, prov=prov, **SPEC_PROPOSED)
            elif c["requirement"]:
                self.drop(f"Requirement:{item}.{c['requirement']}", "refinedBy", cid,
                          f"intent.md of {item} has no requirement {c['requirement']}", prov)
            if c["target"]:
                self.onto.add_edge(cid, "constrains", self.target(c["target"], prov), prov=prov, **SPEC_PROPOSED)
        for t in spec["trusted"]:
            tid = f"Trusted:{item}.{t['id']}"
            props = {"item": item, **{k: t[k] for k in ("guards", "assumes", "test") if t[k]}}
            self.onto.add_node(tid, label=t["assumes"] or t["id"], props=props, prov=prov, **SPEC_PROPOSED)
            if t["guards"]:
                self.onto.add_edge(tid, "guards", self.target(t["guards"], prov), prov=prov, **SPEC_PROPOSED)
            if t["test"]:
                test = f"Test:{t['test']}"
                self.onto.add_node(test, label=t["test"], props={"nodeid": t["test"]}, prov=prov, **SPEC_PROPOSED)
                self.onto.add_edge(test, "verifies", tid, prov=prov, **SPEC_PROPOSED)

    def target(self, target: str, prov: dict) -> str:
        """Symbol node for 'pkg.module:func' (or Class.method) or a dotted 'pkg.module.func'; confirmed
        when the definition is found in source, proposed otherwise."""
        module, _, attrs = target.partition(":") if ":" in target else target.rpartition(".")
        qualname = f"{module}.{attrs}"
        sym = f"Symbol:{qualname}"
        if sym in self.onto.nodes:
            return sym
        facts, ref, _ = self.code.facts(module)
        fn = pyast.resolve_dotted([facts], qualname) if facts else None
        cls = next((c for c in facts.classes if c.qualname == qualname), None) if facts else None
        if fn is not None:
            self.symbol(sym, "method" if fn.cls else "function", module, f"{ref}:{fn.lineno}")
        elif cls is not None:
            self.symbol(sym, "class", module, f"{ref}:{cls.lineno}")
        else:
            self.onto.add_node(sym, label=qualname, props={"module": module}, prov=prov, **SPEC_PROPOSED)
        return sym


class _Code:
    """ontofactory.pyast facts for dotted modules under (package, directory) roots; each file parsed once."""

    def __init__(self, roots: list[tuple[str, Path]]) -> None:
        self.roots = sorted(dict.fromkeys(roots), key=lambda r: -len(r[0]))  # longest package first
        self._parsed: dict[tuple[Path, str], pyast.ModuleFacts | str] = {}

    def facts(self, module: str) -> tuple[pyast.ModuleFacts | None, str, str]:
        """(facts, file ref, "") or (None, "", reason)."""
        for package, root in self.roots:
            if package and module != package and not module.startswith(package + "."):
                continue
            rest = module[len(package):].lstrip(".") if package else module
            base = root.joinpath(*rest.split(".")) if rest else root
            for path in ([base.with_suffix(".py")] if rest else []) + [base / "__init__.py"]:
                if path.is_file():
                    facts, reason = self.parse(path, module)
                    return facts, _rel(path, root.parent), reason
        return None, "", f"no source for module {module!r} under the code paths"

    def function(self, dotted: str) -> pyast.FunctionFacts | None:
        """The function or method pkg.mod.func / pkg.mod.Class.method, self-calls resolved."""
        parts = dotted.split(".")
        for i in range(len(parts) - 1, 0, -1):
            facts = self.facts(".".join(parts[:i]))[0]
            if facts is not None:
                pyast.link([facts])
                return pyast.resolve_dotted([facts], dotted)
        return None

    def parse(self, path: Path, module: str) -> tuple[pyast.ModuleFacts | None, str]:
        key = (path, module)
        if key not in self._parsed:
            try:
                self._parsed[key] = pyast.parse_file(path, module)
            except (OSError, SyntaxError, ValueError, RecursionError) as exc:
                self._parsed[key] = f"cannot parse {path.name}: {exc}"
        got = self._parsed[key]
        return (None, got) if isinstance(got, str) else (got, "")


def read_contracts(path: Path) -> dict:
    """Clause ids, requirements, texts, targets and trusted entries of a contracts.py, read with ast.

    The file is never imported. Recognised forms (pdd.spec DSL): `x = Spec("pkg.mod:fn", ...)`,
    `@x.requires("P1")`, `@x.ensures("C1", requirement="R1", text="...", relational=True)` and
    `x.trusted("T1", guards="pkg.fn", assumes="...", test="tests/...::test_x")`, positional or keyword.
    """
    tree = ast.parse(path.read_bytes(), filename=str(path))
    targets: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call) \
                and _callee(node.value) == "Spec":
            for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(t, ast.Name):
                    targets[t.id] = _arg(node.value, 0, "target") or ""
    clauses: list[dict] = []
    trusted: list[dict] = []
    warnings: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                owner, method = _method(dec)
                if method in ("requires", "ensures"):
                    _clause(dec, method, targets.get(owner), clauses, warnings)
        elif _method(node)[1] == "trusted":
            ident = _arg(node, 0, "id")
            if isinstance(ident, str):
                trusted.append({"id": ident, "guards": _arg(node, 1, "guards") or "",
                                "assumes": _arg(node, 2, "assumes") or "", "test": _arg(node, 3, "test") or ""})
            else:
                warnings.append(f"line {node.lineno}: trusted without a literal id; skipped")
    return {"clauses": sorted(clauses, key=lambda c: c["id"]), "trusted": sorted(trusted, key=lambda t: t["id"]),
            "warnings": warnings}


def _clause(dec: ast.Call, method: str, target: str | None, clauses: list[dict], warnings: list[str]) -> None:
    ident = _arg(dec, 0, "id")
    if not isinstance(ident, str):
        warnings.append(f"line {dec.lineno}: {method} without a literal id; skipped")
        return
    if target is None:
        warnings.append(f"line {dec.lineno}: clause {ident} is not on a Spec(...) assigned in this file")
    ensures = method == "ensures"
    clauses.append({
        "id": ident, "kind": method, "target": target or "",
        "requirement": (_arg(dec, 1, "requirement") or "") if ensures else "",
        "text": (_arg(dec, 2, "text") or "") if ensures else "",
        "relational": bool(_arg(dec, 3, "relational")) if ensures else False,
    })


def _callee(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _method(node: ast.AST) -> tuple[str, str]:
    """('x', 'ensures') for a call x.ensures(...); ('', '') otherwise."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        return node.func.value.id, node.func.attr
    return "", ""


def _arg(call: ast.Call, position: int, keyword: str) -> object:
    for kw in call.keywords:
        if kw.arg == keyword:
            return _const(kw.value)
    return _const(call.args[position]) if len(call.args) > position else None


def _const(node: ast.AST) -> object:
    return node.value if isinstance(node, ast.Constant) else None


def _source(entry: PathSpec, base: Path) -> Source:
    raw, package = entry if isinstance(entry, tuple) else (entry, None)
    path = _abs(raw, base)
    folder = path if path.is_dir() else path.parent
    top = folder
    while (top / "__init__.py").is_file() and (top.parent / "__init__.py").is_file():
        top = top.parent
    return Source(path, folder, _package_of(folder) if package is None else package, top.parent)


def _package_of(folder: Path) -> str:
    """Dotted package of a directory from the __init__.py files above it; "" for a plain source root
    (the same rule as ast_index, so symbol ids agree with the code graph)."""
    parts = []
    while (folder / "__init__.py").is_file() and folder.parent != folder:
        parts.append(folder.name)
        folder = folder.parent
    return ".".join(reversed(parts))


def _pick(explicit: Iterable | None, config: object, name: str) -> list:
    return list(explicit if explicit is not None else _setting(config, name) or [])


def _setting(config: object, name: str) -> object:
    for scope in (config, _get(config, "ontology"), _get(config, "pdd")):
        value = _get(scope, name)
        if value is not None:
            return value
    return None


def _get(obj: object, name: str) -> object:
    if obj is None:
        return None
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


def _abs(path: str | Path, base: Path) -> Path:
    path = Path(path)
    return path if path.is_absolute() else base / path


def _rel(path: Path, base: Path) -> str:
    """Path relative to base when it lies under it (lexically: callers derive both from one root)."""
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return path.as_posix()


def _graph_ref(file: str, roots: list[Path]) -> str:
    """A code-graph file relative to the parent of the graph root it lies under (as written when none)."""
    path = Path(file)
    root = next((r for r in roots if path.is_relative_to(r)), None)
    return _rel(path, root.parent) if root is not None else path.as_posix()
