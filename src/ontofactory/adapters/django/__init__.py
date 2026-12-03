"""The Django adapter: models, typed fields, references and children, role maps, signals, overrides, transitions and
URL names, as the neutral ontology.

An Entity is a concrete model, keyed <app_label>.<Model> (order.SalesOrder); an Event is a signal for a sender, a
save, delete or clean override, or a state transition. models.py and web.py read Python with ast and never import
Django or the project. This module gives the check rules what only Django states: test modules by Django's test*.py
pattern, what a test module names (model classes, "app.Model" strings, URL names), what Django runs by itself (data
migrations and AppConfig.ready), role maps and permission declarations, and DRF permission hooks.

Not read: writes through querysets (Model.objects.filter(...).update(f=x)), models built at run time, swappable
models other than AUTH_USER_MODEL, and apps.get_model with computed names. The build reports drops and warnings where
it sees them.
"""

from __future__ import annotations

import ast
import weakref
from pathlib import Path, PurePosixPath

from ... import pyast
from ...ast_index import _package_of
from .. import Adapter, settings_for
from . import models, web

APP_CONFIGS = frozenset({"django.apps.AppConfig", "django.apps.config.AppConfig"})
# Each permission class DRF ships. Their bases are outside the project, so the code graph cannot follow a subclass of
# IsAdminUser on to BasePermission.
PERMISSION_BASES = frozenset(f"rest_framework.permissions.{name}" for name in (
    "BasePermission", "AllowAny", "IsAuthenticated", "IsAdminUser", "IsAuthenticatedOrReadOnly",
    "DjangoModelPermissions", "DjangoModelPermissionsOrAnonReadOnly", "DjangoObjectPermissions"))
PERMISSION_HOOKS = ("has_permission", "has_object_permission")


class Django(Adapter):
    name = "django"
    VERSION = 1
    owns = {"role_maps": [], "transition_decorators": []}  # module:function or module:NAME; dotted decorators
    words = {
        "Entity": "Model", "Entities": "Models", "Event": "Event", "entities_key": "models",
        "implements_note": "model class of", "access_level": "access level",
        "reach": "calls, signal, save and transition dispatch, URL names, data migrations or AppConfig.ready",
        "entities_word": "models", "entity_word": "model",
        "metadata_files": "models.py files, urls.py files and the role maps",
        "framework_imports": "django or rest_framework", "framework": "Django",
        "framework_names": "Django or Django REST framework",
        "guard_forms": "a framework or repository function as a dotted path (`django.contrib.auth.get_user`, "
                       "`stock.auth.user_roles`), a model as app.Model (`stock.StockAdjustment`), a model event as "
                       "app.Model.event (`stock.StockAdjustment.pre_save`), or a field as app.Model.fieldname "
                       "(`order.SalesOrder.total_price`)",
        "glue_forms": "signal receiver, save or clean override, transition method or view",
        "boundaries": "signal and URL wiring, model fields and their values, querysets and other database reads, the "
                      "request user's permissions, permission classes, state transitions, validation errors that "
                      "block a save",
        "boundary_kinds": "signal and URL wiring, model fields, permissions, querysets, saves and deletes",
        "test_site": "a Django test database",
        "copy_rule": "R-COPY does not apply: Django states no copy rules.",
        "worked_example": Path(__file__).with_name("worked_example.md").read_text(encoding="utf-8").removesuffix("\n"),
    }
    idioms = pyast.Idioms(row_calls=frozenset({"all", "filter", "exclude", "order_by", "select_related",
                                               "prefetch_related"}), builtin_access=True)
    ignored_attrs = frozenset({"pk", "objects", "_meta", "_state", "DoesNotExist", "MultipleObjectsReturned"})
    framework = ("django", "rest_framework")
    ignored_calls = frozenset({"django.utils.translation.gettext", "django.utils.translation.gettext_lazy"})
    access_calls = frozenset({"user_passes_test", "permission_required"})
    access_methods = frozenset({"has_perm", "has_perms"})

    def __init__(self) -> None:
        self._indexes: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

    # ---------------------------------------------------------------- the build
    def read(self, emit, settings: dict[str, list[str]], root: Path) -> None:
        """Every module under the code paths: models, then entry points, then role maps."""
        project = models.Project(emit.code_paths)
        for warning in project.warnings:
            emit.warn(warning)
        models.Reader(emit, project, settings["transition_decorators"]).read()
        web.entry_points(emit, project)
        web.role_maps(emit, project, settings["role_maps"])

    # ---------------------------------------------------------------- the check rules
    def test_module(self, stem: str) -> bool:
        """Django's default test pattern, test*.py."""
        return stem.startswith("test")

    def mentions(self, path: Path, onto) -> set[str]:
        """The model classes a test module imports or names through an import, its "app.Model" strings, and its
        strings that are URL names."""
        try:
            tree = ast.parse(path.read_bytes())
        except (OSError, SyntaxError, ValueError, RecursionError):
            return set()
        classes, keys, entry_points = self._index(onto)
        package = _package_of(path.parent)
        module = ".".join(p for p in (package, "" if path.name == "__init__.py" else path.stem) if p)
        names = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names |= {i.alias: bound for i, bound in pyast._imports(node, module, path.name == "__init__.py")
                          if i.alias}
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Name, ast.Attribute)) and (expr := pyast._dotted(node)):
                head, dot, rest = expr.partition(".")
                if head in names and (entity := classes.get(names[head] + dot + rest)):
                    found.add(entity)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in entry_points:
                    found.add(f"EntryPoint:{node.value}")
                elif "." in node.value and (entity := keys.get(node.value.lower())):
                    found.add(entity)
        return found

    def _index(self, onto) -> tuple[dict[str, str], dict[str, str], set[str]]:
        """({model class: Entity id}, {lower-case key: Entity id}, {URL name}) of an ontology, made once per graph."""
        held = self._indexes.get(onto)
        if held is None or held[0] != onto.rev:
            classes = {e["src"].split(":", 1)[1]: e["dst"] for e in onto.edges.values()
                       if e["rel"] == "implements" and e["dst"].startswith("Entity:")}
            keys = {n["id"].split(":", 1)[1].lower(): n["id"] for n in onto.nodes.values() if n["cls"] == "Entity"}
            names = {n["props"].get("name") for n in onto.nodes.values() if n["cls"] == "EntryPoint"}
            held = (onto.rev, (classes, keys, names - {None}))
            self._indexes[onto] = held
        return held[1]

    def reach_roots(self, change) -> set[str]:
        """The ready method of each AppConfig subclass, and the functions a migration passes to RunPython: Django runs
        them when the test database is made."""
        bases, methods = _classes(change.graph)
        found = {f"{cls}.ready" for cls in _subclasses(bases, APP_CONFIGS) if f"{cls}.ready" in methods.get(cls, ())}
        for root, package in change.packages:
            folder = change.tree.joinpath(*root)
            for path in pyast.python_files(folder):
                rel = path.relative_to(folder)
                if "migrations" not in rel.parts[:-1]:
                    continue
                try:
                    data = path.read_bytes()
                    tree = ast.parse(data) if b"RunPython" in data else None
                except (OSError, SyntaxError, ValueError, RecursionError):
                    continue
                if tree is None:
                    continue
                module = pyast.module_name(rel, package)
                defs = {s.name for s in tree.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))}
                for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
                    if (pyast._dotted(call.func) or "").endswith("RunPython"):
                        given = [*call.args[:2], *(k.value for k in call.keywords if k.arg in ("code", "reverse_code"))]
                        found |= {f"{module}.{a.id}" for a in given if isinstance(a, ast.Name) and a.id in defs}
        return found

    def changed_fields(self, change) -> set[tuple[str, str]]:
        """Class-body fields of models.py files under the code paths that the change adds or alters. Django states no
        copy rules and no field access levels, so no rule fires on them."""
        found = set()
        for _, path in change.files:
            parts = PurePosixPath(path).parts
            if not (path.endswith(".py") and change.under(path, "code_paths")
                    and (parts[-1] == "models.py" or "models" in parts[:-1])):
                continue
            module = _module(change, path)
            before, now = _fields(change.old / path, module), _fields(change.tree / path, module)
            found |= {key for key, value in now.items() if before.get(key) != value}
        return found

    def access_changes(self, change) -> tuple[list[str], list[str], set[str]]:
        """Role maps whose value changed; Meta.permissions, permission_classes and role_required that changed in a
        class of a changed file; and the has_permission and has_object_permission methods of DRF permission classes
        and of the project classes they inherit from, such as a mixin that each permission class shares."""
        changed = {path for _, path in change.files}
        declared = []
        for entry in settings_for(self, change.config)["role_maps"]:
            module, _, name = entry.partition(":")
            for path in _module_paths(change, module):
                if path in changed and web.roles_of(_parse(change.old / path), name) != web.roles_of(
                        _parse(change.tree / path), name):
                    declared.append(f"{path}: its role map changed")
        for _, path in change.files:
            if path.endswith(".py") and change.under(path, "code_paths"):
                before, now = web.declarations(_parse(change.old / path)), web.declarations(_parse(change.tree / path))
                declared += [f"{path}: {what} of {cls} changed" for cls, what in sorted(before.keys() | now.keys())
                             if before.get((cls, what)) != now.get((cls, what))]
        bases, methods = _classes(change.graph)
        owners, todo = set(), sorted(_subclasses(bases, PERMISSION_BASES))
        while todo:  # the permission classes and every class they inherit from
            cls = todo.pop()
            if cls not in owners:
                owners.add(cls)
                todo += bases.get(cls, ())
        hooked = {m for cls in owners for m in methods.get(cls, ()) if m.rsplit(".", 1)[-1] in PERMISSION_HOOKS}
        return declared, [], hooked


def _classes(graph) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """({class: its bases}, {class: its methods}) from the code graph's inherits and method edges."""
    bases: dict[str, set[str]] = {}
    methods: dict[str, set[str]] = {}
    for edge in getattr(graph, "edges", None) or []:
        if edge.get("rel") == "inherits":
            bases.setdefault(edge["src"], set()).add(edge["dst"])
        elif edge.get("rel") == "method":
            methods.setdefault(edge["src"], set()).add(edge["dst"])
    return bases, methods


def _subclasses(bases: dict[str, set[str]], roots: frozenset[str]) -> set[str]:
    """The classes whose bases reach one of roots."""
    memo: dict[str, bool] = {}

    def reaches(cls: str) -> bool:
        if cls not in memo:
            memo[cls] = False  # a cycle of bases reaches nothing
            memo[cls] = any(b in roots or reaches(b) for b in sorted(bases.get(cls, ())))
        return memo[cls]

    return {cls for cls in bases if reaches(cls)}


def _module(change, path: str) -> str:
    """The dotted module of a repository path under one of the code paths."""
    parts = PurePosixPath(path).parts
    for root in change.roots("code_paths"):
        if parts[:len(root)] == root:
            return pyast.module_name(PurePosixPath(*parts[len(root):]), _package_of(change.tree.joinpath(*root)))
    return pyast.module_name(path)


def _module_paths(change, module: str) -> list[str]:
    """The repository paths a dotted module may have under the code paths."""
    found = []
    for root in change.roots("code_paths"):
        package = _package_of(change.tree.joinpath(*root))
        if package and module != package and not module.startswith(package + "."):
            continue
        rest = module[len(package):].lstrip(".").split(".") if package else module.split(".")
        base = "/".join([*root, *[p for p in rest if p]])
        found += [f"{base}.py", f"{base}/__init__.py"]
    return found


def _fields(path: Path, module: str) -> dict[tuple[str, str], str]:
    """{(entity key, fieldname): the call's AST} of each class-body `name = Call(...)` in a file."""
    tree = _parse(path)
    found = {}
    for cls in (s for s in pyast._flat(tree.body if tree else []) if isinstance(s, ast.ClassDef)):
        app = _app(cls, module)
        for stmt in cls.body:
            name, call = models._assigned_call(stmt)
            if call is not None:
                found[(f"{app}.{cls.name}", name)] = ast.dump(call)
    return found


def _app(cls: ast.ClassDef, module: str) -> str:
    meta = next((s for s in cls.body if isinstance(s, ast.ClassDef) and s.name == "Meta"), None)
    value = next((models.literal(s.value) for s in (meta.body if meta else []) if isinstance(s, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "app_label" for t in s.targets)), None)
    return value if isinstance(value, str) and value else models.label_of(module)


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_bytes()) if path.is_file() else None
    except (OSError, SyntaxError, ValueError, RecursionError):
        return None


ADAPTER = Django()
