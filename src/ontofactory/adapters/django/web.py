"""Django's ways in and its permissions, read with ast: URL names and router basenames as EntryPoints, role maps as
Roles and grants, and the permission declarations R-ACCESS compares between two commits."""

from __future__ import annotations

import ast

from ... import pyast
from .models import Project

URL_FUNCTIONS = frozenset({"django.urls.path", "django.urls.re_path", "django.urls.conf.path",
                           "django.urls.conf.re_path", "django.conf.urls.url"})
VIEW_DECLARATIONS = ("permission_classes", "role_required")  # class attributes of a view that declare access


def entry_points(emit, project: Project) -> None:
    """path() and re_path() with a literal name= and a view (V.as_view() or a function): EntryPoint <name>, served by
    the view. <router>.register(prefix, ViewSet, basename=b): b-list and b-detail, served by the ViewSet."""
    for name in sorted(project.modules):
        module = project.modules[name]
        for call in module.calls:
            kw = {x.arg: x.value for x in call.keywords if x.arg}
            last = (pyast._dotted(call.func) or "").rsplit(".", 1)[-1]
            prov = {"source": "django.url", "ref": f"{module.ref}:{call.lineno}"}
            if last == "register" and isinstance(call.func, ast.Attribute) and "basename" in kw:
                base, view = _str(kw["basename"]), call.args[1] if len(call.args) > 1 else kw.get("viewset")
                symbol = project.dotted(module, view) if view is not None else None
                if base and symbol:
                    for suffix in ("list", "detail"):
                        emit.entry_point(f"{base}-{suffix}", symbol, prov=prov)
            elif last in ("path", "re_path", "url") and "name" in kw and _str(kw["name"]):
                if project.dotted(module, call.func) not in URL_FUNCTIONS:
                    continue
                view = call.args[1] if len(call.args) > 1 else kw.get("view")
                if isinstance(view, ast.Call) and isinstance(view.func, ast.Attribute) and view.func.attr == "as_view":
                    view = view.func.value
                symbol = project.dotted(module, view) if view is not None else None
                if symbol:
                    emit.entry_point(_str(kw["name"]), symbol, prov=prov)
                elif not isinstance(view, ast.Call):  # include() names no view
                    emit.warn(f"{module.ref}:{call.lineno}: URL name {_str(kw['name'])!r} has a view this reader "
                              "cannot name")


def role_maps(emit, project: Project, entries: list[str]) -> None:
    """Each [ontology] role_maps entry, module:function or module:NAME: a dict literal of role -> table or app_model
    names. Each name grants canRead and canWrite on the entity whose table or app_model name it is."""
    names = _entity_names(emit.onto)
    for entry in entries:
        module_name, sep, name = entry.partition(":")
        module = project.modules.get(module_name)
        if not (sep and name) or module is None:
            emit.warn(f"role map {entry!r}: no module {module_name!r} under the code paths, or no :name")
            continue
        found = role_map(module.tree, name)
        if found is None:
            emit.warn(f"{module.ref}: role map {entry!r} is no dict literal, returned directly or through one local "
                      "variable")
            continue
        roles, warnings = found
        for line, text in warnings:
            emit.warn(f"{module.ref}:{line}: {text}")
        unknown = set()
        for role, rows in roles.items():
            prov = {"source": "django.role_map", "ref": f"{module.ref}:{rows[0]}"}
            emit.role(role, prov=prov)
            for table, line in rows[1:]:
                key = names.get(table)
                if key is None:
                    unknown.add(table)
                    continue
                for rel in ("canRead", "canWrite"):
                    emit.grant(role, rel, key, prov={**prov, "ref": f"{module.ref}:{line}"})
        if unknown:
            emit.warn(f"{module.ref}: role map {entry} names {len(unknown)} tables no model has: "
                      f"{', '.join(sorted(unknown))}")


def role_map(tree: ast.Module, name: str) -> tuple[dict[str, list], list[tuple[int, str]]] | None:
    """({role: [key line, (name, line), ...]}, [(line, warning)]) of the dict literal a function returns, directly or
    through one local variable, or a module-level NAME holds; None when there is none. A key is a string or an
    attribute of a string enum class of the module. A later statement that changes the dict is skipped with a
    warning."""
    enums = {s.name: {t.id: v.value.value for v in s.body if isinstance(v, ast.Assign)
                      and isinstance(v.value, ast.Constant) and isinstance(v.value.value, str)
                      for t in v.targets if isinstance(t, ast.Name)}
             for s in pyast._flat(tree.body) if isinstance(s, ast.ClassDef)}
    fn = next((s for s in pyast._flat(tree.body) if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
               and s.name == name), None)
    body, var, made = (fn.body, None, None) if fn is not None else (tree.body, name, None)
    if fn is not None:
        ret = next((s for s in reversed(fn.body) if isinstance(s, ast.Return)), None)
        value = ret.value if ret is not None else None
        if isinstance(value, ast.Name):
            var = value.id
        elif isinstance(value, ast.Dict):
            made = ret
    if made is None and var is not None:
        made = next((s for s in body if isinstance(s, ast.Assign) and len(s.targets) == 1
                     and isinstance(s.targets[0], ast.Name) and s.targets[0].id == var), None)
    value = made.value if made is not None else None
    if not isinstance(value, ast.Dict):
        return None
    roles: dict[str, list] = {}
    warnings = []
    for key, rows in zip(value.keys, value.values, strict=True):
        role = _str(key)
        if role is None and isinstance(key, ast.Attribute) and isinstance(key.value, ast.Name):
            role = enums.get(key.value.id, {}).get(key.attr)
        names = [(_str(e), e.lineno) for e in rows.elts] if isinstance(rows, (ast.List, ast.Tuple)) else []
        if role is None or not names or any(n is None for n, _ in names):
            warnings.append(((key or rows).lineno, "a role map entry that is not a string key and a list of strings; "
                                                   "skipped"))
            continue
        roles.setdefault(role, [key.lineno]).extend(names)
    if var is not None:
        for stmt in (s for top in body for s in ast.walk(top) if isinstance(s, ast.stmt)):
            if stmt is not made and _changes(stmt, var):
                warnings.append((stmt.lineno, f"a statement changes the role map {var} after it is built; skipped"))
    return roles, warnings


def roles_of(tree: ast.Module | None, name: str) -> dict[str, list[str]] | None:
    """The role map's roles and names, lines left out: what R-ACCESS compares between two commits."""
    found = role_map(tree, name) if tree is not None else None
    return None if found is None else {role: [n for n, _ in rows[1:]] for role, rows in found[0].items()}


def _changes(stmt: ast.stmt, var: str) -> bool:
    """A statement that rebinds var, assigns or deletes inside it, or calls a method on it or on a part of it."""
    if isinstance(stmt, (ast.Assign, ast.Delete)):
        return any(_root(t) == var for t in stmt.targets)
    if isinstance(stmt, (ast.AugAssign, ast.AnnAssign)):
        return _root(stmt.target) == var
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) \
        and isinstance(stmt.value.func, ast.Attribute) and _root(stmt.value.func) == var


def _root(node: ast.AST) -> str | None:
    """The name at the root of a chain of attributes, subscripts and calls."""
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Call)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def declarations(tree: ast.Module | None) -> dict[tuple[str, str], str]:
    """{(class, what): the value's AST} for each class's Meta.permissions, permission_classes and role_required."""
    found = {}
    for cls in (s for s in pyast._flat(tree.body if tree else []) if isinstance(s, ast.ClassDef)):
        for stmt in cls.body:
            if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
                found |= {(cls.name, "Meta.permissions"): ast.dump(s.value) for s in stmt.body
                          if isinstance(s, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "permissions"
                                                               for t in s.targets)}
            elif isinstance(stmt, ast.Assign):
                found |= {(cls.name, t.id): ast.dump(stmt.value) for t in stmt.targets
                          if isinstance(t, ast.Name) and t.id in VIEW_DECLARATIONS}
    return found


def _entity_names(onto) -> dict[str, str]:
    """Table and app_model names (order_salesorder) -> entity key, the first key in sorted order winning."""
    found: dict[str, str] = {}
    for nid in sorted(onto.nodes):
        node = onto.nodes[nid]
        if node["cls"] != "Entity":
            continue
        key = nid.split(":", 1)[1]
        app, dot, model = key.rpartition(".")
        for name in (node["props"].get("table"), f"{app}_{model.lower()}" if dot else None):
            if name:
                found.setdefault(name, key)
    return found


def _str(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None
