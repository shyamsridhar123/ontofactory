"""Stdlib ast facts for Python modules: symbols, line ranges, imports, calls, parameter field access.

Qualified names are dotted: package.module.func and package.module.Class.method. Calls are
resolved best effort through module-level definitions, absolute and relative imports,
function-level imports, self/cls methods (inherited ones too, across the facts given to link())
and super(). Calls on computed callees such as x[0]() or f()() are not recorded. Nested defs are
not symbols of their own: a nested function's calls and field access count toward the function
that encloses it, and classes nested in a class body are skipped.

Field access is tracked on parameters and on child-row loop variables: `for row in doc.items`, either with
`or <default>`, makes row a row of doc's items table. Idioms add the accessors a framework uses: calls that read or
write a field named by their first argument, calls that end a chain of rows, and getattr and setattr. Each call
records which of those names it passes as an argument, so a caller that knows doc's entity can follow it into the
helper.
"""

from __future__ import annotations

import ast
import os
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

_SKIP_DIRS = {"__pycache__", "node_modules"}
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_BLOCKS = (ast.If, ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)


@dataclass(frozen=True)
class Idioms:
    """How a framework names a field in code, beyond plain attribute access and `for r in obj.rel` loops."""

    read_calls: frozenset[str] = frozenset()  # obj.get("f") reads f
    write_calls: frozenset[str] = frozenset()  # obj.set("f", v) writes f
    row_calls: frozenset[str] = frozenset()  # for r in obj.rel.all(): r is a row of rel; chains allowed
    builtin_access: bool = False  # getattr(obj, "f") reads f; setattr(obj, "f", v) writes f


@dataclass
class Call:
    expr: str  # callee as written: "audit.record", "self.check", "super().validate"
    line: int
    target: str | None = None  # best-effort dotted name of the callee
    inferred: bool = False  # callee assumed to live on a base class outside the indexed facts
    passes: dict[int | str, str] = field(default_factory=dict)  # argument position or keyword -> name passed


@dataclass
class Import:
    module: str  # absolute dotted module
    name: str | None  # "x" for "from module import x", "*" for a star import, None for "import module"
    alias: str  # name bound in the importing scope, "" for a star import
    line: int


@dataclass
class FunctionFacts:
    qualname: str
    module: str
    cls: str | None  # qualified name of the owning class, for methods
    params: list[str]
    lineno: int
    end_lineno: int
    self_param: str | None = None  # first parameter of a method that is not a staticmethod
    calls: list[Call] = field(default_factory=list)
    reads: dict[str, set[str]] = field(default_factory=dict)  # parameter or row variable -> attributes read
    writes: dict[str, set[str]] = field(default_factory=dict)  # parameter or row variable -> attributes written
    positional: int = 0  # how many of params take positional arguments
    rows: dict[str, tuple[str, str]] = field(default_factory=dict)  # row variable -> (name it iterates, table)

    @property
    def name(self) -> str:
        return self.qualname.rsplit(".", 1)[-1]


@dataclass
class ClassFacts:
    qualname: str
    module: str
    bases: list[str]  # dotted base classes; bases that do not resolve (object, Generic[T]) are left out
    lineno: int
    end_lineno: int
    methods: list[FunctionFacts] = field(default_factory=list)


@dataclass
class ModuleFacts:
    name: str
    path: str
    imports: list[Import] = field(default_factory=list)
    classes: list[ClassFacts] = field(default_factory=list)
    functions: list[FunctionFacts] = field(default_factory=list)  # module-level functions
    error: str | None = None  # why the file could not be read or parsed

    def all_functions(self) -> Iterator[FunctionFacts]:
        yield from self.functions
        for cls in self.classes:
            yield from cls.methods


def parse_file(path: str | Path, module_name: str, idioms: Idioms = Idioms()) -> ModuleFacts:
    """Facts for one file, its field access read with idioms. Raises OSError, SyntaxError or ValueError when it
    cannot be parsed."""
    path = Path(path)
    tree = ast.parse(path.read_bytes(), filename=str(path))
    facts = ModuleFacts(module_name, path.resolve().as_posix())
    is_package = path.name == "__init__.py"
    scope: dict[str, str] = {}  # module-level name -> dotted name it is bound to
    defs = []
    for stmt in _flat(tree.body):
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            for imp, bound in _imports(stmt, module_name, is_package):
                facts.imports.append(imp)
                if imp.alias:
                    scope[imp.alias] = bound
        elif isinstance(stmt, (*_DEFS, ast.ClassDef)):
            scope[stmt.name] = f"{module_name}.{stmt.name}"
            defs.append(stmt)
    for node in defs:
        if isinstance(node, ast.ClassDef):
            facts.classes.append(_class(node, facts, scope, is_package, idioms))
        else:
            facts.functions.append(_function(node, facts, None, scope, is_package, idioms))
    facts.imports.sort(key=lambda imp: imp.line)
    link([facts])
    return facts


def index_package(root_dir: str | Path, package: str, idioms: Idioms = Idioms()) -> list[ModuleFacts]:
    """Facts for every .py file under root_dir, the directory that holds the modules of package.

    root_dir="shop/shop", package="shop" names modules shop.models, ...
    package="" treats root_dir as a source root: modules are named by their relative path.
    Files that cannot be read or parsed come back as ModuleFacts with error set.
    """
    root = Path(root_dir)
    facts = []
    for path in python_files(root):
        name = module_name(path.relative_to(root), package)
        try:
            facts.append(parse_file(path, name, idioms))
        except (OSError, SyntaxError, ValueError, RecursionError) as exc:
            facts.append(ModuleFacts(name, path.resolve().as_posix(), error=f"{type(exc).__name__}: {exc}"))
    link(facts)
    return facts


def field_access(function_facts: FunctionFacts, param_name: str) -> tuple[set[str], set[str]]:
    """(reads, writes): attribute names read and written on one parameter or child-row variable.

    Covers param.x loads, stores, deletes and augmented assignments, plus the accessor calls of the idioms the
    facts were parsed with. Method calls such as param.save() are not field access. Raises ValueError when
    param_name is neither.
    """
    if param_name not in function_facts.reads:
        raise ValueError(f"{param_name!r} is not a parameter or row variable of {function_facts.qualname}")
    return set(function_facts.reads[param_name]), set(function_facts.writes[param_name])


def resolve_dotted(facts_list: Iterable[ModuleFacts], dotted: str) -> FunctionFacts | None:
    """The function or method named pkg.mod.func or pkg.mod.Class.method ("pkg.mod:func" also works)."""
    want = dotted.replace(":", ".")
    for module in facts_list:
        if want.startswith(module.name + "."):
            for fn in module.all_functions():
                if fn.qualname == want:
                    return fn
    return None


def link(facts_list: Iterable[ModuleFacts]) -> None:
    """Resolve self/cls/super() method calls through the class hierarchy known in facts_list."""
    facts_list = list(facts_list)
    # class qualname -> (bases, names of the methods it defines)
    hierarchy = {c.qualname: (c.bases, {m.name for m in c.methods}) for module in facts_list for c in module.classes}
    for module in facts_list:
        for cls in module.classes:
            for fn in cls.methods:
                for call in fn.calls:
                    head, _, name = call.expr.partition(".")
                    if not name or "." in name:
                        continue
                    if head == "super()":
                        starts = cls.bases
                    elif head == fn.self_param:
                        starts = [cls.qualname]
                    else:
                        continue
                    call.target, call.inferred = _lookup(starts, name, hierarchy) or (None, False)


def string_constants(path: str | Path) -> set[str]:
    """The string constants of a Python file; none when it does not parse."""
    try:
        tree = ast.parse(Path(path).read_bytes())
    except (OSError, SyntaxError, ValueError, RecursionError):
        return set()
    return {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def python_files(root: str | Path) -> Iterator[Path]:
    """.py files under root in a stable order, skipping hidden, __pycache__ and node_modules dirs."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS)
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield Path(dirpath) / name


def module_name(relpath: str | Path, package: str = "") -> str:
    """Dotted module for a path relative to a package directory: policy/__init__.py -> package.policy."""
    parts = list(Path(relpath).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join([package, *parts] if package else parts)


def _flat(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Module-level statements, including those nested in if/try/with/loop blocks but not in defs."""
    for stmt in body:
        yield stmt
        if isinstance(stmt, _BLOCKS):
            for attr in ("body", "orelse", "finalbody"):
                yield from _flat(getattr(stmt, attr, []))
            for handler in getattr(stmt, "handlers", []):
                yield from _flat(handler.body)


def _imports(node: ast.Import | ast.ImportFrom, current: str, is_package: bool) -> Iterator[tuple[Import, str]]:
    """(Import, dotted name bound to its alias) for each name in an import statement."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            bound = alias.name if alias.asname else alias.name.split(".")[0]
            yield Import(alias.name, None, alias.asname or bound, node.lineno), bound
        return
    base = _absolute(node.module, node.level, current, is_package)
    for alias in node.names:
        if alias.name == "*":
            yield Import(base, "*", "", node.lineno), ""
        else:
            yield Import(base, alias.name, alias.asname or alias.name, node.lineno), f"{base}.{alias.name}"


def _absolute(module: str | None, level: int, current: str, is_package: bool) -> str:
    """Absolute module for a possibly relative "from" import inside module current."""
    if not level:
        return module or ""
    parts = current.split(".")
    if not is_package:
        parts = parts[:-1]
    if level > 1:
        parts = parts[: len(parts) - (level - 1)]
    return ".".join([*parts, module] if module else parts)


def _class(node: ast.ClassDef, facts: ModuleFacts, scope: dict[str, str], is_package: bool,
           idioms: Idioms) -> ClassFacts:
    qualname = f"{facts.name}.{node.name}"
    bases = [b for b in (_resolve(_dotted(expr), scope) for expr in node.bases) if b]
    cls = ClassFacts(qualname, facts.name, bases, node.lineno, node.end_lineno or node.lineno)
    for stmt in node.body:
        if isinstance(stmt, _DEFS):
            cls.methods.append(_function(stmt, facts, qualname, scope, is_package, idioms))
    return cls


def _function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    facts: ModuleFacts,
    cls: str | None,
    scope: dict[str, str],
    is_package: bool,
    idioms: Idioms,
) -> FunctionFacts:
    args = node.args
    params = [a.arg for a in (*args.posonlyargs, *args.args, args.vararg, *args.kwonlyargs, args.kwarg) if a]
    static = any(_dotted(d) == "staticmethod" for d in node.decorator_list)
    body = [n for stmt in node.body for n in ast.walk(stmt)]
    local = {name: bound for name, bound in scope.items() if name not in params}
    for n in body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for imp, bound in _imports(n, facts.name, is_package):
                facts.imports.append(imp)
                if imp.alias:
                    local[imp.alias] = bound
    rows = _rows(body, params, idioms)
    tracked = {*params, *rows}
    calls = [
        Call(expr, n.lineno, _resolve(expr, local), passes=_passes(n, tracked))
        for n in body
        if isinstance(n, ast.Call) and (expr := _dotted(n.func))
    ]
    reads, writes = _param_access(body, [*params, *rows], idioms)
    return FunctionFacts(
        qualname=f"{cls or facts.name}.{node.name}",
        module=facts.name,
        cls=cls,
        params=params,
        lineno=node.lineno,
        end_lineno=node.end_lineno or node.lineno,
        self_param=params[0] if cls and params and not static else None,
        calls=calls,
        reads=reads,
        writes=writes,
        positional=len(args.posonlyargs) + len(args.args),
        rows=rows,
    )


def _dotted(node: ast.AST) -> str | None:
    """Dotted text of a Name/Attribute chain ("a.b.c") or of super().m; None for other callees."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "super":
        parts.append("super()")
    else:
        return None
    return ".".join(reversed(parts))


def _resolve(expr: str | None, scope: dict[str, str]) -> str | None:
    if not expr:
        return None
    head, dot, rest = expr.partition(".")
    bound = scope.get(head)
    return None if bound is None else bound + dot + rest


def _lookup(
    starts: list[str], name: str, hierarchy: dict[str, tuple[list[str], set[str]]]
) -> tuple[str, bool] | None:
    """(qualname, inferred) of the method name, searched from the classes in starts.

    The first indexed class that defines name wins. When none does, the first base class outside
    the index is assumed to provide it and the result is marked inferred.
    """
    # ponytail: depth-first left-to-right walk, not C3; the two differ only on diamond hierarchies.
    stack, seen, outside = list(reversed(starts)), set(), None
    while stack:
        qualname = stack.pop()
        if qualname in seen:
            continue
        seen.add(qualname)
        entry = hierarchy.get(qualname)
        if entry is None:
            outside = outside or qualname
        elif name in entry[1]:
            return f"{qualname}.{name}", False
        else:
            stack.extend(reversed(entry[0]))
    return (f"{outside}.{name}", True) if outside else None


def _rows(body: list[ast.AST], params: list[str], idioms: Idioms) -> dict[str, tuple[str, str]]:
    """{loop variable: (name, table)} for loops and comprehensions over name.table, or a form the idioms add, either
    with `or <default>`, where name is a parameter or another row variable. A name that is a parameter, is bound any
    other way or iterates two tables is left out, so its access never lands on the wrong entity."""
    loops = [(n.target.id, _table(n.iter, idioms)) for n in body
             if isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)) and isinstance(n.target, ast.Name)]
    bound = Counter(n.id for n in body if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load))
    looped = Counter(name for name, _ in loops)
    tables: dict[str, set] = {}
    for name, table in loops:
        tables.setdefault(name, set()).add(table)
    found = {name: next(iter(t)) for name, t in tables.items()
             if len(t) == 1 and None not in t and name not in params and bound[name] == looped[name]}
    rows: dict[str, tuple[str, str]] = {}
    while grown := {n: t for n, t in found.items() if n not in rows and (t[0] in params or t[0] in rows)}:
        rows |= grown
    return rows


def _table(node: ast.AST, idioms: Idioms) -> tuple[str, str] | None:
    """(name, table) when node is name.table, name.<read call>("table", ...) or name.table.<row call>(...) with any
    chain of row calls, optionally followed by `or <default>`."""
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        node = node.values[0]
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in idioms.row_calls:
        node = node.func.value
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id, node.attr
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in idioms.read_calls
            and isinstance(node.func.value, ast.Name) and node.args and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)):
        return node.func.value.id, node.args[0].value
    return None


def _passes(call: ast.Call, tracked: set[str]) -> dict[int | str, str]:
    """{argument position or keyword: name} for each argument that is a tracked name as is. Positions after a
    *starred argument are unknown, so they are left out."""
    found: dict[int | str, str] = {}
    for i, arg in enumerate(call.args):
        if isinstance(arg, ast.Starred):
            break
        if isinstance(arg, ast.Name) and arg.id in tracked:
            found[i] = arg.id
    return found | {kw.arg: kw.value.id for kw in call.keywords
                    if kw.arg and isinstance(kw.value, ast.Name) and kw.value.id in tracked}


def _param_access(body: list[ast.AST], params: list[str],
                  idioms: Idioms) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    reads: dict[str, set[str]] = {p: set() for p in params}
    writes: dict[str, set[str]] = {p: set() for p in params}
    called = set()  # Attribute nodes that are the callee of a call: methods, not fields
    for n in body:
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            called.add(id(n.func))
            owner = _param_of(n.func, reads)
            first = n.args[0] if n.args else None
            if owner and isinstance(first, ast.Constant) and isinstance(first.value, str):
                if n.func.attr in idioms.read_calls:
                    reads[owner].add(first.value)
                elif n.func.attr in idioms.write_calls:
                    writes[owner].add(first.value)
        elif idioms.builtin_access and (named := _builtin_access(n, reads)):
            name, owner, attr = named
            (reads if name == "getattr" else writes)[owner].add(attr)
        elif isinstance(n, ast.AugAssign) and (owner := _param_of(n.target, reads)):
            reads[owner].add(n.target.attr)
    for n in body:
        if id(n) not in called and (owner := _param_of(n, reads)):
            (reads if isinstance(n.ctx, ast.Load) else writes)[owner].add(n.attr)
    return reads, writes


def _builtin_access(node: ast.AST, params: dict[str, set[str]]) -> tuple[str, str, str] | None:
    """("getattr" or "setattr", param, attribute) for getattr(param, "attr", ...) or setattr(param, "attr", v)."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("getattr", "setattr")
            and len(node.args) >= 2):
        return None
    owner, attr = node.args[:2]
    if isinstance(owner, ast.Name) and owner.id in params and isinstance(attr, ast.Constant) \
            and isinstance(attr.value, str):
        return node.func.id, owner.id, attr.value
    return None


def _param_of(node: ast.AST, params: dict[str, set[str]]) -> str | None:
    """The parameter name when node is <param>.<attr>, else None."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in params:
        return node.value.id
    return None
