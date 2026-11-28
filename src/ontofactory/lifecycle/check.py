"""`ontofactory check`: the seven rules verify runs on base..verified head (gates/MISSION.md, phase 2).

The rules read the change between two commits from git objects, the code graph and the ontology at the head as
replay.Inputs builds them (so replay's --graph and --ontology replace them here too), the head's config and the item's
spec at the head. A rule fired when it has findings. A rule that does not apply to the item's lane has none: B1 and
R-GUARD apply in the proof lane, R-MONEY and R-ACCESS in the test lane, the other three in both.

  B1        framework calls (frappe.*, erpnext.*) in changed functions that no trusted entry of the item's
            contracts.py names in its guards; frappe._, frappe.throw and frappe._dict are left out
  B2        changed Python modules that the item's build-plan.md names by neither path nor dotted module, test files
            left out; a package's __init__.py counts as named when the plan names a path in its folder
  B3        changed functions no test reaches: through calls, through DocEvent dispatch (a test module that names a
            DocType as a string reaches the handlers of its events, from the ontology's handles edges) or as an
            after_install hook or patches.txt module, which the test site runs when it installs and migrates
  R-COPY    a new or changed field on a submittable DocType that does not set no_copy and allow_on_submit
            explicitly, and an intent.md that does not state Duplicate and Amend behaviour when there is one
  R-MONEY   changed functions that read or write a Currency or Percent field (the ontology's typed field edges), or a
            field [ontology] money_fields lists, matched by field name in the function's own code
  R-ACCESS  changed DocPerm rows, a new or changed field with permlevel above 0, changed has_permission or
            permission_query_conditions hooks and the functions they name, and changed functions that call the
            framework's get_roles, has_role or only_for (from the code graph, as B1 reads calls)
  R-GUARD   trusted guards values that are no Symbol, DocEvent, DocType or Field id of the ontology, leaving out a
            node only a spec made (a prose guard is flagged)

Changed functions are the module-level functions and methods under [ontology] graph_paths, outside test modules
(test_*.py), whose AST (line numbers left out) differs from the base's, named by their code graph ids. Fields come
from DocType JSON and custom_field fixtures under doctype_sources and from literal create_custom_fields calls under
code_paths; which DocTypes are submittable, which flags a field states, and which typed fields a function reads and
writes come from the ontology, and what a function calls from the code graph. So --ontology <empty> takes away only
what the ontology supplies. On an empty change (head equal to base) only R-GUARD can fire.
"""

from __future__ import annotations

import ast
import json
import re
from functools import cached_property
from pathlib import Path, PurePosixPath

from .. import pyast
from ..ast_index import _package_of
from ..config import CHECK_RULES
from ..ontology import frappe
from ..ontology.build import read_contracts
from ..ontology.query import _props
from .integrity import diff as _diff, test_side
from .replay import SHA, checkout

CHECK_RULE_VERSION = 1
LANES = {"B1": ("proof",), "B2": ("proof", "test"), "B3": ("proof", "test"), "R-COPY": ("proof", "test"),
         "R-MONEY": ("test",), "R-ACCESS": ("test",), "R-GUARD": ("proof",)}
FRAMEWORK = ("frappe", "erpnext")
IGNORED_CALLS = frozenset({"frappe._", "frappe.throw", "frappe._dict"})
ACCESS_CALLS = frozenset({"get_roles", "has_role", "only_for"})
MONEY_TYPES = frozenset({"Currency", "Percent"})
PERMISSION_HOOKS = ("has_permission", "permission_query_conditions")
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def run(inputs, base: str, head: str, item: str, lane: str | None) -> dict[str, list[str]]:
    """{rule: findings} for every check rule on base..head of `item` in `lane`; inputs is a replay.Inputs."""
    for sha in (base, head):
        if not (isinstance(sha, str) and SHA.fullmatch(sha)):
            raise ValueError(f"{sha!r} is not a 40-hex commit")
    found: dict[str, list[str]] = {rule: [] for rule in CHECK_RULES}
    applies = [rule for rule in CHECK_RULES if lane in LANES[rule]]
    files = _diff(inputs.repo, base, head) if applies and base != head else []
    if files or "R-GUARD" in applies:
        change = _Change(inputs, base, head, item, files)
        for rule in applies:
            found[rule] = RULES[rule](change)
    return found


class _Change:
    """What the rules read about one change: its files, the trees at base and head, and the inputs at the head."""

    def __init__(self, inputs, base: str, head: str, item: str, files: list[tuple[str, str]]) -> None:
        at = inputs.at(head)
        self.inputs, self.base, self.files = inputs, base, files
        self.tree, self.config, self.onto, self.graph = Path(at.tree), at.config, at.ontology, at.graph
        self.spec_rel = f"{self.config.pdd.specs_dir.strip('/')}/{item}"
        self.spec = self.tree / self.spec_rel

    @cached_property
    def old(self) -> Path:
        """The base's tree, written from git objects once."""
        dest = Path(self.inputs.workdir) / f"{self.base}-base"
        if not dest.is_dir():
            checkout(self.inputs.repo, self.base, dest)
        return dest

    def roots(self, key: str) -> list[tuple[str, ...]]:
        """Path parts of the [ontology] `key` directories in the repository. Replay names the untracked upstream
        snapshot by an absolute path, and it is never part of a change."""
        return [PurePosixPath(Path(p).as_posix()).parts for p in getattr(self.config.ontology, key)
                if not Path(p).is_absolute()]

    @cached_property
    def packages(self) -> list[tuple[tuple[str, ...], str]]:
        """(path parts, package) of each graph_paths directory, the package found as the code graph finds it."""
        return [(parts, _package_of(self.tree.joinpath(*parts).resolve())) for parts in self.roots("graph_paths")
                if self.tree.joinpath(*parts).is_dir()]

    @cached_property
    def modules(self) -> list[tuple[str, str]]:
        """(path, dotted module) of each changed Python file under graph_paths, outside test modules (test_*.py)."""
        found = []
        for status, path in self.files:
            parts = PurePosixPath(path).parts
            if status == "D" or not path.endswith(".py") or parts[-1].startswith("test_"):
                continue
            for root, package in self.packages:
                if parts[:len(root)] == root:
                    found.append((path, pyast.module_name(PurePosixPath(*parts[len(root):]), package)))
                    break
        return found

    @cached_property
    def functions(self) -> list[str]:
        """Changed functions and methods outside test modules, by their code graph ids."""
        found = set()
        for path, module in self.modules:
            before = _defs(self.old / path, module)
            found |= {q for q, body in _defs(self.tree / path, module).items() if before.get(q) != body}
        return sorted(found)

    @cached_property
    def access(self) -> dict[str, tuple[set[str], set[str]]]:
        """{changed function: (attribute names it reads, attribute names it writes)} on its parameters and the child
        rows it loops over, read with pyast from the head's code alone: no code graph and no ontology."""
        changed, found = set(self.functions), {}
        for path, module in self.modules:
            try:
                facts = pyast.parse_file(self.tree / path, module)
            except (OSError, SyntaxError, ValueError, RecursionError):
                continue
            for fn in facts.all_functions():
                if fn.qualname in changed:
                    found[fn.qualname] = (set().union(*fn.reads.values()), set().union(*fn.writes.values()))
        return found

    @cached_property
    def callees(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for edge in getattr(self.graph, "edges", None) or []:
            if edge.get("rel") == "calls":
                found.setdefault(edge["src"], set()).add(edge["dst"])
        return found

    @cached_property
    def trusted(self) -> list[dict]:
        """The trusted entries of the item's contracts.py, read with ast."""
        path = self.spec / "contracts.py"
        try:
            return read_contracts(path)["trusted"] if path.is_file() else []
        except (SyntaxError, ValueError, RecursionError):
            return []

    def spec_text(self, name: str) -> str:
        path = self.spec / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    @cached_property
    def fields(self) -> list[tuple[str, str]]:
        """(DocType, fieldname) of each field the change adds or changes."""
        now, before = self._fields(self.tree), self._fields(self.old)
        return sorted(key for key, field in now.items() if before.get(key) != field)

    def _fields(self, tree: Path) -> dict[tuple[str, str], dict]:
        sources, code = self.roots("doctype_sources"), self.roots("code_paths")
        found: dict[tuple[str, str], dict] = {}
        for _, path in self.files:
            file = tree / path
            if not file.is_file():
                continue
            try:
                if _under(path, sources) and _doctype_json(path):
                    rows = (frappe.read_doctype(file) or {}).get("fields", [])
                elif _under(path, sources) and PurePosixPath(path).parts[-2:] == ("fixtures", "custom_field.json"):
                    rows = frappe.read_custom_fields(file)
                elif _under(path, code) and path.endswith(".py"):
                    rows = frappe.read_custom_field_calls(file)["fields"]
                else:
                    continue
            except (ValueError, SyntaxError, RecursionError):  # the ontology build reports what does not read
                continue
            found |= {(f["doctype"], f["fieldname"]): {k: v for k, v in f.items() if k != "line"} for f in rows}
        return found

    @cached_property
    def reached(self) -> set[str]:
        """What the tests reach: test functions, the handlers of the DocEvents on DocTypes a test module names (and of
        "*" events), after_install hooks and the execute of each patches.txt module, and everything they call."""
        nodes = getattr(self.graph, "nodes", None) or []
        modules = {n["id"] for n in nodes if n.get("kind") == "module"}
        seen = {n["id"] for n in nodes if n.get("kind") in ("function", "method")
                and _module_of(n["id"], modules).rsplit(".", 1)[-1].startswith("test_")}
        named: set[str] = set()
        for root, _ in self.packages:
            folder = self.tree.joinpath(*root)
            seen |= set(_paths(frappe.read_hook(folder / "hooks.py", "after_install")))
            seen |= {f"{module}.execute" for module in _patches(folder / "patches.txt")}
            for path in pyast.python_files(folder):
                if path.name.startswith("test_"):
                    named |= {s for s in _strings(path) if f"DocType:{s}" in self.onto.nodes}
        for event in self.onto.nodes_of("DocEvent"):
            if named and event["props"].get("doctype") in (*named, "*"):
                seen |= {e["src"].split(":", 1)[1] for e in self.onto.inn(event["id"], "handles")}
        todo = list(seen)
        while todo:
            for callee in self.callees.get(todo.pop(), ()):
                if callee not in seen:
                    seen.add(callee)
                    todo.append(callee)
        return seen

    @cached_property
    def hooked(self) -> set[str]:
        """The functions has_permission and permission_query_conditions name in the head's hooks.py."""
        return {p for root, _ in self.packages for name in PERMISSION_HOOKS
                for p in _paths(frappe.read_hook(self.tree.joinpath(*root) / "hooks.py", name))}


def _b1(c: _Change) -> list[str]:
    guards = [t["guards"].replace(":", ".") for t in c.trusted]
    return [f"{fn} calls {target}, and no trusted entry in {c.spec_rel}/contracts.py names it"
            for fn in c.functions for target in sorted(c.callees.get(fn, ()))
            if target.split(".")[0] in FRAMEWORK and target not in IGNORED_CALLS
            and not any(re.search(rf"(?<![\w.]){re.escape(target)}(?!\w|\.\w)", g) for g in guards)]


def _b2(c: _Change) -> list[str]:
    """Changed modules the plan does not name. Test files are left out (verify itself asks the fix agent for a test
    the plan never named), and a package's __init__.py counts as named when the plan names a path in its folder."""
    plan = c.spec_text("build-plan.md").replace("\\", "/")  # agents on Windows write larkspur\setup\x.py
    specs = [PurePosixPath(c.config.pdd.specs_dir.strip("/")).parts]

    def named(path: str) -> bool:
        folder = path.removesuffix("__init__.py") if PurePosixPath(path).name == "__init__.py" else None
        return bool(re.search(rf"(?<![\w/.-]){re.escape(path)}(?![\w/-])", plan)
                    or re.search(rf"(?<![\w.]){re.escape(pyast.module_name(path))}(?!\w)", plan)
                    or (folder and re.search(rf"(?<![\w/.-]){re.escape(folder)}", plan)))

    return [f"{path} changed, and {c.spec_rel}/build-plan.md names it by neither path nor module"
            for _, path in c.files if path.endswith(".py") and not _under(path, specs) and not test_side(path)
            and not named(path)]


def _b3(c: _Change) -> list[str]:
    return [f"{fn}: no test reaches it through calls, DocEvent dispatch, after_install or patches.txt"
            for fn in c.functions if fn not in c.reached]


def _r_copy(c: _Change) -> list[str]:
    found, submittable = [], []
    for doctype, fieldname in c.fields:
        if not _props(c.onto, f"DocType:{doctype}").get("is_submittable"):
            continue
        submittable.append(f"{doctype}.{fieldname}")
        props = _props(c.onto, f"Field:{doctype}.{fieldname}")
        missing = [flag for flag in ("no_copy", "allow_on_submit") if flag not in props]
        if missing:
            found.append(f"{doctype}.{fieldname} is on submittable {doctype} and does not set "
                         f"{' or '.join(missing)} explicitly")
    intent = c.spec_text("intent.md")
    if submittable and not (re.search(r"\bduplicat", intent, re.I) and re.search(r"\bamend", intent, re.I)):
        found.append(f"{c.spec_rel}/intent.md does not state Duplicate and Amend behaviour for {', '.join(submittable)}")
    return found


def _r_money(c: _Change) -> list[str]:
    """Currency and Percent fields a changed function reads or writes, from the ontology's typed field edges; and
    the fields [ontology] money_fields lists, matched by field name in the function's own code (Change.access), so a
    money-list hit needs no ontology and an empty one leaves it in place."""
    listed: dict[str, list[str]] = {}
    for entry in c.config.ontology.money_fields:
        listed.setdefault(entry.rsplit(".", 1)[-1], []).append(entry)
    found = []
    for fn in c.functions:
        for rel, verb in (("readsField", "reads"), ("writesField", "writes")):
            for edge in c.onto.out(f"Symbol:{fn}", rel):
                field, kind = edge["dst"].split(":", 1)[1], _props(c.onto, edge["dst"]).get("fieldtype")
                if kind in MONEY_TYPES:
                    found.append(f"{fn} {verb} {field}, a {kind} field")
        for verb, names in zip(("reads", "writes"), c.access.get(fn, (set(), set()))):
            found += [f"{fn} {verb} {name}, which [ontology] money_fields lists as {' and '.join(listed[name])}"
                      for name in sorted(names) if name in listed]
    return found


def _r_access(c: _Change) -> list[str]:
    sources = c.roots("doctype_sources")
    found = [f"{path}: its DocPerm rows changed" for _, path in c.files
             if _under(path, sources) and _doctype_json(path) and _perms(c.old / path) != _perms(c.tree / path)]
    for doctype, fieldname in c.fields:
        level = _props(c.onto, f"Field:{doctype}.{fieldname}").get("permlevel")
        if _level(level) > 0:
            found.append(f"{doctype}.{fieldname} has permlevel {level}")
    found += [f"{path}: {name} changed" for _, path in c.files if PurePosixPath(path).name == "hooks.py"
              for name in PERMISSION_HOOKS if frappe.read_hook(c.old / path, name) != frappe.read_hook(c.tree / path, name)]
    for fn in c.functions:  # role calls from the code graph, as B1 reads calls: only --graph takes them away
        found += [f"{fn} is a permission hook"] if fn in c.hooked else []
        found += [f"{fn} calls {target}" for target in sorted(c.callees.get(fn, ()))
                  if target.split(".")[0] in FRAMEWORK and target.rsplit(".", 1)[-1] in ACCESS_CALLS]
    return found


def _r_guard(c: _Change) -> list[str]:
    found = []
    for entry in c.trusted:
        guards = entry["guards"].strip()
        ids = (f"Symbol:{guards.replace(':', '.')}", f"DocEvent:{guards}", f"DocType:{guards}", f"Field:{guards}")
        if not any(_known(c.onto, nid) for nid in ids):
            found.append(f"{entry['id']} guards {guards!r}, which names no Symbol, DocEvent, DocType or Field of the "
                         "ontology")
    return found


RULES = {"B1": _b1, "B2": _b2, "B3": _b3, "R-COPY": _r_copy, "R-MONEY": _r_money, "R-ACCESS": _r_access,
         "R-GUARD": _r_guard}


def _defs(path: Path, module: str) -> dict[str, str]:
    """{code graph id: AST dump} of the module-level functions and methods in a file, named as pyast names them;
    {} when it is missing or does not parse. The dump has no line numbers, so a function that only moved is the same."""
    try:
        tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError):
        return {}
    found = {}
    for stmt in pyast._flat(tree.body):
        if isinstance(stmt, _DEFS):
            found[f"{module}.{stmt.name}"] = ast.dump(stmt)
        elif isinstance(stmt, ast.ClassDef):
            found |= {f"{module}.{stmt.name}.{s.name}": ast.dump(s) for s in stmt.body if isinstance(s, _DEFS)}
    return found


def _under(path: str, roots: list[tuple[str, ...]]) -> bool:
    parts = PurePosixPath(path).parts
    return any(parts[:len(root)] == root for root in roots)


def _doctype_json(path: str) -> bool:
    """<module>/doctype/<name>/<name>.json, where Frappe keeps a DocType's metadata."""
    parts = PurePosixPath(path).parts
    return len(parts) >= 3 and parts[-3] == "doctype" and parts[-1] == f"{parts[-2]}.json"


def _module_of(node: str, modules: set[str]) -> str:
    """The longest dotted prefix of a code graph id that is one of the graph's modules."""
    parts = node.split(".")
    return next((m for i in range(len(parts) - 1, 0, -1) if (m := ".".join(parts[:i])) in modules), "")


def _strings(path: Path) -> set[str]:
    """The string constants of a Python file; none when it does not parse."""
    try:
        tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError):
        return set()
    return {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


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


def _level(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _known(onto, nid: str) -> bool:
    """A node the ontology has from code or metadata; a Symbol build.target made for a spec alone does not count."""
    node = onto.nodes.get(nid)
    return node is not None and not node["prov"].get("source", "").startswith("spec")
