"""Django models read with ast: the project index, entities, typed fields, references and children, aliases, events
(signals, overrides, transitions) and the seeds of field flow. Django is never imported.

Project indexes every module under the code paths once: its import bindings, its classes and every call in it. Names
resolve through those bindings and through re-exports (a package's __init__.py that imports a class from a submodule),
so a base class, a field class or a sender is found where it is defined.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from ... import pyast

MODEL_BASES = frozenset({"django.db.models.Model", "django.db.models.base.Model", "mptt.models.MPTTModel",
                         "polymorphic.models.PolymorphicModel"})
RECEIVERS = frozenset({"django.dispatch.receiver", "django.dispatch.dispatcher.receiver"})
TRANSITION = "django_fsm.transition"
AUTH_USER = ("django.conf.settings.AUTH_USER_MODEL", "auth.User")
GET_USER_MODEL = "django.contrib.auth.get_user_model"  # a call of it names the same swappable user
OVERRIDES = ("save", "delete", "clean")
# the Django field class (or a project subclass's first such base) -> semtype; money, status and enum come first
NUMBER = frozenset({"DecimalField", "FloatField", "IntegerField", "PositiveIntegerField", "PositiveSmallIntegerField",
                    "PositiveBigIntegerField", "SmallIntegerField", "BigIntegerField", "DurationField"})
IDENTIFIER = frozenset({"AutoField", "BigAutoField", "SmallAutoField", "SlugField"})
REFERENCE = frozenset({"ForeignKey", "OneToOneField", "ManyToManyField", "TreeForeignKey", "GenericForeignKey"})
TEMPORAL = frozenset({"DateField", "DateTimeField", "TimeField"})
BOOLEAN = frozenset({"BooleanField", "NullBooleanField"})
OTHER = frozenset({"JSONField", "FileField", "ImageField", "BinaryField"})
DECLARED_PII = {"EmailField": "email_address"}
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class Module:
    name: str
    path: Path
    ref: str
    tree: ast.Module
    scope: dict[str, str]  # module-level name -> the dotted name it binds (imports, defs and classes)
    names: dict[str, str]  # scope, plus the imports made inside functions
    calls: list[ast.Call] = field(default_factory=list)  # every call in the file, in source order


@dataclass
class Klass:
    qualname: str
    module: Module
    node: ast.ClassDef
    bases: list[str] = field(default_factory=list)  # resolved dotted names


@dataclass
class Model:
    """A concrete model: its key, its class and its project classes in method resolution order."""

    key: str
    app: str
    klass: Klass
    mro: list[Klass]


class Project:
    """The Python modules under the code paths, each parsed once."""

    def __init__(self, sources) -> None:
        self.modules: dict[str, Module] = {}
        self.warnings: list[str] = []
        for src in sources:
            for path in [src.path] if src.path.is_file() else pyast.python_files(src.path):
                name = src.module(path)
                if name in self.modules or not name:
                    continue
                try:
                    tree = ast.parse(path.read_bytes(), filename=str(path))
                except (OSError, SyntaxError, ValueError, RecursionError) as exc:
                    self.warnings.append(f"{src.ref(path)}: cannot parse ({exc})")
                    continue
                self.modules[name] = _module(name, path, src.ref(path), tree)
        self.classes = {f"{m.name}.{s.name}": Klass(f"{m.name}.{s.name}", m, s) for m in self.modules.values()
                        for s in pyast._flat(m.tree.body) if isinstance(s, ast.ClassDef)}
        self._resolved: dict[str, str] = {}
        for k in self.classes.values():
            k.bases = [b for b in (self.dotted(k.module, e) for e in k.node.bases) if b]
        self._model: dict[str, bool] = {}
        self._mro: dict[str, list[str]] = {}
        self._field: dict[str, str | None] = {}

    # ---------------------------------------------------------------- names
    def resolve(self, dotted: str) -> str:
        """dotted, followed through the import bindings of project modules to where it is defined."""
        if dotted not in self._resolved:
            name = dotted
            for _ in range(20):  # a cycle of re-exports stops here
                if name in self.classes or name in self.modules:
                    break
                module, rest = self._split(name)
                if module is None:
                    break
                head, dot, tail = rest.partition(".")
                bound = module.scope.get(head)
                if bound is None or bound == f"{module.name}.{head}":
                    break
                name = bound + dot + tail
            self._resolved[dotted] = name
        return self._resolved[dotted]

    def _split(self, dotted: str) -> tuple[Module | None, str]:
        parts = dotted.split(".")
        for i in range(len(parts) - 1, 0, -1):
            module = self.modules.get(".".join(parts[:i]))
            if module is not None:
                return module, ".".join(parts[i:])
        return None, ""

    def dotted(self, module: Module, node: ast.AST | None) -> str | None:
        """The dotted name a Name or attribute chain in module refers to; None for a local or builtin name."""
        expr = pyast._dotted(node) if node is not None else None
        if not expr:
            return None
        head, dot, rest = expr.partition(".")
        bound = module.names.get(head)
        return None if bound is None else self.resolve(bound + dot + rest)

    # ---------------------------------------------------------------- classes
    def is_model(self, qualname: str) -> bool:
        """A class whose bases reach Model, MPTTModel or PolymorphicModel through project classes."""
        if qualname not in self._model:
            self._model[qualname] = False  # a cycle of bases is no model
            k = self.classes.get(qualname)
            self._model[qualname] = qualname in MODEL_BASES if k is None else any(
                b in MODEL_BASES or (b in self.classes and self.is_model(b)) for b in k.bases)
        return self._model[qualname]

    def mro(self, qualname: str) -> list[Klass]:
        """The project classes of qualname's method resolution order (C3; depth-first when C3 has no answer)."""
        return [self.classes[q] for q in self._linear(qualname, frozenset()) if q in self.classes]

    def _linear(self, qualname: str, seen: frozenset[str]) -> list[str]:
        if qualname in self._mro:
            return self._mro[qualname]
        k = self.classes.get(qualname)
        if k is None or qualname in seen:
            return [qualname]
        seqs = [list(self._linear(b, seen | {qualname})) for b in k.bases] + [list(k.bases)]
        out = [qualname]
        while seqs := [s for s in seqs if s]:
            head = next((s[0] for s in seqs if not any(s[0] in t[1:] for t in seqs)), None)
            if head is None:  # no consistent order: the rest depth-first
                out += [q for q in dict.fromkeys(q for s in seqs for q in s) if q not in out]
                break
            out.append(head)
            seqs = [s[1:] if s[0] == head else s for s in seqs]
        self._mro[qualname] = out
        return out

    def field_class(self, dotted: str) -> str | None:
        """The Django field class a callee is or derives from through project classes, by its last name: a class
        named *Field or *ForeignKey outside the project. None for anything else."""
        if dotted not in self._field:
            self._field[dotted] = None  # a cycle of bases is no field
            k = self.classes.get(dotted)
            if k is None:
                last = dotted.rsplit(".", 1)[-1]
                self._field[dotted] = last if last.endswith(("Field", "ForeignKey")) else None
            else:
                self._field[dotted] = next((f for b in k.bases if (f := self.field_class(b))), None)
        return self._field[dotted]

    def models(self) -> list[Model]:
        """The concrete models, sorted by key; the first class wins a key two classes share."""
        found: dict[str, Model] = {}
        for qualname in sorted(self.classes):
            k = self.classes[qualname]
            if self.is_model(qualname) and not _abstract(k):
                app = app_label(k)
                key = f"{app}.{k.node.name}"
                if key in found:
                    self.warnings.append(f"{k.module.ref}:{k.node.lineno}: model {key} is defined again; kept "
                                         f"{found[key].klass.qualname}")
                    continue
                found[key] = Model(key, app, k, self.mro(qualname))
        return [found[key] for key in sorted(found)]

    def key_of(self, dotted: str) -> str:
        """The entity key of a model class: a project model's app label and name, or for a class outside the project
        the module part before .models (django.contrib.auth.models.User is auth.User). "" for a non-model."""
        if dotted == AUTH_USER[0]:
            return AUTH_USER[1]
        k = self.classes.get(dotted)
        if k is not None:
            return f"{app_label(k)}.{k.node.name}" if self.is_model(dotted) and not _abstract(k) else ""
        module, _, name = dotted.rpartition(".")
        return f"{label_of(module)}.{name}" if module and name[:1].isupper() else ""


def _module(name: str, path: Path, ref: str, tree: ast.Module) -> Module:
    package = path.name == "__init__.py"
    scope: dict[str, str] = {}
    for stmt in pyast._flat(tree.body):
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            scope |= {imp.alias: bound for imp, bound in pyast._imports(stmt, name, package) if imp.alias}
        elif isinstance(stmt, (*_DEFS, ast.ClassDef)):
            scope[stmt.name] = f"{name}.{stmt.name}"
    names: dict[str, str] = {}
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            calls.append(node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for imp, bound in pyast._imports(node, name, package):
                if imp.alias:
                    names.setdefault(imp.alias, bound)
    calls.sort(key=lambda c: (c.lineno, c.col_offset))
    return Module(name, path, ref, tree, scope, names | scope, calls)


def meta(k: Klass) -> dict[str, ast.expr]:
    """The assignments of the class's own Meta."""
    for stmt in k.node.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
            return {t.id: s.value for s in stmt.body if isinstance(s, ast.Assign) for t in s.targets
                    if isinstance(t, ast.Name)}
    return {}


def _abstract(k: Klass) -> bool:
    value = meta(k).get("abstract")
    return isinstance(value, ast.Constant) and value.value is True


def label_of(module: str) -> str:
    """Django's default app label of a module: the part before .models, else the first part."""
    parts = module.split(".")
    i = parts.index("models", 1) if "models" in parts[1:] else 1
    return parts[i - 1]


def app_label(k: Klass) -> str:
    value = literal(meta(k).get("app_label"))
    return value if isinstance(value, str) and value else label_of(k.module.name)


def literal(node: ast.AST | None) -> object:
    """The value of a str, number, bool or None literal, or of _("text"); ... (Ellipsis) for anything else."""
    if isinstance(node, ast.Call) and not node.keywords and len(node.args) == 1 and pyast._dotted(node.func) in (
            "_", "gettext", "gettext_lazy", "pgettext_lazy"):
        node = node.args[0]
    try:
        value = ast.literal_eval(node) if node is not None else ...
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return ...
    return value if value is None or isinstance(value, (str, int, float, bool)) else ...


def words(name: str) -> str:
    """A class name split into words: SalesOrderLineItem is Sales Order Line Item."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)


# ---------------------------------------------------------------- the build
class Reader:
    """Writes the models of a Project through emit, in a fixed order: entities, fields, children and aliases, the
    model classes, events, then field-flow seeds."""

    def __init__(self, emit, project: Project, transition_decorators: list[str]) -> None:
        self.emit, self.project = emit, project
        self.transitions = {TRANSITION, *transition_decorators, *(project.resolve(t) for t in transition_decorators)}
        self.models = project.models()
        self.by_class = {m.klass.qualname: m for m in self.models}
        self.lower = {m.key.lower(): m.key for m in self.models}
        self.fields: dict[str, dict[str, dict]] = {}  # model key -> fieldname -> the props written

    def read(self) -> None:
        emit = self.emit
        for m in self.models:
            emit.entity(m.key, prov=self.prov("django.model", m.klass.module, m.klass.node), label=self.label(m),
                        module=m.app, table=self.table(m))
        status = {m.key: self.status_fields(m) for m in self.models}
        reverse = []
        for m in self.models:
            reverse += self.model_fields(m, status[m.key])
        for target, name, m, cascade, prov in sorted(reverse, key=lambda r: (r[0], r[1], r[2].key)):
            self.reverse(target, name, m, cascade, prov)
        for m in self.models:
            self.aliases(m)
            emit.implements(m.klass.qualname, m.key, prov=self.prov("django.model", m.klass.module, m.klass.node))
        for m in self.models:
            self.overrides_and_transitions(m)
        self.receivers()
        self.seeds()

    # ---------------------------------------------------------------- entities
    @staticmethod
    def prov(source: str, module: Module, node: ast.AST) -> dict:
        return {"source": source, "ref": f"{module.ref}:{node.lineno}"}

    @staticmethod
    def label(m: Model) -> str:
        value = literal(meta(m.klass).get("verbose_name"))
        return value if isinstance(value, str) and value else words(m.klass.node.name)

    @staticmethod
    def table(m: Model) -> str:
        value = literal(meta(m.klass).get("db_table"))
        return value if isinstance(value, str) and value else f"{m.app}_{m.klass.node.name.lower()}"

    def target_key(self, value: str, m: Model) -> str:
        """The entity key of a string target: "self", "Model" (the model's own app) or "app.Model"."""
        if value == "self":
            return m.key
        key = value if "." in value else f"{m.app}.{value}"
        return self.lower.get(key.lower(), key)

    # ---------------------------------------------------------------- fields
    def status_fields(self, m: Model) -> set[str]:
        """The fields a transition of the model names in field=."""
        found = set()
        for k in m.mro:
            for fn, dec in self.transitions_of(k):
                value = next((kw.value for kw in dec.keywords if kw.arg == "field"), None)
                name = literal(value) if isinstance(value, ast.Constant) else pyast._dotted(value) if value else None
                if isinstance(name, str) and name:
                    found.add(name.rsplit(".", 1)[-1])
        return found

    def transitions_of(self, k: Klass):
        for stmt in k.node.body:
            if isinstance(stmt, _DEFS):
                for dec in stmt.decorator_list:
                    if isinstance(dec, ast.Call) and self.project.dotted(k.module, dec.func) in self.transitions:
                        yield stmt, dec
                        break

    def model_fields(self, m: Model, status: set[str]) -> list[tuple]:
        """Write the model's fields, its project classes' included, the most derived definition first; return the
        reverse relations (target, related_name, model, cascade, prov) for after every model has its fields."""
        done = self.fields.setdefault(m.key, {})
        reverse = []
        has_pk = False
        for k in m.mro:
            for stmt in k.node.body:
                name, call = _assigned_call(stmt)
                if call is None or name in done:
                    continue
                callee = self.project.dotted(k.module, call.func)
                kind = self.project.field_class(callee) if callee else None
                if kind is None:
                    continue
                kw = {x.arg: x.value for x in call.keywords if x.arg}
                has_pk = has_pk or literal(kw.get("primary_key")) is True
                prov = self.prov("django.field", k.module, stmt)
                written = pyast._dotted(call.func).rsplit(".", 1)[-1]
                target = self.target(call, kind, kw, k.module, m) if kind in REFERENCE else ""
                props = self.write(m, name, prov, written, _semtype(kind, name, kw, status), kw, target,
                                   pii=DECLARED_PII.get(kind, ""))
                done[name] = props
                if kind == "MoneyField" and f"{name}_currency" not in done:
                    done[f"{name}_currency"] = self.write(m, f"{name}_currency", prov, "CurrencyField", "currency", {})
                related = literal(kw.get("related_name"))
                if target and isinstance(related, str) and related and not related.endswith("+"):
                    related = related.replace("%(class)s", m.klass.node.name.lower()).replace(
                        "%(app_label)s", m.app.lower())
                    on_delete = kw.get("on_delete", call.args[1] if len(call.args) > 1 else None)
                    cascade = (pyast._dotted(on_delete) or "").rsplit(".", 1)[-1] == "CASCADE"
                    reverse.append((target, related, m, cascade, prov))
        if not has_pk and "id" not in done:
            done["id"] = self.write(m, "id", self.prov("django.model", m.klass.module, m.klass.node), "AutoField",
                                    "identifier", {})
        return reverse

    def write(self, m: Model, name: str, prov: dict, fieldtype: str, semtype: str, kw: dict, target: str = "",
              pii: str = "") -> dict:
        flags = {}
        stated = [v for v in (literal(kw.get("null")), literal(kw.get("blank"))) if v is not ...]
        if stated and all(isinstance(v, bool) for v in stated):
            flags["required"] = not any(stated)
        if isinstance(editable := literal(kw.get("editable")), bool):
            flags["read_only"] = not editable
        if isinstance(unique := literal(kw.get("unique")), bool):
            flags["unique"] = unique
        if "default" in kw and (default := literal(kw["default"])) is not ...:
            flags["default"] = default
        label = literal(kw.get("verbose_name"))
        column = literal(kw.get("db_column"))
        self.emit.field(m.key, name, prov=prov, fieldtype=fieldtype, semtype=semtype,
                        label=label if isinstance(label, str) else "", target=target,
                        column=column if isinstance(column, str) else "", pii=pii, **flags)
        return {"fieldtype": fieldtype, "semtype": semtype, "target": target}

    def target(self, call: ast.Call, kind: str, kw: dict, module: Module, m: Model) -> str:
        """The entity key a relation field points at; "" for GenericForeignKey or a target this reader cannot name."""
        node = call.args[0] if call.args else kw.get("to")
        if kind == "GenericForeignKey" or node is None:
            return ""
        if isinstance(node, ast.Constant):
            return self.target_key(node.value, m) if isinstance(node.value, str) and node.value else ""
        key = self.model_of(module, node)
        if not key:
            self.emit.warn(f"{module.ref}:{call.lineno}: {m.key} has a relation whose target is no model this "
                           "reader can name")
        return key

    def reverse(self, target: str, name: str, m: Model, cascade: bool, prov: dict) -> None:
        """related_name on the target: a children field there, and hasChild when on_delete is CASCADE. Only a loaded
        target gets it; a stub's fields are not read."""
        node = self.emit.onto.nodes.get(f"Entity:{target}")
        if node is None or node["props"].get("stub"):
            return
        have = self.fields.setdefault(target, {})
        if name in have:
            self.emit.warn(f"{prov['ref']}: {m.key} names related_name {name!r}, which {target} already has; "
                           "kept the first")
            return
        have[name] = self.write_reverse(target, name, m, prov)
        if cascade:
            self.emit.child(target, m.key, prov=prov)

    def write_reverse(self, target: str, name: str, m: Model, prov: dict) -> dict:
        self.emit.field(target, name, prov=prov, fieldtype="reverse", semtype="children", target=m.key)
        return {"fieldtype": "reverse", "semtype": "children", "target": m.key}

    def aliases(self, m: Model) -> None:
        """A property whose body, after its docstring, is `return self.<field>`: a field with that field's type."""
        done = self.fields[m.key]
        for k in m.mro:
            for stmt in k.node.body:
                attr = _alias(stmt)
                if attr is None or stmt.name in done or attr not in done:
                    continue
                of = done[attr]
                self.emit.field(m.key, stmt.name, prov=self.prov("django.alias", k.module, stmt),
                                fieldtype=of["fieldtype"], semtype=of["semtype"], target=of["target"], alias_of=attr)
                done[stmt.name] = dict(of)

    # ---------------------------------------------------------------- events
    def overrides_and_transitions(self, m: Model) -> None:
        for k in m.mro:
            for stmt in k.node.body:
                if isinstance(stmt, _DEFS) and stmt.name in OVERRIDES:
                    self.emit.event(m.key, stmt.name, f"{k.qualname}.{stmt.name}",
                                    prov=self.prov("django.override", k.module, stmt))
            for stmt, _ in self.transitions_of(k):
                self.emit.event(m.key, stmt.name, f"{k.qualname}.{stmt.name}",
                                prov=self.prov("django.transition", k.module, stmt))

    def receivers(self) -> None:
        """@receiver(signal, sender=M) on a module-level function, and signal.connect(f, sender=M) anywhere: Event
        <key>.<signal>, or *.<signal> with no sender; the handler's instance parameter holds an M."""
        for name in sorted(self.project.modules):
            module = self.project.modules[name]
            for stmt in pyast._flat(module.tree.body):
                if not isinstance(stmt, _DEFS):
                    continue
                for dec in stmt.decorator_list:
                    if isinstance(dec, ast.Call) and self.project.dotted(module, dec.func) in RECEIVERS:
                        kw = {x.arg: x.value for x in dec.keywords if x.arg}
                        signals = dec.args[0] if dec.args else kw.get("signal")
                        for signal in signals.elts if isinstance(signals, (ast.List, ast.Tuple)) else [signals]:
                            self.signal(module, dec, signal, kw.get("sender"), f"{name}.{stmt.name}")
            for call in module.calls:
                if isinstance(call.func, ast.Attribute) and call.func.attr == "connect" and (call.args or call.keywords):
                    kw = {x.arg: x.value for x in call.keywords if x.arg}
                    handler = self.project.dotted(module, call.args[0] if call.args else kw.get("receiver"))
                    signal = self.project.dotted(module, call.func.value) or ""
                    if handler and ("sender" in kw or ".signals." in f".{signal}"):
                        self.signal(module, call, call.func.value, kw.get("sender"), handler)

    def signal(self, module: Module, node: ast.AST, signal: ast.AST | None, sender: ast.AST | None,
               handler: str) -> None:
        name = (pyast._dotted(signal) or "").rsplit(".", 1)[-1] if signal is not None else ""
        if not name:
            return
        prov = self.prov("django.signal", module, node)
        entity = "*"
        if sender is not None:
            entity = self.sender(module, sender)
            if not entity:
                self.emit.warn(f"{prov['ref']}: {handler} handles {name} of {ast.unparse(sender)}, which is no model "
                               "this reader can name; no event")
                return
            self.emit.stub(entity, prov=prov)
        fn = self.emit.event(entity, name, handler, prov=prov)
        if fn is not None and entity != "*" and "instance" in fn.params:
            self.emit.seed(fn, self.emit.code.facts(fn.module)[1], {"instance": entity})

    def sender(self, module: Module, node: ast.AST) -> str:
        if isinstance(node, ast.Constant):
            return self.lower.get(node.value.lower(), node.value) if isinstance(node.value, str) and "." in \
                node.value else ""
        return self.model_of(module, node)

    def model_of(self, module: Module, node: ast.AST) -> str:
        """The entity key a model class, settings.AUTH_USER_MODEL or get_user_model() names in module; "" for none."""
        if isinstance(node, ast.Call) and not node.args and self.project.dotted(module, node.func) == GET_USER_MODEL:
            return AUTH_USER[1]
        dotted = self.project.dotted(module, node)
        return self.project.key_of(dotted) if dotted else ""

    # ---------------------------------------------------------------- field flow
    def seeds(self) -> None:
        """Every method of a concrete model's project classes, self typed as the model (a mixin's methods once per
        model), and every function with a parameter annotated with a model class."""
        annotated = self.annotated()
        seeded = set()
        for m in self.models:
            for k in m.mro:
                plain = {s.lineno for s in k.node.body if isinstance(s, _DEFS) and not any(
                    pyast._dotted(d) in ("staticmethod", "classmethod") for d in s.decorator_list)}
                facts, ref = self.facts(k.module.name)
                cls = next((c for c in facts.classes if c.qualname == k.qualname), None) if facts else None
                for fn in cls.methods if cls else ():
                    if fn.lineno in plain and fn.self_param:
                        params = annotated.get(fn.qualname, ("", {}))[1]
                        self.emit.seed(fn, ref, {**params, fn.self_param: m.key})
                        seeded.add(fn.qualname)
        for qualname in sorted(annotated.keys() - seeded):
            module, params = annotated[qualname]
            facts, ref = self.facts(module)
            fn = next((f for f in facts.all_functions() if f.qualname == qualname), None) if facts else None
            if fn is not None:
                self.emit.seed(fn, ref, params)

    def annotated(self) -> dict[str, tuple[str, dict[str, str]]]:
        """{function qualname: (module, {parameter: model key})} for parameters annotated with a concrete model
        class."""
        found: dict[str, tuple[str, dict[str, str]]] = {}
        for name in sorted(self.project.modules):
            module = self.project.modules[name]
            for stmt in pyast._flat(module.tree.body):
                defs = [(f"{name}.{stmt.name}", stmt)] if isinstance(stmt, _DEFS) else [
                    (f"{name}.{stmt.name}.{s.name}", s) for s in stmt.body if isinstance(s, _DEFS)
                ] if isinstance(stmt, ast.ClassDef) else []
                for qualname, fn in defs:
                    args = fn.args
                    params = {}
                    for a in (*args.posonlyargs, *args.args, *args.kwonlyargs):
                        if a.annotation is not None and (key := self.annotation(module, a.annotation)):
                            params[a.arg] = key
                    if params:
                        found[qualname] = (name, params)
        return found

    def annotation(self, module: Module, node: ast.AST) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except (SyntaxError, ValueError):
                return ""
        dotted = self.project.dotted(module, node)
        model = self.by_class.get(dotted) if dotted else None
        return model.key if model else ""

    def facts(self, module: str):
        facts, ref, _ = self.emit.code.facts(module)
        return facts, ref


def _assigned_call(stmt: ast.stmt) -> tuple[str, ast.Call | None]:
    """(name, call) for a class-body `name = Call(...)` or `name: T = Call(...)`."""
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name) \
            and isinstance(stmt.value, ast.Call):
        return stmt.targets[0].id, stmt.value
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and isinstance(stmt.value, ast.Call):
        return stmt.target.id, stmt.value
    return "", None


def _semtype(kind: str, name: str, kw: dict, status: set[str]) -> str:
    if name in status:
        return "status"
    if kind == "MoneyField":
        return "money"
    if kind in REFERENCE:
        return "reference"
    if kind in IDENTIFIER or (kind == "UUIDField" and literal(kw.get("primary_key")) is True):
        return "identifier"
    for kinds, semtype in ((TEMPORAL, "temporal"), (BOOLEAN, "boolean"), (OTHER, "other")):
        if kind in kinds:
            return semtype
    if isinstance(kw.get("choices"), (ast.List, ast.Tuple, ast.Dict)):
        return "enum"
    return "number" if kind in NUMBER else "text"


def _alias(stmt: ast.stmt) -> str | None:
    """The field a @property returns as is: `return self.<field>`, after any docstring."""
    if not (isinstance(stmt, _DEFS) and any(pyast._dotted(d) == "property" for d in stmt.decorator_list)):
        return None
    body = stmt.body[1:] if stmt.body and isinstance(stmt.body[0], ast.Expr) and isinstance(
        stmt.body[0].value, ast.Constant) and isinstance(stmt.body[0].value.value, str) else stmt.body
    args = stmt.args.posonlyargs + stmt.args.args
    if len(body) == 1 and isinstance(body[0], ast.Return) and isinstance(value := body[0].value, ast.Attribute) \
            and isinstance(value.value, ast.Name) and args and value.value.id == args[0].arg:
        return value.attr
    return None
