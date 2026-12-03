"""pyast facts for the fixture package tests/fixtures/pycode/lfs and for small generated packages."""

import textwrap
from pathlib import Path

import pytest

from ontofactory.pyast import Idioms, field_access, index_package, parse_file, resolve_dotted

FIXTURE = Path(__file__).parent / "fixtures" / "pycode"
LFS = FIXTURE / "lfs"
SO_CLASS = "lfs.overrides.sales_order.LarkspurSalesOrder"
ERP_SO_CLASS = "erpnext.selling.doctype.sales_order.sales_order.SalesOrder"
# the Frappe adapter's accessors: doc.get("f") reads f; doc.set, db_set and append write it
DOC = Idioms(read_calls=frozenset({"get"}), write_calls=frozenset({"set", "db_set", "append"}))


@pytest.fixture(scope="module")
def facts():
    return index_package(FIXTURE, "")


def calls_of(fn):
    return {call.expr: (call.target, call.inferred) for call in fn.calls}


def write(root: Path, rel: str, source: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source).lstrip("\n"), encoding="utf-8")


def test_parse_file_gives_dotted_names_line_ranges_and_params():
    module = parse_file(LFS / "policy" / "approval.py", "lfs.policy.approval")
    assert module.error is None
    assert module.path == (LFS / "policy" / "approval.py").resolve().as_posix()
    assert [(f.qualname, f.lineno, f.end_lineno, f.params) for f in module.functions] == [
        ("lfs.policy.approval.validate", 9, 19, ["doc", "method"]),
        ("lfs.policy.approval.on_submit", 22, 24, ["doc", "method"]),
    ]


def test_imports_are_absolute_including_relative_ones():
    module = parse_file(LFS / "policy" / "approval.py", "lfs.policy.approval")
    assert [(i.module, i.name, i.alias, i.line) for i in module.imports] == [
        ("frappe", None, "frappe", 3),
        ("lfs.policy.discount", "required_approval", "required_approval", 5),
        ("lfs.policy", "audit", "audit", 6),  # from . import audit
    ]


def test_calls_resolve_through_module_names_and_imports():
    validate = parse_file(LFS / "policy" / "approval.py", "lfs.policy.approval").functions[0]
    calls = calls_of(validate)
    assert calls["required_approval"] == ("lfs.policy.discount.required_approval", False)
    assert calls["frappe.get_roles"] == ("frappe.get_roles", False)
    assert calls["audit.record"] == ("lfs.policy.audit.record", False)
    assert calls["round"] == (None, False)  # builtin
    assert calls["doc.save"] == (None, False)  # method on a parameter
    discount = parse_file(LFS / "policy" / "discount.py", "lfs.policy.discount")
    assert calls_of(discount.functions[1]) == {"_role_limit": ("lfs.policy.discount._role_limit", False)}


def test_field_access_on_a_doc_event_handler():
    validate = parse_file(LFS / "policy" / "approval.py", "lfs.policy.approval", DOC).functions[0]
    reads, writes = field_access(validate, "doc")
    assert reads == {"additional_discount_percentage", "discount_checks", "po_no", "name"}
    assert writes == {"approval_level", "approval_status", "discount_checks", "po_no"}
    assert field_access(validate, "method") == (set(), set())
    with pytest.raises(ValueError, match="not a parameter"):
        field_access(validate, "self")


def test_field_access_edge_cases(tmp_path):
    write(
        tmp_path,
        "h.py",
        """
        def handler(doc, *args, row=None, **kw):
            doc.items[0].rate = 5
            doc.a, doc.b = 1, 2
            del doc.c
            doc.db_set("d", 1)
            doc.append("taxes", {})
            doc.get(kw["name"])
            doc.reload()
            row.qty = doc.qty
        """,
    )
    handler = parse_file(tmp_path / "h.py", "h", DOC).functions[0]
    assert handler.params == ["doc", "args", "row", "kw"]
    assert field_access(handler, "doc") == ({"items", "qty"}, {"a", "b", "c", "d", "taxes"})
    assert field_access(handler, "row") == (set(), {"qty"})


def test_child_row_loops_bind_their_variable_to_the_table_they_iterate(tmp_path):
    """`for row in doc.items` makes row a row of doc's items table, so the build can map row.qty to the child
    DocType's field (gates/MISSION.md, phase 2). A name bound any other way stays untyped."""
    write(
        tmp_path,
        "h.py",
        """
        def handler(doc, method=None):
            for row in doc.items:
                row.amount = row.qty * row.rate
            total = sum(line.amount for line in doc.get("items") or ())
            for tax in doc.taxes or []:
                for split in tax.splits:
                    split.share = tax.get("rate")
            for item in doc.items:
                item.qty
            for item in doc.packed_items:
                item.qty
            for method in doc.items:
                method.rate
            for number in range(3):
                number.real
            seen = [row for row in doc.items]
            row = None
        """,
    )
    handler = parse_file(tmp_path / "h.py", "h", DOC).functions[0]
    assert handler.rows == {"line": ("doc", "items"), "split": ("tax", "splits"), "tax": ("doc", "taxes")}
    assert field_access(handler, "line") == ({"amount"}, set())
    assert field_access(handler, "tax") == ({"rate", "splits"}, set())
    assert field_access(handler, "split") == (set(), {"share"})
    assert field_access(handler, "doc")[0] == {"items", "packed_items", "taxes"}
    assert field_access(handler, "method") == ({"rate"}, set())  # a parameter keeps its own access only


def test_calls_record_the_parameter_or_row_each_argument_passes(tmp_path):
    write(
        tmp_path,
        "h.py",
        """
        def handler(doc, method=None):
            helper(doc)
            for row in doc.items:
                price(doc, line=row, rate=row.rate)
            audit(doc.name, *method, doc)
            other(method, **doc)

        def helper(order, /, extra=None, *rest, row=None, **options):
            pass
        """,
    )
    handler, helper = parse_file(tmp_path / "h.py", "h", DOC).functions
    assert {c.expr: c.passes for c in handler.calls} == {
        "helper": {0: "doc"}, "price": {0: "doc", "line": "row"}, "audit": {}, "other": {0: "method"}}
    assert (helper.params, helper.positional) == (["order", "extra", "rest", "row", "options"], 2)


def test_index_package_names_modules_classes_and_methods(facts):
    assert [m.name for m in facts] == [
        "lfs",
        "lfs.overrides",
        "lfs.overrides.sales_order",
        "lfs.policy",
        "lfs.policy.approval",
        "lfs.policy.audit",
        "lfs.policy.base",
        "lfs.policy.discount",
    ]
    cls = next(m for m in facts if m.name == "lfs.overrides.sales_order").classes[0]
    assert (cls.qualname, cls.lineno, cls.end_lineno) == (SO_CLASS, 9, 22)
    assert cls.bases == ["lfs.policy.base.PolicyMixin", ERP_SO_CLASS]
    assert [m.qualname for m in cls.methods] == [
        f"{SO_CLASS}.validate",
        f"{SO_CLASS}.apply_discount_policy",
        f"{SO_CLASS}.label",
    ]


def test_package_directory_indexes_like_the_source_root(facts):
    assert [m.name for m in index_package(LFS, "lfs")] == [m.name for m in facts]


def test_self_inherited_and_super_calls(facts):
    calls = calls_of(resolve_dotted(facts, f"{SO_CLASS}.validate"))
    assert calls["self.apply_discount_policy"] == (f"{SO_CLASS}.apply_discount_policy", False)
    assert calls["self.log_policy"] == ("lfs.policy.base.PolicyMixin.log_policy", False)
    # PolicyMixin is indexed and has no validate, so the unindexed ERPNext base is assumed
    assert calls["super().validate"] == (f"{ERP_SO_CLASS}.validate", True)


def test_parse_file_alone_resolves_the_same_class_and_guesses_the_rest():
    module = parse_file(LFS / "overrides" / "sales_order.py", "lfs.overrides.sales_order")
    calls = calls_of(module.classes[0].methods[0])
    assert calls["self.apply_discount_policy"] == (f"{SO_CLASS}.apply_discount_policy", False)
    # PolicyMixin lives in another module, so this file alone can only guess the first base
    assert calls["self.log_policy"] == ("lfs.policy.base.PolicyMixin.log_policy", True)


def test_field_access_on_self_and_static_methods(facts):
    apply = resolve_dotted(facts, f"{SO_CLASS}.apply_discount_policy")
    assert field_access(apply, "self") == ({"approval_status"}, {"status"})
    label = resolve_dotted(facts, f"{SO_CLASS}.label")
    assert (label.params, label.self_param, label.calls) == ([], None, [])


def test_resolve_dotted(facts):
    assert resolve_dotted(facts, "lfs.policy.approval.validate").lineno == 9
    assert resolve_dotted(facts, "lfs.policy.discount:required_approval").qualname == (
        "lfs.policy.discount.required_approval"
    )
    assert resolve_dotted(facts, "lfs.policy.approval.missing") is None
    assert resolve_dotted(facts, "lfs.policy.discount.MANAGER_LIMIT_BP") is None  # a constant


def test_relative_levels_function_imports_and_parameter_shadowing(tmp_path):
    write(tmp_path, "pkg/__init__.py", "from . import util\n")
    write(tmp_path, "pkg/util.py", "def helper(x):\n    return x\n")
    write(tmp_path, "pkg/sub/__init__.py", "from .mod import run\n")
    write(
        tmp_path,
        "pkg/sub/mod.py",
        """
        import pkg.util as u
        from .. import util
        from ..util import helper


        def run(x):
            from pkg.util import helper as late
            late(x)
            helper(x)
            u.helper(x)
            util.helper(x)


        def shadowed(util):
            util.helper(1)
        """,
    )
    facts = {m.name: m for m in index_package(tmp_path / "pkg", "pkg")}
    assert sorted(facts) == ["pkg", "pkg.sub", "pkg.sub.mod", "pkg.util"]
    assert [(i.module, i.name) for i in facts["pkg"].imports] == [("pkg", "util")]
    assert [(i.module, i.name) for i in facts["pkg.sub"].imports] == [("pkg.sub.mod", "run")]
    mod = facts["pkg.sub.mod"]
    assert [(i.module, i.name, i.alias, i.line) for i in mod.imports] == [
        ("pkg.util", None, "u", 1),
        ("pkg", "util", "util", 2),
        ("pkg.util", "helper", "helper", 3),
        ("pkg.util", "helper", "late", 7),
    ]
    helper = ("pkg.util.helper", False)
    assert calls_of(mod.functions[0]) == {"late": helper, "helper": helper, "u.helper": helper, "util.helper": helper}
    assert calls_of(mod.functions[1]) == {"util.helper": (None, False)}  # the parameter shadows the import


def test_inherited_lookup_prefers_indexed_bases_and_marks_guesses(tmp_path):
    write(
        tmp_path,
        "app/models.py",
        """
        from vendor.base import Remote


        class Local:
            def shared(self):
                return 1


        class Child(Remote, Local):
            def run(self):
                self.shared()
                self.fetch()
                self.helper.go()

            @classmethod
            def build(cls):
                return cls.shared()
        """,
    )
    facts = index_package(tmp_path / "app", "app")
    calls = calls_of(resolve_dotted(facts, "app.models.Child.run"))
    assert calls["self.shared"] == ("app.models.Local.shared", False)  # indexed base beats the earlier unindexed one
    assert calls["self.fetch"] == ("vendor.base.Remote.fetch", True)  # only the unindexed base can provide it
    assert calls["self.helper.go"] == (None, False)  # an attribute's method: unknown
    assert calls_of(resolve_dotted(facts, "app.models.Child.build")) == {"cls.shared": ("app.models.Local.shared", False)}


def test_unparseable_files_are_recorded_and_skipped_dirs_ignored(tmp_path):
    write(tmp_path, "good.py", "def ok():\n    return 1\n")
    write(tmp_path, "bad.py", "def broken(:\n")
    write(tmp_path, ".venv/lib.py", "def hidden():\n    pass\n")
    write(tmp_path, "__pycache__/cached.py", "def cached():\n    pass\n")
    facts = {m.name: m for m in index_package(tmp_path, "")}
    assert sorted(facts) == ["bad", "good"]
    assert facts["bad"].error.startswith("SyntaxError")
    assert facts["good"].error is None
    assert [f.qualname for f in facts["good"].functions] == ["good.ok"]
    with pytest.raises(SyntaxError):
        parse_file(tmp_path / "bad.py", "bad")


def test_idioms_decide_which_calls_are_field_access(tmp_path):
    """The default idioms read plain attribute access and `for r in obj.rel` loops only (SPEC section 5.3). An adapter
    adds accessor calls, row calls that end a chain (obj.rel.all(), obj.rel.filter(...).order_by(...)), and
    getattr and setattr with a literal name."""
    write(
        tmp_path,
        "h.py",
        """
        def handler(order, method=None):
            order.get("a")
            order.set("b", 1)
            getattr(order, "c")
            setattr(order, "d", 2)
            for line in order.lines.all():
                line.qty
            for row in order.items.filter(x=1).order_by("idx"):
                row.rate = 1
            for tax in order.taxes:
                tax.amount
        """,
    )
    plain = parse_file(tmp_path / "h.py", "h").functions[0]
    assert field_access(plain, "order") == ({"lines", "items", "taxes"}, set())
    assert plain.rows == {"tax": ("order", "taxes")}
    django = Idioms(row_calls=frozenset({"all", "filter", "order_by"}), builtin_access=True)
    typed = parse_file(tmp_path / "h.py", "h", django).functions[0]
    assert typed.rows == {"line": ("order", "lines"), "row": ("order", "items"), "tax": ("order", "taxes")}
    assert field_access(typed, "order") == ({"c", "lines", "items", "taxes"}, {"d"})
    assert field_access(typed, "row") == (set(), {"rate"})
    frappe = parse_file(tmp_path / "h.py", "h", DOC).functions[0]
    assert field_access(frappe, "order") == ({"a", "lines", "items", "taxes"}, {"b"})
    assert index_package(tmp_path, "", django)[0].functions[0].rows == typed.rows
