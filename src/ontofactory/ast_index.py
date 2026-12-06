"""Code graph for one or more source directories: graphify adapter plus a stdlib pyast fallback.

Both backends emit graphify's vocabulary, so consumers do not branch on the backend:
  node kinds  module, class, function, method, external; graphify also emits rationale (docstrings)
  relations   contains (module -> top-level symbol), method (class -> method), calls, inherits,
              imports (module -> module for "import m"; module -> symbol for "from m import f"),
              imports_from (module -> module for "from m import ..."); other graphify relations
              (uses, rationale_for) pass through unchanged
  confidence  EXTRACTED | INFERRED | AMBIGUOUS: graphify's label, kept per edge. pyast marks a
              call INFERRED when it assumed the callee lives on a base class outside the index.
Python symbol ids are dotted qualified names (lfs.policy.discount.required_approval) in both
backends. graphify external nodes keep graphify's ids (django, rest_framework_generics_...).

Each path is a source root (no __init__.py: modules are named by relative path), a package
directory (its package name is found by walking up __init__.py files), or a (directory, package)
tuple for a directory whose name is not its package, such as (".../upstream-core", "framework.core").

graphify comes from graphify_exe (wire it from config), else the factory's own install at
<project>/.tools/graphify/Scripts/graphify.exe (bin/graphify on POSIX), else PATH, and must be
>= 0.9.91 (DESIGN.md evidence 6: 0.9.17 missed callers). It only reads a temporary copy of the
.py files laid out by package, writes to <cache_dir>/graphify-out/<key of the path set> (a temp
dir when cache_dir is None), and runs with GRAPHIFY_NO_AUTO_REFRESH=1 so it never rewrites the
user's installed skills. The graphify mapping was checked against graphify 0.9.112 output.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ontofactory import pyast
from ontofactory.engine.claude import on_path

MIN_GRAPHIFY = (0, 9, 91)
GRAPHIFY_TIMEOUT_S = 1800
AFFECTED_RELATIONS = ("calls", "imports", "imports_from", "inherits")
DEFAULT_GRAPHIFY = (
    Path(__file__).resolve().parents[2]
    / ".tools"
    / "graphify"
    / ("Scripts/graphify.exe" if os.name == "nt" else "bin/graphify")
)
_RANK = {"EXTRACTED": 0, "INFERRED": 1, "AMBIGUOUS": 2}
_SYMBOL_KINDS = ("module", "class", "function", "method")

PathSpec = str | Path | tuple[str | Path, str]


class GraphifyUnavailable(RuntimeError):
    """graphify is missing, too old, or failed; the message says which."""


@dataclass
class CodeGraph:
    backend: str  # the backend that ran: "graphify" or "pyast"
    backend_version: str  # graphify version, or the Python version whose ast parsed the code
    paths: list[str]
    nodes: list[dict] = field(default_factory=list)  # {id, kind, label, file, line}
    edges: list[dict] = field(default_factory=list)  # {src, rel, dst, confidence_label}
    notes: list[str] = field(default_factory=list)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> CodeGraph:
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))


def build_code_graph(
    paths: str | Path | Sequence[PathSpec],
    backend: str = "auto",
    cache_dir: str | Path | None = None,
    graphify_exe: str | Path | None = None,
) -> CodeGraph:
    """Code graph for paths. backend "auto" uses graphify when a usable one is found, else pyast."""
    if backend not in ("auto", "graphify", "pyast"):
        raise ValueError(f"unknown backend {backend!r}")
    roots = _roots(paths)
    shown = [root.as_posix() for root, _ in roots]
    notes = []
    if backend != "pyast":
        try:
            exe, version = find_graphify(graphify_exe)
            nodes, edges = _graphify_graph(roots, exe, cache_dir)
            return CodeGraph("graphify", version, shown, nodes, edges, [f"graphify {version} at {exe}"])
        except GraphifyUnavailable as exc:
            if backend == "graphify":
                raise
            notes.append(f"graphify not used: {exc}")
    nodes, edges, errors = _pyast_graph(roots)
    return CodeGraph("pyast", platform.python_version(), shown, nodes, edges, notes + errors)


def find_graphify(explicit: str | Path | None = None) -> tuple[str, str]:
    """(executable, version) of a usable graphify. Raises GraphifyUnavailable with every reason."""
    candidates = [explicit] if explicit else [DEFAULT_GRAPHIFY, on_path("graphify")]
    reasons = []
    for exe in candidates:
        if exe is None:
            reasons.append("graphify is not on PATH")
            continue
        exe = Path(exe)
        if not exe.is_file():
            reasons.append(f"{exe} not found")
            continue
        version = _graphify_version(exe)
        if version is None:
            reasons.append(f"{exe} did not report a version")
        elif version < MIN_GRAPHIFY:
            reasons.append(f"{exe} is graphify {_dotted_version(version)}, need >= {_dotted_version(MIN_GRAPHIFY)}")
        else:
            return str(exe.resolve()), _dotted_version(version)
    raise GraphifyUnavailable("; ".join(reasons))


def affected(code_graph: CodeGraph, symbol: str, depth: int = 3) -> list[tuple[str, int, str]]:
    """(node_id, depth, via_rel) for nodes that reach symbol over calls/imports/inherits edges.

    symbol is a node id or a unique dotted suffix of one ("discount.required_approval").
    Each node appears once, at its shortest depth; results are sorted by depth, then id.
    """
    start = _find_node(code_graph, symbol)
    sources = defaultdict(list)
    for edge in code_graph.edges:
        if edge["rel"] in AFFECTED_RELATIONS:
            sources[edge["dst"]].append((edge["src"], edge["rel"]))
    seen, frontier, hits = {start}, [start], []
    for level in range(1, depth + 1):
        found = []
        for node in frontier:
            for src, rel in sorted(sources[node]):
                if src not in seen:
                    seen.add(src)
                    found.append((src, level, rel))
        hits.extend(sorted(found))
        frontier = sorted(src for src, _, _ in found)
    return hits


def _find_node(code_graph: CodeGraph, symbol: str) -> str:
    ids = {node["id"] for node in code_graph.nodes}
    if symbol in ids:
        return symbol
    matches = sorted(i for i in ids if i.endswith("." + symbol))
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise KeyError(f"{symbol} is not in the code graph")
    raise ValueError(f"{symbol} is ambiguous: {', '.join(matches[:10])}")


def _roots(paths: str | Path | Sequence[PathSpec]) -> list[tuple[Path, str]]:
    if isinstance(paths, (str, Path)):
        paths = [paths]
    roots = []
    for item in paths:
        path, package = item if isinstance(item, tuple) else (item, None)
        path = Path(path).resolve()
        if not path.is_dir():
            raise ValueError(f"not a directory: {path}")
        root = (path, _package_of(path) if package is None else package)
        if root not in roots:
            roots.append(root)
    return roots


def _package_of(path: Path) -> str:
    """Dotted package of a directory, from the __init__.py files above it; "" for a source root."""
    parts = []
    while (path / "__init__.py").is_file() and path.parent != path:
        parts.append(path.name)
        path = path.parent
    return ".".join(reversed(parts))


# --- graphify backend -------------------------------------------------------------------------


def _graphify_env(out: Path | None = None) -> dict[str, str]:
    env = dict(os.environ, GRAPHIFY_NO_AUTO_REFRESH="1", GRAPHIFY_NO_TIPS="1")
    if out is not None:
        env["GRAPHIFY_OUT"] = str(out)
    return env


def _run(cmd: list[str], env: dict[str, str], timeout: int, cwd: str | Path | None = None):
    return subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
    )


def _graphify_version(exe: Path) -> tuple[int, int, int] | None:
    try:
        proc = _run([str(exe), "--version"], _graphify_env(), timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"^graphify (\d+)\.(\d+)\.(\d+)", proc.stdout or "", re.MULTILINE)
    return tuple(int(g) for g in match.groups()) if match else None


def _dotted_version(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def _graphify_graph(roots: list[tuple[Path, str]], exe: str, cache_dir: str | Path | None):
    with tempfile.TemporaryDirectory(prefix="ontofactory-graphify-") as tmp:
        stage = Path(tmp).resolve() / "src"
        origin = _stage(roots, stage)
        # one output dir per set of roots, so builds of different path sets never share a graph.json
        key = hashlib.sha256(json.dumps([[r.as_posix(), p] for r, p in roots]).encode()).hexdigest()[:12]
        out = Path(cache_dir).resolve() / "graphify-out" / key if cache_dir else Path(tmp) / "graphify-out"
        out.mkdir(parents=True, exist_ok=True)
        graph_file = out / "graph.json"
        graph_file.unlink(missing_ok=True)  # graphify leaves an unchanged graph untouched; never read a stale one
        cmd = [exe, "update", str(stage), "--force", "--no-cluster"]
        try:
            proc = _run(cmd, _graphify_env(out), timeout=GRAPHIFY_TIMEOUT_S, cwd=stage.parent)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GraphifyUnavailable(f"graphify update failed: {exc}") from exc
        if proc.returncode != 0 or not graph_file.is_file():
            tail = (proc.stderr or proc.stdout or "").strip()[-500:]
            raise GraphifyUnavailable(f"graphify update exited {proc.returncode}: {tail}")
        try:
            data = json.loads(graph_file.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise GraphifyUnavailable(f"unreadable {graph_file}: {exc}") from exc
        return _from_graphify(data, origin)


def _stage(roots: list[tuple[Path, str]], stage: Path) -> dict[str, str]:
    """Copy each root's .py files into stage in package layout; returns staged path -> original file."""
    # ponytail: Python files only, the same scope as pyast; copy more suffixes when JS impact matters.
    origin = {}
    for root, package in roots:
        prefix = Path(*package.split(".")) if package else Path()
        for src in pyast.python_files(root):
            rel = (prefix / src.relative_to(root)).as_posix()
            if rel in origin:
                continue
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            origin[rel] = src.resolve().as_posix()
    return origin


def _from_graphify(data: dict, origin: dict[str, str]) -> tuple[list[dict], list[dict]]:
    """Map graphify graph.json (field names as written by graphify 0.9.112) to CodeGraph nodes/edges."""
    links = data.get("links", data.get("edges", []))
    raw = {n["id"]: n for n in data.get("nodes", [])}
    rels = {gid: _relpath(n) for gid, n in raw.items()}
    owner = {e["target"]: e["source"] for e in links if e.get("relation") == "method"}
    ids = {gid: _symbol_id(n, rels[gid], None) or gid for gid, n in raw.items() if gid not in owner}
    for gid, cls in owner.items():  # a method's id needs its class's id
        if gid in raw:
            ids[gid] = _symbol_id(raw[gid], rels[gid], ids.get(cls)) or gid
    nodes = {}
    for gid, n in raw.items():
        nid, kind = ids[gid], _graphify_kind(n, rels[gid])
        label = nid.rsplit(".", 1)[-1] if kind in _SYMBOL_KINDS and nid != gid else n.get("label", gid)
        nodes.setdefault(
            nid,
            {"id": nid, "kind": kind, "label": label, "file": origin.get(rels[gid]), "line": _line(n)},
        )
    edges = {}
    for e in links:
        src, dst = ids.get(e["source"], e["source"]), ids.get(e["target"], e["target"])
        for end in (src, dst):  # an endpoint graphify did not list as a node
            nodes.setdefault(end, {"id": end, "kind": "external", "label": end, "file": None, "line": None})
        _add_edge(edges, src, e.get("relation", ""), dst, e.get("confidence") or "EXTRACTED")
    return _finish(nodes, edges)


def _relpath(node: dict) -> str:
    """graphify's source_file (relative to the scanned directory), posix style; "" when absent."""
    source = node.get("source_file") or ""
    return Path(source).as_posix() if source else ""


def _graphify_kind(node: dict, rel: str) -> str:
    label = node.get("label", "")
    if node.get("external") or not rel:
        return "external"
    if node.get("file_type") == "rationale":
        return "rationale"
    if node.get("_callable_class"):
        return "class"
    if label.endswith("()"):
        return "method" if label.startswith(".") else "function"
    if label.endswith(Path(rel).name):
        return "module"
    return "symbol"


def _symbol_id(node: dict, rel: str, owner_id: str | None) -> str | None:
    """Dotted qualified name of a graphify Python module/class/function/method node, else None."""
    kind = _graphify_kind(node, rel)
    if not rel.endswith(".py") or kind not in _SYMBOL_KINDS:
        return None
    module = pyast.module_name(rel)
    label = node.get("label", "")
    if kind == "module":
        return module
    if kind == "class":
        return f"{module}.{(node.get('metadata') or {}).get('type_path') or label}"
    if kind == "function":
        return f"{module}.{label[:-2]}"
    return f"{owner_id}.{label[1:-2]}" if owner_id else None


def _line(node: dict) -> int | None:
    match = re.fullmatch(r"L(\d+)", node.get("source_location") or "")
    return int(match.group(1)) if match else None


# --- pyast backend ----------------------------------------------------------------------------


def _pyast_graph(roots: list[tuple[Path, str]]) -> tuple[list[dict], list[dict], list[str]]:
    facts, modules = [], set()
    for root, package in roots:
        for module in pyast.index_package(root, package):
            if module.name not in modules:
                modules.add(module.name)
                facts.append(module)
    pyast.link(facts)  # resolve inherited methods across every root
    nodes, edges = {}, {}

    def add(nid: str, kind: str, file: str | None = None, line: int | None = None) -> None:
        label = nid if kind == "external" else nid.rsplit(".", 1)[-1]
        nodes.setdefault(nid, {"id": nid, "kind": kind, "label": label, "file": file, "line": line})

    for module in facts:
        add(module.name, "module", module.path, 1)
        for cls in module.classes:
            add(cls.qualname, "class", module.path, cls.lineno)
            _add_edge(edges, module.name, "contains", cls.qualname)
            for fn in cls.methods:
                add(fn.qualname, "method", module.path, fn.lineno)
                _add_edge(edges, cls.qualname, "method", fn.qualname)
        for fn in module.functions:
            add(fn.qualname, "function", module.path, fn.lineno)
            _add_edge(edges, module.name, "contains", fn.qualname)
    known = set(nodes)

    def ref(name: str) -> str | None:
        """Node id for a referenced dotted name; None when it points inside an indexed module at
        something that is not a symbol (a module-level variable, say). Other names are external."""
        if name in known:
            return name
        parts = name.split(".")
        if not name or any(".".join(parts[:i]) in modules for i in range(1, len(parts))):
            return None
        add(name, "external")
        return name

    for module in facts:
        for imp in module.imports:
            target = ref(imp.module)
            if imp.name is None:
                if target:
                    _add_edge(edges, module.name, "imports", target)
                continue
            if target:
                _add_edge(edges, module.name, "imports_from", target)
            sub = f"{imp.module}.{imp.name}"
            if sub in modules:
                _add_edge(edges, module.name, "imports_from", sub)
            elif sub in known:
                _add_edge(edges, module.name, "imports", sub)
        for cls in module.classes:
            for base in cls.bases:
                if target := ref(base):
                    _add_edge(edges, cls.qualname, "inherits", target)
        for fn in module.all_functions():
            for call in fn.calls:
                if call.target and (target := ref(call.target)):
                    _add_edge(edges, fn.qualname, "calls", target, "INFERRED" if call.inferred else "EXTRACTED")
    errors = [f"pyast could not parse {m.path}: {m.error}" for m in facts if m.error]
    return *_finish(nodes, edges), errors


# --- shared -----------------------------------------------------------------------------------


def _add_edge(edges: dict, src: str, rel: str, dst: str, label: str = "EXTRACTED") -> None:
    """One edge per (src, rel, dst), keeping the most certain confidence label seen."""
    key = (src, rel, dst)
    if key not in edges or _RANK.get(label, 9) < _RANK.get(edges[key], 9):
        edges[key] = label


def _finish(nodes: dict[str, dict], edges: dict) -> tuple[list[dict], list[dict]]:
    return (
        [nodes[nid] for nid in sorted(nodes)],
        [{"src": s, "rel": r, "dst": d, "confidence_label": c} for (s, r, d), c in sorted(edges.items())],
    )
