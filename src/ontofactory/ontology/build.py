"""Build the lifecycle ontology from the code graph, framework declarations, Python source and specs.

Framework declarations come through adapters (ontofactory.adapters): each enabled adapter reads its framework's
files and writes through Emit, the build's one writer. The build runs in this order: the code graph merged and its
inferred edges confirmed or dropped; each adapter's read(), in config order; field flow from the seeds the adapters
planted; pii from NVIDIA Auto Ontology's rules (ontology/autoontology); the [ontology] inferred snapshots and the
decisions on them (ontology/inferred.py); specs and their evidence; promote_evidenced. onto.meta["inputs"] holds the
sha256 of each committed catalog, snapshot and decision file the build read.

Status rule (NVIDIA Auto Ontology, docs/DESIGN.md): facts an adapter reads from declarations are confirmed. Edges
that come from name matching (a handler's dotted path, a naming convention, attribute access on a handler's record,
on the rows it loops over and in the helpers it passes them to) or that the code graph only inferred (graphify
INFERRED and AMBIGUOUS) start proposed; a deterministic check against the source promotes them to confirmed or drops
them, and each drop lands in onto.report["dropped"] with its reason. Spec edges (refinedBy, constrains, guards,
verifies) stay proposed until verification evidence exists. Python receipts must match the spec hash. Bend claims
require a current host-authenticated receipt in the same checkout; a saved graph records that observation, not a
new verification.
Source is read with ontofactory.pyast and never imported.
"""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from ontofactory import pyast
from ontofactory.config import CONFIG_FILE, Config, PddConfig, load_config
from ontofactory.pdd import bend_manifest
from ontofactory.pdd.intent import parse_intent, spec_dir_hash

from .autoontology import ColumnInput, evaluate_rules
from .schema import GRAPHIFY_STATUS, SEMTYPES, validate_triple
from .store import Ontology

GOOD = ("confirmed", "certified")
EVIDENCE = ("proved", "checked")
SPEC_PROPOSED = {"status": "proposed", "confidence": 0.5}
RECEIPT_JSON = "receipt.json"  # verify's evidence for one spec (lifecycle runner, `ontofactory receipt`)
BEND_RECEIPT_V1 = "ontofactory.bend-receipt/v1"

# Field flags a definition states: copy, edit after the record is locked, field-level access and derived values. A
# field keeps each one its source states, an explicit 0 included, and no other.
FIELD_FLAGS = ("copy_off", "edit_after_lock", "required", "read_only", "access_level", "set_once", "derived_from",
               "default", "unique")
# Fields whose values Auto Ontology's name rules do not judge: flags, pointers, rows and files.
PII_SKIP = frozenset({"boolean", "reference", "children", "other"})

# ast_index.CodeGraph vocabulary -> ontology classes and relations.
CODE_CLASSES = {"module": "Module", "class": "Symbol", "function": "Symbol", "method": "Symbol", "external": "Symbol"}
CODE_RELATIONS = {"contains": "defines", "method": "defines", "calls": "calls", "imports": "imports",
                  "imports_from": "imports"}

PathSpec = str | Path | tuple[str | Path, str]


@dataclass(frozen=True)
class Source:
    path: Path  # a directory, or one file
    root: Path  # the directory `package` names: path itself, or the folder of the file
    package: str  # dotted package of root, "" for a plain source root
    base: Path  # refs are relative to this: the parent of the outermost package around root

    def module(self, py: Path) -> str:
        parts = list(py.relative_to(self.root).with_suffix("").parts)
        if parts[-1:] == ["__init__"]:
            parts.pop()
        return ".".join([self.package, *parts] if self.package else parts)

    def ref(self, path: Path) -> str:
        return _rel(path, self.base)


@dataclass(frozen=True)
class _SpecInput:
    directory: Path
    root: Path
    authority: Config | None
    legacy: dict | None


def _spec_inputs(specs: Path, repo: Path, config: object, warnings: list[str]) -> tuple[list[_SpecInput], set[str]]:
    pdd = config.pdd if isinstance(config, Config) else PddConfig(bend_items=_setting(config, "bend_items") or [])
    # An explicit specs path may belong to a different checkout. Its enrollment can only add obligations.
    owner = next((p for p in specs.parents if p == repo or (p / ".git").exists() or (p / CONFIG_FILE).is_file()),
                 specs.parent)
    try:
        enrolled = bend_manifest.enrolled_items(repo, pdd)
        required = set(enrolled)
        if owner != repo:
            required.update(bend_manifest.enrolled_items(owner, PddConfig()))
        for checkout in {owner, repo}:
            if (checkout / CONFIG_FILE).is_file():
                required.update(load_config(checkout).pdd.bend_items)
    except (OSError, ValueError):
        warnings.append("cannot read Bend enrollment; no spec evidence used")
        enrolled = None
        required = set()
    native_items = {name.casefold() for name in required}
    inputs = []
    if not specs.is_dir():
        warnings.append(f"specs dir {specs.name} does not exist")
        return inputs, native_items
    for directory in sorted(p for p in specs.iterdir() if p.is_dir()):
        item = directory.name
        try:
            marker = bend_manifest.has_manifest(specs, item)
        except (OSError, ValueError) as exc:
            warnings.append(f"{item}: {exc}")
            native_items.add(item.casefold())
            continue
        native = marker or enrolled is None or item.casefold() in native_items
        data = None
        path = directory / RECEIPT_JSON
        if not native and path.is_file():
            try:
                data = json.loads(path.read_bytes(), object_pairs_hook=bend_manifest._unique_pairs)
                if not isinstance(data, dict):
                    raise ValueError("expected a receipt object")
                # Detached or unknown-version native receipts can deny a fallback, never authorize one.
                native = not {"schema", "gate_sha256", "kernel"}.isdisjoint(data)
            except (OSError, ValueError, RecursionError) as exc:
                warnings.append(f"{_rel(path, specs.parent)}: unreadable ({exc})")
                data = None
        if native:
            native_items.add(item.casefold())
        authority = (config if isinstance(config, Config) and enrolled and item in enrolled and owner == repo
                     and specs == repo / pdd.specs_dir else None)
        inputs.append(_SpecInput(directory, owner, authority, None if native else data))
    return inputs, native_items


def build_ontology(config: object = None, *, root: str | Path | None = None, specs_dir: str | Path | None = None,
                   code_paths: Iterable[PathSpec] | None = None, code_graph: object = None,
                   **settings: Iterable[PathSpec]) -> Ontology:
    """Code graph + framework declarations + code + specs -> Ontology; the drop report is onto.report. Explicit
    arguments win.

    `config` is a dict or an object (ontofactory.config.Config) read at the top level and under its `ontology` and
    `pdd` sections: code_paths, specs_dir, root, and the keys adapters own. `settings` gives owned keys directly. Paths
    are relative to `root`. A code path is a path or a (path, package) tuple, as in ast_index; the package defaults
    to the dotted __init__.py chain of the directory (e.g. pass (".ontofactory/upstream/core", "app.core") for an
    extracted subpackage). A directory among an enabled adapter's path keys is a code root too.

    The enabled adapters (adapters.enabled) read in config order. `code_graph` is an ast_index.CodeGraph or an
    Ontology, merged first; a handler whose Symbol it confirms resolves even without source. onto.meta names each
    enabled adapter's VERSION. `inferred` (in settings or the config) lists the snapshots ontology/inferred.py applies.
    """
    from ontofactory import adapters as registry

    from .inferred import apply as apply_inferred

    inferred = settings.pop("inferred", None)
    settings = {key: value for key, value in settings.items() if value is not None}
    base = Path(root or _setting(config, "root") or ".")
    specs = specs_dir if specs_dir is not None else _setting(config, "specs_dir")
    code = [source(p, base) for p in _pick(code_paths, config, "code_paths")]
    chosen = [(adapter, registry.settings_for(adapter, config, settings)) for adapter in registry.enabled(config, settings)]
    roots = [(s.package, s.root) for adapter, values in chosen for key in adapter.path_keys
             for s in (source(entry, base) for entry in values.get(key, [])) if s.path.is_dir()]

    onto = Ontology()
    onto.meta = {"adapters": {adapter.name: adapter.VERSION for adapter, _ in chosen}}
    spec_warnings = []
    repo = base.absolute()
    inputs, native_items = _spec_inputs(_abs(specs, base).absolute(), repo, config, spec_warnings) \
        if specs else ([], set())
    if isinstance(code_graph, Ontology):
        onto.merge(code_graph, exclude=_native_records(code_graph, native_items))
    elif code_graph is not None:
        onto.merge(from_code_graph(code_graph))
    adapters = [adapter for adapter, _ in chosen]
    emit = Emit(onto, Code(roots + [(s.package, s.root) for s in code], registry.idioms(adapters)), code,
                frozenset().union(*(adapter.ignored_attrs for adapter in adapters)))
    emit.code_edges()
    for adapter, values in chosen:
        adapter.read(emit, values, base)
    emit.flow()
    fill_pii(onto.nodes.values())
    apply_inferred(emit, [str(p) for p in _pick(inferred, config, "inferred")], base)
    onto.report["warnings"].extend(spec_warnings)
    for entry in inputs:
        if entry.directory.name.casefold() in native_items:
            emit.bend_spec(entry.directory, entry.root, entry.authority)
        else:
            emit.python_spec(entry.directory, entry.legacy)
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
        if cls is None or n["id"].startswith("bend:"):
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
    props.result is "passed". Bend records never take their authority from graph edges. Records not
    from a Python spec, and certified or ambiguous ones, are untouched.
    """
    for contract in onto.nodes_of("Contract"):
        if _bend_id(contract["id"]):
            continue  # Native status is set only by the authenticated receipt, never inferred from graph edges.
        ok = any(_proves(onto, e) for e in onto.inn(contract["id"], "evidences"))
        _settle([contract, *onto.inn(contract["id"], "refinedBy"), *onto.out(contract["id"], "constrains")], ok)
    for req in onto.nodes_of("Requirement"):
        contracts = [onto.nodes[e["dst"]] for e in onto.out(req["id"], "refinedBy") if e["dst"] in onto.nodes]
        _settle([req], bool(contracts) and all(c["status"] in GOOD and not _bend_id(c["id"]) for c in contracts))
    for trusted in onto.nodes_of("Trusted"):
        checks = [e for e in onto.inn(trusted["id"], "verifies") if not _bend_id(e["src"])]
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
        if contract not in onto.nodes or _bend_id(contract):
            continue
        ver = f"Verification:{item}.{r.clause}"
        prov = {"source": "pdd.verify", "ref": f"{item}.{r.clause}"}
        onto.add_node(ver, label=f"{r.clause} {r.status} ({r.method})", prov=prov, props={
            "status": r.status, "method": r.method, "inputs_checked": getattr(r, "inputs_checked", 0)})
        onto.add_edge(ver, "evidences", contract, prov=prov)
    for t in trusted_results:
        if f"Test:{t.test}" in onto.nodes and not _bend_id(f"Test:{t.test}"):
            onto.add_node(f"Test:{t.test}", props={"result": t.status}, status="proposed")
    promote_evidenced(onto)


def fill_pii(nodes: Iterable[dict]) -> None:
    """pii from Auto Ontology's rules on each Field that declares none and whose semtype the rules can judge (not
    boolean, reference, children or other). The rules read the column name, else the field name, and the label of
    the field's entity as the table name, never a value. A field is tagged when the rules decide PII at confidence
    0.9 or more (should_auto_tag), with pii_from autoontology.rules. nodes: node dicts, of an Ontology or of a file."""
    nodes = list(nodes)
    labels = {n["id"]: n.get("label") for n in nodes if n.get("cls") == "Entity"}
    for node in nodes:
        props = node.setdefault("props", {})
        if node.get("cls") != "Field" or props.get("pii") or props.get("semtype") in PII_SKIP:
            continue
        entity = props.get("entity") or ""
        decision = evaluate_rules(ColumnInput(column_name=props.get("column") or props.get("fieldname") or "",
                                              table_name=labels.get(f"Entity:{entity}") or entity))
        if decision is not None and decision.should_auto_tag():
            props["pii"], props["pii_from"] = decision.category, "autoontology.rules"


def _proves(onto: Ontology, edge: dict) -> bool:
    src = onto.nodes.get(edge["src"])
    return (edge["status"] in GOOD and src is not None and src["cls"] == "Verification"
            and not _bend_id(src["id"]) and src["props"].get("status") in EVIDENCE)


def _bend_id(nid: str) -> bool:
    return nid.partition(":")[2].startswith("bend:")


def _native_records(graph: Ontology, items: set[str]) -> frozenset[str]:
    """A code graph, even an exported ontology, cannot supply native evidence to a new build."""
    spec_classes = {"Requirement", "Contract", "Verification", "Trusted", "Receipt"}
    excluded = {n["id"] for n in graph.nodes.values() if n["prov"].get("source", "").startswith("bend.")
                or (n["cls"] in spec_classes and str(n["props"].get("item", "")).casefold() in items)}
    # Include dangling endpoints: a spec read later can supply the other half of an imported edge.
    endpoints = graph.nodes.keys() | {nid for src, _, dst in graph.edges for nid in (src, dst)}
    for nid in endpoints:
        cls, _, key = nid.partition(":")
        if ((cls in {"Contract", "Verification", "Test", "Symbol", "Receipt"} and key.startswith("bend:"))
                or (cls in spec_classes and key.rpartition(".")[0].casefold() in items)):
            excluded.add(nid)
    return frozenset(excluded)


def _settle(records: Iterable[dict], ok: bool) -> None:
    for rec in records:
        if rec["prov"].get("source", "").startswith("spec") and rec["status"] in ("proposed", "confirmed"):
            rec["status"] = "confirmed" if ok else "proposed"


class Emit:
    """The one writer of a build. Adapters write their facts through it, so status, provenance and the
    confirm-or-drop rule stay in one place. Keys are entity keys (an adapter's own naming); ids are made here."""

    def __init__(self, onto: Ontology, code: Code, code_paths: Iterable[Source] = (),
                 ignored_attrs: frozenset[str] = frozenset()) -> None:
        self.onto, self.code = onto, code
        self.code_paths = list(code_paths)  # the [ontology] code_paths, as Sources
        self.ignored_attrs = frozenset(ignored_attrs)  # attribute names that are never fields
        self.seeds: list[tuple[pyast.FunctionFacts, str, dict[str, str]]] = []
        self.flowed: set[tuple] = set()  # (function, its typed names) whose field access flow recorded

    def drop(self, src: str, rel: str, dst: str, reason: str, prov: dict) -> None:
        self.onto.report["dropped"].append({"src": src, "rel": rel, "dst": dst, "reason": reason, **prov})

    def warn(self, message: str) -> None:
        self.onto.report["warnings"].append(message)

    def input(self, path: str, data: bytes) -> None:
        """Record the sha256 of a committed file the build read (a catalog, a snapshot, a decision file) in
        meta["inputs"], keyed by the path as the config names it. Line ends count as LF, as git commits them."""
        self.onto.meta.setdefault("inputs", {})[path] = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()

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

    # ---------------------------------------------------------------- declarations (confirmed)
    def entity(self, key: str, *, prov: dict, label: str = "", module: str = "", child: bool | None = None,
               lockable: bool | None = None, table: str = "", stub: bool = False, description: str = "") -> str:
        """An entity whose declaration the adapter read; stub=True for one it only saw named."""
        if stub:
            return self.stub(key, prov=prov)
        props = {"module": module}
        props |= {"child": child} if child is not None else {}
        props |= {"lockable": lockable} if lockable is not None else {}
        props |= {"table": table} if table else {}
        props |= {"description": description} if description else {}
        node = self.onto.add_node(f"Entity:{key}", label=label or key, props=props, prov=prov)
        node["props"].pop("stub", None)
        return node["id"]

    def stub(self, key: str, *, prov: dict) -> str:
        """The entity's id; a stub when no declaration of it was read (a link target, a custom field's owner)."""
        eid = f"Entity:{key}"
        if eid not in self.onto.nodes:
            self.onto.add_node(eid, label=key, props={"stub": True}, prov=prov)
        return eid

    def field(self, entity: str, fieldname: str, *, prov: dict, fieldtype: str, semtype: str, label: str = "",
              options: str = "", target: str = "", column: str = "", custom: bool = False, pii: str = "",
              alias_of: str = "", description: str = "", **flags: object) -> str:
        """A field of entity, owned through hasField. A reference with a target links to it (a stub when it was not
        read). pii is the adapter's declaration (pii_from declared). flags: FIELD_FLAGS the source states."""
        if semtype not in SEMTYPES:
            raise ValueError(f"semtype {semtype!r} of {entity}.{fieldname} is not one of SEMTYPES")
        if unknown := sorted(set(flags) - set(FIELD_FLAGS)):
            raise TypeError(f"unknown field flags {unknown}; expected some of {FIELD_FLAGS}")
        fid = f"Field:{entity}.{fieldname}"
        props = {"entity": entity, "fieldname": fieldname, "fieldtype": fieldtype, "semtype": semtype}
        props |= {k: v for k, v in (("options", options), ("target", target), ("column", column),
                                    ("alias_of", alias_of), ("description", description)) if v}
        props |= {"custom": True} if custom else {}
        props |= {"pii": pii, "pii_from": "declared"} if pii else {}
        self.onto.add_node(fid, label=label or fieldname, props=props | flags, prov=prov)
        self.onto.add_edge(f"Entity:{entity}", "hasField", fid, prov=prov)
        if semtype == "reference" and target:
            self.onto.add_edge(fid, "linksTo", self.stub(target, prov=prov), prov=prov)
        return fid

    def child(self, parent: str, child: str, *, prov: dict) -> None:
        """parent hasChild child: child's records are rows of parent's."""
        self.onto.add_edge(f"Entity:{parent}", "hasChild", self.stub(child, prov=prov), prov=prov)

    def role(self, name: str, *, prov: dict) -> str:
        return self.onto.add_node(f"Role:{name}", label=name, prov=prov)["id"]

    def grant(self, role: str, rel: str, entity: str, *, prov: dict) -> None:
        """rel is canRead, canWrite or canSubmit."""
        self.onto.add_edge(f"Role:{role}", rel, f"Entity:{entity}", prov=prov)

    # ---------------------------------------------------------------- name matching (checked)
    def implements(self, cls_qualname: str, entity: str, *, prov: dict, path: Path | None = None) -> None:
        """Symbol cls_qualname implements entity, kept when the class is in source (in the file at path, when
        given), else dropped."""
        module, _, name = cls_qualname.rpartition(".")
        sym, eid = f"Symbol:{cls_qualname}", f"Entity:{entity}"
        if path is None:
            facts, ref, reason = self.code.facts(module)
        else:
            (facts, reason), ref = self.code.parse(Path(path), module), prov["ref"]
        found = next((c for c in facts.classes if c.qualname == cls_qualname), None) if facts else None
        if found is None:
            where = Path(path).name if path is not None else Path(facts.path).name if facts else module
            self.drop(sym, "implements", eid, reason or f"{where} defines no class {name!r}", prov)
            return
        self.symbol(sym, "class", module, f"{ref}:{found.lineno}")
        self.onto.add_edge(sym, "implements", eid, prov=prov)

    def event(self, entity: str, event: str, handler: str, *, prov: dict,
              routine: bool = False) -> pyast.FunctionFacts | None:
        """Event entity.event ("*": every entity), handled by the function or method at the dotted path handler.
        The handles edge is dropped when the handler resolves nowhere: not in source, not in the code graph. Returns
        the handler's facts when its source was read. routine=True: the handler is a database routine that a catalog
        declares (sql.<schema>.<name>), a Symbol of kind routine kept with no source check."""
        ev, sym = f"Event:{entity}.{event}", f"Symbol:{handler}"
        self.onto.add_node(ev, label=f"{entity}.{event}", props={"entity": entity, "event": event}, prov=prov)
        if entity != "*":
            self.onto.add_edge(ev, "on", f"Entity:{entity}", prov=prov)
        if routine:
            self.onto.add_node(sym, label=handler, props={"kind": "routine", "module": handler.rpartition(".")[0]},
                               prov=prov)
            self.onto.add_edge(sym, "handles", ev, prov=prov)
            return None
        module, _, name = handler.rpartition(".")  # a module path, then one attribute
        facts, ref, reason = self.code.facts(module)
        fn = next((f for f in facts.functions if f.name == name), None) if facts else None
        if fn is None and facts is None and (fn := self.code.function(handler)) is not None:  # module.Class.method
            ref = self.code.facts(fn.module)[1]
        if fn is None and self.in_code_graph(sym):
            self.onto.add_edge(sym, "handles", ev, prov=prov)  # the code index has it; no source to read fields from
            return None
        if fn is None:
            self.drop(sym, "handles", ev, reason or f"{module} defines no function {name!r}", prov)
            return None
        self.symbol(sym, "method" if fn.cls else "function", fn.module, f"{ref}:{fn.lineno}")
        self.onto.add_edge(sym, "handles", ev, prov=prov)
        return fn

    def entry_point(self, name: str, symbol: str, *, prov: dict, kind: str = "url") -> None:
        """EntryPoint name, served by the class or function at the dotted path symbol: kept when it is in source or
        the code graph, else dropped."""
        ep, sym = f"EntryPoint:{name}", f"Symbol:{symbol}"
        module, _, attr = symbol.rpartition(".")
        facts, ref, reason = self.code.facts(module)
        found = next((x for x in (*facts.classes, *facts.functions) if x.qualname == symbol), None) if facts else None
        if found is None and not self.in_code_graph(sym):
            self.drop(sym, "serves", ep, reason or f"{module} defines no class or function {attr!r}", prov)
            return
        self.onto.add_node(ep, label=name, props={"name": name, "kind": kind}, prov=prov)
        if found is not None:
            self.symbol(sym, "class" if isinstance(found, pyast.ClassFacts) else "function", module,
                        f"{ref}:{found.lineno}")
        self.onto.add_edge(sym, "serves", ep, prov=prov)

    # ---------------------------------------------------------------- field flow (checked)
    def seed(self, fn: pyast.FunctionFacts, ref: str, params: Mapping[str, str]) -> None:
        """Start field flow at fn, whose source is at ref: params maps a parameter to the entity key of the record it
        holds. flow() follows every seed once all adapters have read."""
        self.symbol(f"Symbol:{fn.qualname}", "method" if fn.cls else "function", fn.module, f"{ref}:{fn.lineno}")
        self.seeds.append((fn, ref, dict(params)))

    def flow(self) -> None:
        for fn, ref, params in self.seeds:
            self._flow(fn, ref, params)

    def _flow(self, fn: pyast.FunctionFacts, ref: str, entities: dict[str, str]) -> None:
        """readsField / writesField for fn's access on the names whose entity is known (entities: parameter ->
        entity key), on the rows it loops over (the target of the children field it iterates), and in each
        module-level function with source under the code roots that it passes one of them to, followed the same way.
        Each function and typing is followed once per build."""
        key = (fn.qualname, tuple(sorted(entities.items())))
        if key in self.flowed:
            return
        self.flowed.add(key)
        typed = dict(entities)
        for var, (owner, table) in fn.rows.items():  # a row variable comes after the name it iterates
            child = self.child_entity(typed[owner], table) if owner in typed else None
            if child:
                typed[var] = child
        prov = {"source": "ast", "ref": f"{ref}:{fn.lineno}"}
        for name, entity in sorted(typed.items()):
            reads, writes = pyast.field_access(fn, name)
            self.field_access(f"Symbol:{fn.qualname}", reads - self.ignored_attrs, writes - self.ignored_attrs, entity,
                              prov)
        for call in fn.calls:
            passed = {k: typed[v] for k, v in call.passes.items() if v in typed}
            callee = self.code.function(call.target) if passed and call.target else None
            if callee is None or callee.cls is not None:
                continue
            params = {k if isinstance(k, str) else callee.params[k]: e for k, e in passed.items()
                      if (isinstance(k, str) and k in callee.params) or (isinstance(k, int) and k < callee.positional)}
            if params:
                where = self.code.facts(callee.module)[1]
                self.symbol(f"Symbol:{callee.qualname}", "function", callee.module, f"{where}:{callee.lineno}")
                self._flow(callee, where, params)

    def child_entity(self, entity: str, table: str) -> str | None:
        """The entity of the rows in entity's children field `table`, when the graph has that field."""
        node = self.onto.nodes.get(f"Field:{entity}.{table}")
        props = node["props"] if node else {}
        return (props.get("target") or None) if props.get("semtype") == "children" else None

    def in_code_graph(self, sym: str) -> bool:
        node = self.onto.nodes.get(sym)
        return node is not None and node["status"] in GOOD and not node["prov"].get("source", "").startswith("spec")

    def field_access(self, sym: str, reads: set[str], writes: set[str], entity: str, prov: dict) -> None:
        """readsField / writesField proposed from attribute access on a name of entity (flow); kept only when the
        field exists on that entity."""
        node = self.onto.nodes.get(f"Entity:{entity}")
        stub = node is None or node["props"].get("stub")
        for rel, names in (("readsField", reads), ("writesField", writes)):
            for name in sorted(names):
                fid = f"Field:{entity}.{name}"
                if fid in self.onto.nodes:
                    self.onto.add_edge(sym, rel, fid, prov=prov)
                elif stub:
                    reason = f"metadata for {entity!r} is not loaded; cannot check field {name!r}"
                    self.drop(sym, rel, fid, reason, prov)
                else:
                    self.drop(sym, rel, fid, f"{entity!r} has no field {name!r}", prov)

    def symbol(self, sym: str, kind: str, module: str, ref: str) -> None:
        self.onto.add_node(sym, label=sym.split(":", 1)[1], props={"kind": kind, "module": module},
                           prov={"source": "ast", "ref": ref})

    # ---------------------------------------------------------------- specs (proposed until evidence)
    def python_spec(self, item_dir: Path, data: dict | None) -> None:
        base = item_dir.parent.parent  # retain legacy provenance refs
        reqs = self.requirements(item_dir, base)
        path = item_dir / "contracts.py"
        if path.is_file():
            self.contracts(item_dir.name, path, reqs, base)
            if data is not None:
                if data.get("spec_hash") != spec_dir_hash(item_dir):
                    ref = _rel(item_dir / RECEIPT_JSON, base)
                    self.warn(f"{ref}: written for another version of the spec; its evidence is not used")
                    return
                record_evidence(self.onto, item_dir.name, [SimpleNamespace(**c) for c in data.get("clauses", [])],
                                [SimpleNamespace(**t) for t in data.get("trusted", [])])

    def bend_spec(self, item_dir: Path, base: Path, authority: Config | None) -> None:
        from ontofactory.lifecycle.bend_receipt import authenticated_receipt

        spec = item_dir.relative_to(base).as_posix()
        item = item_dir.name
        try:
            bend_manifest._checked_path(base, f"{spec}/intent.md")
            reqs = self.requirements(item_dir, base, source="bend.intent")
            manifest = bend_manifest.load_manifest(base, item_dir.parent.relative_to(base).as_posix(), item)
        except (ValueError, OSError, RecursionError) as exc:
            self.warn(f"{spec}: unverified Bend spec ({exc})")
            return
        receipt = authenticated_receipt(base, authority, item) if authority is not None else None
        if receipt is not None and (receipt.get("schema") != BEND_RECEIPT_V1 or receipt.get("item") != item
                                    or set(receipt["requirements"]) != reqs):
            receipt = None
        if receipt is None:
            self.warn(f"{spec}: no authenticated current Bend receipt; claims remain proposed")
            prov = {"source": "bend.manifest", "ref": f"{spec}/bend.json"}
            subject = f"bend:{manifest.subject}#{manifest.entrypoint}"
            laws, tests = dict(manifest.laws), dict(manifest.boundary_tests)
            rows = {r: {"laws": laws.get(r, ()), "tests": tests.get(r, ()), "status": "unverified"} for r in reqs}
            state = SPEC_PROPOSED
        else:
            prov = {"source": "bend.receipt", "ref": f"{spec}/{RECEIPT_JSON}", "gate_sha256": receipt["gate_sha256"]}
            subject, rows = receipt["subject"], receipt["requirements"]
            scope = {k: receipt[k] for k in ("domain", "interface", "proof")}
            state = {}  # confirmed at this gate, not certified and not a new verification run
            gate = receipt["gate"]
            self.onto.add_node(f"Receipt:bend:{item}", label=f"{item} Bend receipt", prov=prov, props={
                "subject": subject, **scope, **{k: gate[k] for k in ("revision", "kernel_sha256", "binary_sha256")},
                "diagnostics_sha256": receipt["kernel"]["diagnostics_sha256"]})
        sym = f"Symbol:{subject}"
        self.onto.add_node(sym, label=subject, props={"kind": "bend-entrypoint"}, prov=prov, **state)
        for rid, row in rows.items():
            req = f"Requirement:{item}.{rid}"
            if receipt is not None:
                wording = self.onto.nodes[req]["props"]["text"]
                self.onto.add_node(req, label=f"{wording} [{row['status']}]", props={"evidence": row["status"]}, prov=prov)
                self.onto.add_edge(f"Receipt:bend:{item}", "covers", req, prov=prov)
            for kind, ids, result in (("law", row["laws"], "bend-proved"), ("runtime", row["tests"], "runtime-tested")):
                strength = result if receipt is not None else "unverified"
                for raw in ids:
                    key = f"bend:{item}:{kind}:{raw}"
                    cid = f"Contract:{key}"
                    text = f"Bend {kind}: {raw} [{strength}]"
                    self.onto.add_node(cid, label=text, props={"item": item, "clause": raw, "kind": kind,
                                       "evidence": strength, "text": text}, prov=prov, **state)
                    self.onto.add_edge(req, "refinedBy", cid, prov=prov, **state)
                    if kind == "law":
                        self.onto.add_edge(cid, "constrains", sym, prov=prov, **state)
                        if receipt is not None:
                            ver = f"Verification:{key}"
                            self.onto.add_node(ver, label=text, props={"status": strength, "method": "bend-kernel"},
                                               prov=prov)
                            self.onto.add_edge(ver, "evidences", cid, prov=prov)
                    else:
                        test = f"Test:bend:{item}:{raw}"
                        props = {"nodeid": raw} | ({"result": "passed"} if receipt is not None else {})
                        self.onto.add_node(test, label=text, props=props, prov=prov, **state)
                        self.onto.add_edge(test, "verifies", cid, prov=prov, **state)

    def requirements(self, item_dir: Path, base: Path, source: str = "spec.intent") -> set[str]:
        path = item_dir / "intent.md"
        if not path.is_file():
            return set()
        prov = {"source": source, "ref": _rel(path, base)}
        found = parse_intent(path.read_text(encoding="utf-8-sig")).requirements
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
            if t["test"] and not _bend_id(f"Test:{t['test']}"):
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


class Code:
    """ontofactory.pyast facts for dotted modules under (package, directory) roots, read with the enabled adapters'
    idioms; each file parsed once."""

    def __init__(self, roots: list[tuple[str, Path]], idioms: pyast.Idioms = pyast.Idioms()) -> None:
        self.roots = sorted(dict.fromkeys(roots), key=lambda r: -len(r[0]))  # longest package first
        self.idioms = idioms
        self._parsed: dict[tuple[Path, str], pyast.ModuleFacts | str] = {}
        self._found: dict[str, tuple[pyast.ModuleFacts | None, str, str]] = {}

    def facts(self, module: str) -> tuple[pyast.ModuleFacts | None, str, str]:
        """(facts, file ref, "") or (None, "", reason), looked up once per module."""
        if module not in self._found:
            self._found[module] = self._lookup(module)
        return self._found[module]

    def _lookup(self, module: str) -> tuple[pyast.ModuleFacts | None, str, str]:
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
        """The function or method pkg.mod.func / pkg.mod.Class.method, self-calls resolved (parse_file links them)."""
        parts = dotted.split(".")
        for i in range(len(parts) - 1, 0, -1):
            facts = self.facts(".".join(parts[:i]))[0]
            if facts is not None:
                return pyast.resolve_dotted([facts], dotted)
        return None

    def parse(self, path: Path, module: str) -> tuple[pyast.ModuleFacts | None, str]:
        key = (path, module)
        if key not in self._parsed:
            try:
                self._parsed[key] = pyast.parse_file(path, module, self.idioms)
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


def source(entry: PathSpec, base: Path) -> Source:
    """A path or (path, package) entry of a config path list, relative to base."""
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
