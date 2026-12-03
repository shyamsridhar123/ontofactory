"""`ontofactory check`: the seven rules verify runs on base..verified head (gates/MISSION.md, phase 2).

The rules read the change between two commits from git objects, the code graph and the ontology at the head as
replay.Inputs builds them (so replay's --graph and --ontology replace them here too), the head's config and the item's
spec at the head. A rule fired when it has findings. A rule that does not apply to the item's lane has none: B1 and
R-GUARD apply in the proof lane, R-MONEY and R-ACCESS in the test lane, the other three in both.

What only a framework states comes from the adapters the head's config enables (ontofactory.adapters): its packages,
its test modules, what its test environment runs by itself, which fields a change adds, and its access declarations
and hooks. Findings name things in the first enabled adapter's words.

  B1        calls to the framework (the adapters' packages and [ontology] framework_packages) in changed functions that
            no trusted entry of the item's contracts.py names in its guards; the adapters' ignored calls are left out
  B2        changed Python modules that the item's build-plan.md names by neither path nor dotted module, test files
            left out; a package's __init__.py counts as named when the plan names a path in its folder
  B3        changed functions no test reaches: from the functions of test modules, the handlers of events on entities
            a test module mentions, the classes that serve an entry point it mentions, and what the framework runs by
            itself, through calls
  R-COPY    a new or changed field on a lockable entity that does not set copy_off and edit_after_lock explicitly,
            and an intent.md that does not state the copy behaviour, where an adapter's words give its patterns
  R-MONEY   changed functions that read or write a money or percent field (the ontology's typed field edges), or a
            field [ontology] money_fields lists, matched by field name in the function's own code
  R-ACCESS  the adapters' changed access declarations, a new or changed field with an access level above 0, changed
            permission hooks and the functions they name, and changed functions that call an access check: a framework
            callee the adapters name, an [ontology] access_calls function, or a method the adapters name
  R-GUARD   trusted guards values that are no Symbol, Event, Entity or Field id of the ontology, leaving out a node only
            a spec made (a prose guard is flagged)

Changed functions are the module-level functions and methods under [ontology] graph_paths, outside test modules, whose
AST (line numbers left out) differs from the base's, named by their code graph ids. Which entities are lockable, which
flags a field states, and which typed fields a function reads and writes come from the ontology, and what a function
calls from the code graph. So --ontology <empty> takes away only what the ontology supplies. On an empty change (head
equal to base) only R-GUARD can fire.
"""

from __future__ import annotations

import ast
import re
from functools import cached_property
from pathlib import Path, PurePosixPath

from .. import adapters, pyast
from ..ast_index import _package_of
from ..config import CHECK_RULES
from ..ontology.build import read_contracts
from ..ontology.query import _props
from .integrity import diff as _diff, test_side
from .replay import SHA, checkout

CHECK_RULE_VERSION = 1
LANES = {"B1": ("proof",), "B2": ("proof", "test"), "B3": ("proof", "test"), "R-COPY": ("proof", "test"),
         "R-MONEY": ("test",), "R-ACCESS": ("test",), "R-GUARD": ("proof",)}
MONEY = frozenset({"money", "percent"})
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
        self.adapters = adapters.enabled(self.config)
        self.words = adapters.words(self.config)
        self.framework = {*(p for a in self.adapters for p in a.framework), *self.config.ontology.framework_packages}

    @cached_property
    def old(self) -> Path:
        """The base's tree, written from git objects once."""
        dest = Path(self.inputs.workdir) / f"{self.base}-base"
        if not dest.is_dir():
            checkout(self.inputs.repo, self.base, dest)
        return dest

    def roots(self, key: str) -> list[tuple[str, ...]]:
        """Path parts of the [ontology] `key` directories in the repository, key being code_paths, graph_paths or a
        key an adapter owns. Replay names the untracked upstream snapshot by an absolute path, and it is never part of
        a change."""
        ontology = self.config.ontology
        paths = ontology.settings.get(key, []) if key in adapters.owned_keys() else getattr(ontology, key)
        return [PurePosixPath(Path(p).as_posix()).parts for p in paths if not Path(p).is_absolute()]

    def under(self, path: str, key: str) -> bool:
        """Whether the changed file path lies under one of the [ontology] `key` directories."""
        return _under(path, self.roots(key))

    def test_module(self, stem: str) -> bool:
        """A test module by the enabled adapters' patterns; pytest's test_*.py when none is enabled."""
        return any(a.test_module(stem) for a in self.adapters or [adapters.Adapter()])

    @cached_property
    def packages(self) -> list[tuple[tuple[str, ...], str]]:
        """(path parts, package) of each graph_paths directory, the package found as the code graph finds it."""
        return [(parts, _package_of(self.tree.joinpath(*parts).resolve())) for parts in self.roots("graph_paths")
                if self.tree.joinpath(*parts).is_dir()]

    @cached_property
    def modules(self) -> list[tuple[str, str]]:
        """(path, dotted module) of each changed Python file under graph_paths, outside test modules."""
        found = []
        for status, path in self.files:
            parts = PurePosixPath(path).parts
            if status == "D" or not path.endswith(".py") or self.test_module(PurePosixPath(path).stem):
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
    def facts(self) -> dict[str, pyast.FunctionFacts]:
        """{changed function: its pyast facts}, read from the head's code alone with the enabled adapters' idioms:
        no code graph and no ontology."""
        changed, found = set(self.functions), {}
        for path, module in self.modules:
            try:
                facts = pyast.parse_file(self.tree / path, module, adapters.idioms(self.adapters))
            except (OSError, SyntaxError, ValueError, RecursionError):
                continue
            found |= {fn.qualname: fn for fn in facts.all_functions() if fn.qualname in changed}
        return found

    @cached_property
    def access(self) -> dict[str, tuple[set[str], set[str]]]:
        """{changed function: (attribute names it reads, attribute names it writes)} on its parameters and the child
        rows it loops over."""
        return {q: (set().union(*fn.reads.values()), set().union(*fn.writes.values())) for q, fn in self.facts.items()}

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
        """(entity key, fieldname) of each field the change adds or alters, as the adapters read them."""
        return sorted(set().union(*(a.changed_fields(self) for a in self.adapters)))

    @cached_property
    def reached(self) -> set[str]:
        """What the tests reach: the functions of test modules; the handlers of the events on entities a test module
        mentions (and of "*" events); the methods of each class that serves an entry point a test module mentions, and
        of its project base classes; what the framework runs by itself; and everything they call."""
        nodes = getattr(self.graph, "nodes", None) or []
        modules = {n["id"] for n in nodes if n.get("kind") == "module"}
        seen = {n["id"] for n in nodes if n.get("kind") in ("function", "method")
                and self.test_module(_module_of(n["id"], modules).rsplit(".", 1)[-1])}
        mentioned: set[str] = set()
        for root, _ in self.packages:
            for path in pyast.python_files(self.tree.joinpath(*root)):
                if self.test_module(path.stem):
                    mentioned |= {m for a in self.adapters for m in a.mentions(path, self.onto)}
        named = {m.split(":", 1)[1] for m in mentioned if m.startswith("Entity:")}
        for event in self.onto.nodes_of("Event"):
            if named and event["props"].get("entity") in (*named, "*"):
                seen |= {e["src"].split(":", 1)[1] for e in self.onto.inn(event["id"], "handles")}
        seen |= self.served({m for m in mentioned if m.startswith("EntryPoint:")})
        for adapter in self.adapters:
            seen |= adapter.reach_roots(self)
        todo = list(seen)
        while todo:
            for callee in self.callees.get(todo.pop(), ()):
                if callee not in seen:
                    seen.add(callee)
                    todo.append(callee)
        return seen

    def served(self, entry_points: set[str]) -> set[str]:
        """The functions that serve these EntryPoint ids, and the methods of the classes that serve them and of their
        base classes in the code graph."""
        edges = getattr(self.graph, "edges", None) or []
        bases: dict[str, set[str]] = {}
        methods: dict[str, set[str]] = {}
        for edge in edges:
            if edge.get("rel") == "inherits":
                bases.setdefault(edge["src"], set()).add(edge["dst"])
            elif edge.get("rel") == "method":
                methods.setdefault(edge["src"], set()).add(edge["dst"])
        found, todo = set(), [e["src"].split(":", 1)[1] for ep in sorted(entry_points)
                              for e in self.onto.inn(ep, "serves")]
        classes: set[str] = set()
        while todo:
            name = todo.pop()
            if name in classes:
                continue
            classes.add(name)
            todo += bases.get(name, ())
        for name in classes:
            found |= methods.get(name, set()) or {name}
        return found

    @cached_property
    def access_changes(self) -> tuple[list[str], list[str], set[str]]:
        declared, hooks, hooked = [], [], set()
        for adapter in self.adapters:
            d, h, f = adapter.access_changes(self)
            declared, hooks, hooked = declared + d, hooks + h, hooked | f
        return declared, hooks, hooked


def _b1(c: _Change) -> list[str]:
    guards = [t["guards"].replace(":", ".") for t in c.trusted]
    ignored = frozenset().union(*(a.ignored_calls for a in c.adapters))
    return [f"{fn} calls {target}, and no trusted entry in {c.spec_rel}/contracts.py names it"
            for fn in c.functions for target in sorted(c.callees.get(fn, ()))
            if target.split(".")[0] in c.framework and target not in ignored
            and not any(re.search(rf"(?<![\w.]){re.escape(target)}(?!\w|\.\w)", g) for g in guards)]


def _b2(c: _Change) -> list[str]:
    """Changed modules the plan does not name. Test files are left out (verify itself asks the fix agent for a test
    the plan never named), by verify's pattern and by the enabled adapters' test module patterns, and a package's
    __init__.py counts as named when the plan names a path in its folder."""
    plan = c.spec_text("build-plan.md").replace("\\", "/")  # agents on Windows write app\setup\x.py
    specs = [PurePosixPath(c.config.pdd.specs_dir.strip("/")).parts]

    def named(path: str) -> bool:
        folder = path.removesuffix("__init__.py") if PurePosixPath(path).name == "__init__.py" else None
        return bool(re.search(rf"(?<![\w/.-]){re.escape(path)}(?![\w/-])", plan)
                    or re.search(rf"(?<![\w.]){re.escape(pyast.module_name(path))}(?!\w)", plan)
                    or (folder and re.search(rf"(?<![\w/.-]){re.escape(folder)}", plan)))

    return [f"{path} changed, and {c.spec_rel}/build-plan.md names it by neither path nor module"
            for _, path in c.files if path.endswith(".py") and not _under(path, specs) and not test_side(path)
            and not c.test_module(PurePosixPath(path).stem) and not named(path)]


def _b3(c: _Change) -> list[str]:
    return [f"{fn}: no test reaches it through {c.words['reach']}" for fn in c.functions if fn not in c.reached]


def _r_copy(c: _Change) -> list[str]:
    w, found, lockable = c.words, [], []
    for entity, fieldname in c.fields:
        if not _props(c.onto, f"Entity:{entity}").get("lockable"):
            continue
        lockable.append(f"{entity}.{fieldname}")
        props = _props(c.onto, f"Field:{entity}.{fieldname}")
        missing = [w[flag] for flag in ("copy_off", "edit_after_lock") if flag not in props]
        if missing:
            found.append(f"{entity}.{fieldname} is on {w['lockable']} {entity} and does not set "
                         f"{' or '.join(missing)} explicitly")
    intent, patterns = c.spec_text("intent.md"), w["copy_intent"].splitlines()
    if lockable and patterns and not all(re.search(p, intent, re.I) for p in patterns):
        found.append(f"{c.spec_rel}/intent.md does not state {w['copy_ops']} behaviour for {', '.join(lockable)}")
    return found


def _r_money(c: _Change) -> list[str]:
    """Money and percent fields a changed function reads or writes, from the ontology's typed field edges; and
    the fields [ontology] money_fields lists, matched by field name in the function's own code (Change.access), so a
    money-list hit needs no ontology and an empty one leaves it in place."""
    listed: dict[str, list[str]] = {}
    for entry in c.config.ontology.money_fields:
        listed.setdefault(entry.rsplit(".", 1)[-1], []).append(entry)
    found = []
    for fn in c.functions:
        for rel, verb in (("readsField", "reads"), ("writesField", "writes")):
            for edge in c.onto.out(f"Symbol:{fn}", rel):
                props = _props(c.onto, edge["dst"])
                if props.get("semtype") in MONEY:
                    found.append(f"{fn} {verb} {edge['dst'].split(':', 1)[1]}, a {props.get('fieldtype')} field")
        for verb, names in zip(("reads", "writes"), c.access.get(fn, (set(), set()))):
            found += [f"{fn} {verb} {name}, which [ontology] money_fields lists as {' and '.join(listed[name])}"
                      for name in sorted(names) if name in listed]
    return found


def _r_access(c: _Change) -> list[str]:
    declared, hooks, hooked = c.access_changes
    found = list(declared)
    for entity, fieldname in c.fields:
        level = _props(c.onto, f"Field:{entity}.{fieldname}").get("access_level")
        if _level(level) > 0:
            found.append(f"{entity}.{fieldname} has {c.words['access_level']} {level}")
    found += hooks
    calls = frozenset().union(*(a.access_calls for a in c.adapters))
    methods = frozenset().union(*(a.access_methods for a in c.adapters))
    listed = set(c.config.ontology.access_calls)
    for fn in c.functions:  # role calls from the code graph, as B1 reads calls: only --graph takes them away
        found += [f"{fn} is a permission hook"] if fn in hooked else []
        names = {t for t in c.callees.get(fn, ()) if t in listed
                 or (t.split(".")[0] in c.framework and t.rsplit(".", 1)[-1] in calls)}
        names |= {call.expr for call in getattr(c.facts.get(fn), "calls", ()) if "." in call.expr
                  and call.expr.rsplit(".", 1)[-1] in methods}
        found += [f"{fn} calls {name}" for name in sorted(names)]
    return found


def _r_guard(c: _Change) -> list[str]:
    found, w = [], c.words
    for entry in c.trusted:
        guards = entry["guards"].strip()
        ids = (f"Symbol:{guards.replace(':', '.')}", f"Event:{guards}", f"Entity:{guards}", f"Field:{guards}")
        if not any(_known(c.onto, nid) for nid in ids):
            found.append(f"{entry['id']} guards {guards!r}, which names no Symbol, {w['Event']}, {w['Entity']} or "
                         "Field of the ontology")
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


def _module_of(node: str, modules: set[str]) -> str:
    """The longest dotted prefix of a code graph id that is one of the graph's modules."""
    parts = node.split(".")
    return next((m for i in range(len(parts) - 1, 0, -1) if (m := ".".join(parts[:i])) in modules), "")


def _level(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _known(onto, nid: str) -> bool:
    """A node the ontology has from code or a declaration; a Symbol build.target made for a spec alone does not
    count."""
    node = onto.nodes.get(nid)
    return node is not None and not node["prov"].get("source", "").startswith("spec")
