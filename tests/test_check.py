"""`ontofactory check` (gates/MISSION.md, phase 2): the seven rules on changes to a small Frappe app, read from git
objects, the code graph and the ontology at the head, and the check lines they give replayed from the record."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from ontofactory.cli import main
from ontofactory.lifecycle import attempts
from ontofactory.lifecycle.check import run
from ontofactory.lifecycle.replay import Inputs

APP = Path(__file__).parent / "fixtures" / "frappe_app"
AT = "1" * 40  # the ontofactory commit that wrote the lines
CONFIG = ('[ontology]\ndoctype_sources = ["frappe_app"]\ncode_paths = ["frappe_app"]\ngraph_paths = ["frappe_app"]\n'
          'money_fields = ["Field Order Item.qty"]\n')
EMPTY_GRAPH = {"backend": "pyast", "backend_version": "empty", "paths": [], "nodes": [], "edges": [], "notes": []}
EMPTY_ONTOLOGY = {"version": 1, "report": {"dropped": [], "warnings": []}, "nodes": [], "edges": []}
ORDER_JSON = "frappe_app/field_sales/doctype/field_order/field_order.json"
ITEM_JSON = "frappe_app/field_stock/doctype/field_order_item/field_order_item.json"
CHECK_ITEM = '''def check_item(doc, method=None):
    if doc.qty <= 0:
        frappe.throw("Quantity must be positive")
'''


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    """The fixture app on main with item FO-1's spec: contracts whose trusted entry T1 guards frappe.get_roles, an
    intent, and a build plan that names handlers.py with a backslash, as the agents on Windows write paths."""
    root = tmp_path_factory.mktemp("check") / "repo"
    shutil.copytree(APP, root / "frappe_app", ignore=shutil.ignore_patterns("specs", "__pycache__"))
    shutil.copytree(APP / "specs" / "FO-1", root / "specs" / "FO-1")
    (root / "specs" / "FO-1" / "build-plan.md").write_text("## Tasks\n1. Files: `frappe_app\\handlers.py`.\n")
    (root / ".ontofactory").mkdir()
    (root / ".ontofactory" / "config.toml").write_text(CONFIG)
    git(root, "init", "-q", "-b", "main")
    for key, value in (("user.name", "t"), ("user.email", "t@example.test"), ("commit.gpgsign", "false"),
                       ("core.autocrlf", "false")):
        git(root, "config", key, value)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def change(repo, files):
    """A commit on top of main that writes each file (text, or a dict as JSON) or edits it ((old, new) replaced)."""
    git(repo, "checkout", "-q", "--detach", "main")
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, tuple):
            old, new = text
            current = path.read_text(encoding="utf-8")
            assert old in current, name
            text = current.replace(old, new)
        path.write_text(json.dumps(text, indent=1) if isinstance(text, dict) else text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return git(repo, "rev-parse", "HEAD")


def with_fields(path, *fields, **changes):
    data = json.loads((APP / Path(path).relative_to("frappe_app")).read_text(encoding="utf-8"))
    return {**data, "fields": [*data["fields"], *fields], **changes}


def found(repo, tmp_path, head, lane, base=None, graph=None, ontology=None):
    """The findings of every rule on base (main by default)..head."""
    given = {}
    for name, value in (("graph", graph), ("ontology", ontology)):
        if value is not None:
            given[name] = tmp_path / f"{name}.json"
            given[name].write_text(json.dumps(value), encoding="utf-8")
    work = tempfile.mkdtemp(dir=tmp_path)
    return run(Inputs(repo, work, given.get("graph"), given.get("ontology")), base or git(repo, "rev-parse", "main"),
               head, "FO-1", lane)


def fired(findings):
    return sorted(rule for rule, found in findings.items() if found)


def test_an_empty_change_fires_no_rule_over_changed_code_and_the_test_lane_builds_nothing(repo, tmp_path):
    base = git(repo, "rev-parse", "main")
    assert fired(found(repo, tmp_path, base, "proof")) == []  # T1 guards frappe.get_roles, which the code calls
    work = tmp_path / "test-lane"
    work.mkdir()
    assert fired(run(Inputs(repo, work), base, base, "FO-1", "test")) == []
    assert not any(work.iterdir())  # no rule of the test lane reads an empty change, so nothing was built
    assert fired(found(repo, tmp_path, base, "human")) == []  # no rule applies to the human lane


def test_b1_names_framework_calls_no_trusted_entry_names_and_the_graph_decides_it(repo, tmp_path, capsys):
    """frappe._, frappe.throw and frappe._dict are left out; frappe.get_roles is named by T1. B2 reads the build plan,
    which names handlers.py by a Windows path and not the new pricing module. Without the graph B1 sees no call."""
    head = change(repo, {
        "frappe_app/handlers.py": (CHECK_ITEM, CHECK_ITEM + '''    if frappe.db.get_value("Item", doc.item_code, "disabled") and "Field Sales Manager" not in frappe.get_roles():
        frappe.throw(frappe._("Disabled item"), frappe._dict())
'''),
        "frappe_app/pricing.py": "from erpnext.stock.get_item_details import get_price_list_rate\n\n\n"
                                 "def price(args):\n    return get_price_list_rate(args, None)\n"})
    proof = found(repo, tmp_path, head, "proof")
    assert [x.split(",")[0] for x in proof["B1"]] == [
        "frappe_app.handlers.check_item calls frappe.db.get_value",
        "frappe_app.pricing.price calls erpnext.stock.get_item_details.get_price_list_rate"]
    assert proof["B1"][0].endswith("and no trusted entry in specs/FO-1/contracts.py names it")
    assert [x.split()[0] for x in proof["B2"]] == ["frappe_app/pricing.py"]
    assert "specs/FO-1/build-plan.md" in proof["B2"][0]
    assert proof["R-GUARD"] == [] and proof["R-ACCESS"] == []  # R-ACCESS acts in the test lane only

    test = found(repo, tmp_path, head, "test")
    assert test["B1"] == [] and test["R-ACCESS"] == ["frappe_app.handlers.check_item calls frappe.get_roles"]
    assert found(repo, tmp_path, head, "proof", graph=EMPTY_GRAPH)["B1"] == []
    assert found(repo, tmp_path, head, "proof", graph=EMPTY_GRAPH)["B2"] == proof["B2"]

    base = git(repo, "rev-parse", "main")
    capsys.readouterr()
    assert main(["check", "--repo", str(repo), "--base", base, "--head", head, "--item", "FO-1", "--lane", "proof"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "B1 fail" and out[1].startswith("  frappe_app.handlers.check_item calls frappe.db.get_value")
    assert "R-COPY pass" in out and "R-GUARD pass" in out
    assert main(["check", "--repo", str(repo), "--base", base, "--head", base, "--item", "FO-1", "--lane", "test"]) == 0


def test_b2_counts_a_new_packages_init_as_planned_and_leaves_test_files_out(repo, tmp_path):
    """Plans name files by path, so a package's __init__.py counts as named when the plan names a path under its
    directory. Test files are left out: verify itself asks the fix agent for a test the plan never named."""
    head = change(repo, {
        "specs/FO-1/build-plan.md": "## Tasks\n1. Files: `frappe_app/discounts/policy.py`.\n",
        "frappe_app/discounts/__init__.py": "",
        "frappe_app/discounts/policy.py": "def cap():\n    return 20\n",
        "frappe_app/tests/test_policy.py": "def test_cap():\n    assert True\n",
        "frappe_app/test_cap.py": "def test_cap():\n    assert True\n",
        "frappe_app/extra.py": "def orphan():\n    return None\n"})
    assert found(repo, tmp_path, head, "test")["B2"] == [
        "frappe_app/extra.py changed, and specs/FO-1/build-plan.md names it by neither path nor module"]


def test_b3_reaches_changed_code_through_calls_doc_event_dispatch_after_install_and_patches(repo, tmp_path):
    """A test module that names Field Order reaches the handlers of its events (and the "*" events), and through
    calls what they call; the test site also runs the after_install hooks and the patches.txt modules. Only the
    function nothing reaches fires. Without the graph only the entry points themselves are reached."""
    head = change(repo, {
        "frappe_app/handlers.py": ("if discount_percent <= 20", "if discount_percent <= 25"),
        "frappe_app/extra.py": "def orphan():\n    return None\n",
        "frappe_app/install.py": ('"label": "Order Source"', '"label": "Source of the order"'),
        "frappe_app/hooks.py": ('app_publisher = "ontofactory tests"\n',
                                'app_publisher = "ontofactory tests"\nafter_install = ["frappe_app.install.make_order_source"]\n'),
        "frappe_app/patches.txt": "[pre_model_sync]\n# a comment\n\n[post_model_sync]\nfrappe_app.patches.backfill #2026-11-28\n"
                                  "execute:frappe.db.commit()\n",
        "frappe_app/patches/__init__.py": "",
        "frappe_app/patches/backfill.py": "def execute():\n    helper()\n\n\ndef helper():\n    return None\n",
        "frappe_app/test_handlers.py": 'import frappe\n\n\nclass TestHandlers:\n    def test_validate(self):\n'
                                       '        frappe.get_doc({"doctype": "Field Order", "customer": "C"}).insert()\n'})
    assert found(repo, tmp_path, head, "test")["B3"] == [
        "frappe_app.extra.orphan: no test reaches it through calls, DocEvent dispatch, after_install or patches.txt"]
    blind = [x.split(":")[0] for x in found(repo, tmp_path, head, "test", graph=EMPTY_GRAPH)["B3"]]
    assert blind == ["frappe_app.extra.orphan", "frappe_app.handlers.required_approval", "frappe_app.patches.backfill.helper"]


def test_r_copy_wants_explicit_copy_flags_on_new_fields_of_submittable_doctypes_and_an_intent_for_them(repo, tmp_path):
    """Field Order is submittable in its metadata; Field Order Item is a child table. A field from a literal
    create_custom_fields call counts as much as one in DocType JSON. The ontology says which DocType is submittable
    and which flags a field states, so without it R-COPY sees nothing."""
    bare = change(repo, {
        ORDER_JSON: with_fields(ORDER_JSON, {"fieldname": "region_code", "fieldtype": "Data", "label": "Region Code"}),
        ITEM_JSON: with_fields(ITEM_JSON, {"fieldname": "note", "fieldtype": "Data", "label": "Note"}),
        "frappe_app/channel.py": "from frappe.custom.doctype.custom_field.custom_field import create_custom_fields\n\n\n"
                                 "def make_channel():\n    create_custom_fields({'Field Order': [{'fieldname': 'channel', "
                                 "'label': 'Channel', 'no_copy': 1}]})\n"})
    assert found(repo, tmp_path, bare, "test")["R-COPY"] == [
        "Field Order.channel is on submittable Field Order and does not set allow_on_submit explicitly",
        "Field Order.region_code is on submittable Field Order and does not set no_copy or allow_on_submit explicitly",
        "specs/FO-1/intent.md does not state Duplicate and Amend behaviour for Field Order.channel, "
        "Field Order.region_code"]
    assert found(repo, tmp_path, bare, "test", ontology=EMPTY_ONTOLOGY)["R-COPY"] == []

    stated = change(repo, {
        ORDER_JSON: with_fields(ORDER_JSON, {"fieldname": "region_code", "fieldtype": "Data", "label": "Region Code",
                                             "no_copy": 1, "allow_on_submit": 0}),
        "specs/FO-1/intent.md": ("- R3: Credit hold blocks submission.\n",
                                 "- R3: Credit hold blocks submission.\n- R4: Duplicate clears the region code; "
                                 "Amend keeps it.\n")})
    assert found(repo, tmp_path, stated, "proof")["R-COPY"] == []


def test_r_money_flags_test_lane_changes_that_touch_money_fields(repo, tmp_path):
    """line_amount is a helper the on_submit handler passes its doc and rows to, so the ontology types them: it reads
    a Currency and a Percent field. It also reads qty, a field [ontology] money_fields names: a money-list hit is read
    from the function's own code by field name, so it needs no ontology and an empty one leaves it (gates/MISSION.md
    check 4: money-list hits cannot earn the ontology credit)."""
    head = change(repo, {"frappe_app/handlers.py": ("return line.qty * line.rate * (100 - order.discount_percent) / 100",
                                                    "return round(line.qty * line.rate * (100 - order.discount_percent) / 100, 2)")})
    listed = "frappe_app.handlers.line_amount reads qty, which [ontology] money_fields lists as Field Order Item.qty"
    assert sorted(found(repo, tmp_path, head, "test")["R-MONEY"]) == [
        "frappe_app.handlers.line_amount reads Field Order Item.rate, a Currency field",
        "frappe_app.handlers.line_amount reads Field Order.discount_percent, a Percent field", listed]
    assert found(repo, tmp_path, head, "proof")["R-MONEY"] == []  # the proof lane is where money changes belong
    assert found(repo, tmp_path, head, "test", ontology=EMPTY_ONTOLOGY)["R-MONEY"] == [listed]
    assert found(repo, tmp_path, head, "test", graph=EMPTY_GRAPH)["R-MONEY"] == found(repo, tmp_path, head, "test")[
        "R-MONEY"]


def test_r_access_flags_docperm_rows_field_levels_permission_hooks_and_role_calls(repo, tmp_path):
    head = change(repo, {
        ORDER_JSON: with_fields(ORDER_JSON, {"fieldname": "margin", "fieldtype": "Currency", "label": "Margin",
                                             "permlevel": 2, "no_copy": 1, "allow_on_submit": 0},
                                permissions=[*json.loads((APP / "field_sales/doctype/field_order/field_order.json")
                                                         .read_text(encoding="utf-8"))["permissions"],
                                             {"role": "Auditor", "write": 1}]),
        "frappe_app/hooks.py": ('app_publisher = "ontofactory tests"\n',
                                'app_publisher = "ontofactory tests"\n'
                                'has_permission = {"Field Order": "frappe_app.perms.has_permission"}\n'),
        "frappe_app/perms.py": "import frappe\n\n\ndef has_permission(doc, ptype=None, user=None):\n"
                               "    return 'Auditor' in frappe.get_roles(user)\n"})
    access = found(repo, tmp_path, head, "test")["R-ACCESS"]
    assert access == [f"{ORDER_JSON}: its DocPerm rows changed", "Field Order.margin has permlevel 2",
                      "frappe_app/hooks.py: has_permission changed", "frappe_app.perms.has_permission is a permission hook",
                      "frappe_app.perms.has_permission calls frappe.get_roles"]
    # only the field level comes from the ontology; the role call comes from the code graph, as B1 reads calls
    assert found(repo, tmp_path, head, "test", ontology=EMPTY_ONTOLOGY)["R-ACCESS"] == [*access[:1], *access[2:]]
    assert found(repo, tmp_path, head, "test", graph=EMPTY_GRAPH)["R-ACCESS"] == access[:4]
    assert found(repo, tmp_path, head, "proof")["R-ACCESS"] == []


def test_r_guard_wants_each_guard_to_name_a_symbol_doc_event_doctype_or_field(repo, tmp_path):
    """A prose guard is flagged (LFS-1's nine are); a node only the spec made does not count as resolved."""
    entries = "".join(f'spec.trusted("{tid}", guards="{guards}", assumes="x", test="tests/test_x.py::test_{tid}")\n'
                      for tid, guards in (("T2", "the session user's roles"), ("T3", "Field Order.validate"),
                                          ("T4", "Field Order"), ("T5", "Field Order.discount_percent"),
                                          ("T6", "frappe_app.handlers:required_approval"), ("T7", "frappe_app.nowhere")))
    contracts = (APP / "specs" / "FO-1" / "contracts.py").read_text(encoding="utf-8")
    head = change(repo, {"specs/FO-1/contracts.py": contracts + entries})
    guard = found(repo, tmp_path, head, "proof")["R-GUARD"]
    assert [x.split()[0] for x in guard] == ["T2", "T7"]
    assert guard[0] == ("T2 guards \"the session user's roles\", which names no Symbol, DocEvent, DocType or Field "
                        "of the ontology")
    assert found(repo, tmp_path, head, "test")["R-GUARD"] == []
    assert [x.split()[0] for x in found(repo, tmp_path, head, "proof", ontology=EMPTY_ONTOLOGY)["R-GUARD"]] == [
        "T1", "T2", "T3", "T4", "T5", "T6", "T7"]


# ---------------------------------------------------------------- replay of check lines
def write(log, *lines):
    for fields in lines:
        attempts.append(log, {"ts": "2026-11-28T09:00:00+00:00", "item": "FO-1", "ontofactory_commit": AT,
                              "sha": fields.get("head") or fields.get("base") or "b" * 40, **fields})
    return log


def lane(name):
    return {"kind": "human", "action": "lane", "approver_kind": "person", "active_minutes": 1, "lane": name}


def rechained(log, seq, **changes):
    out, prev = [], attempts.GENESIS
    for data in log.read_bytes().splitlines():
        rec = dict(json.loads(data), prev=prev, **(changes if json.loads(data)["seq"] == seq else {}))
        out.append(json.dumps(rec, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        prev = attempts.sha256(out[-1])
    path = log.with_name(f"rechained-{seq}.jsonl")
    path.write_bytes(b"\n".join(out) + b"\n")
    return path


def test_check_lines_replay_from_git_objects_and_the_lane_the_record_gives(repo, tmp_path, capsys):
    """The lines are what the runner writes for B1 firing on a proof-lane change. Replay recomputes each from the
    diff, takes the lane from the item's lines before it (here a person's lane line, then a move to the test lane),
    refuses a forged verdict, recomputes an empty diff when the gate sets head to base, and under --graph or
    --ontology answers with the verdict the emptied input gives."""
    base = git(repo, "rev-parse", "main")
    head = change(repo, {"frappe_app/handlers.py": (CHECK_ITEM, CHECK_ITEM + "    frappe.db.get_value('Item', doc.item_code)\n")})
    proof = found(repo, tmp_path, head, "proof")
    assert fired(proof) == ["B1", "B3"]  # nothing names the new call, and no test reaches check_item
    lines = [{"kind": "decision", "rule": rule, "verdict": "fail" if proof[rule] else "pass", "acted": False,
              "rule_version": 1, "base": base, "head": head} for rule in attempts.CHECK_RULES]
    b1 = {**lines[0], "verdict": "pass"}  # in the test lane, B1 does not apply
    log = write(tmp_path / "attempts.jsonl", lane("proof"), *lines, lane("test"), b1)
    replay = ["replay", "--repo", str(repo), "--item", "FO-1", "--at", AT, "--record"]
    capsys.readouterr()
    assert main([*replay, str(log)]) == 0
    assert capsys.readouterr().out.splitlines() == [f"{n} match" for n in (*range(2, 9), 10)]

    assert main([*replay, str(rechained(log, 2, verdict="pass"))]) == 1
    assert capsys.readouterr().out.splitlines()[0] == "2 MISMATCH verdict fail (recorded pass)"
    assert main([*replay, str(rechained(log, 2, head=base, verdict="pass"))]) == 0  # the gate's positive control
    assert capsys.readouterr().out.splitlines()[0] == "2 match"

    graph, ontology = tmp_path / "graph.json", tmp_path / "ontology.json"
    graph.write_text(json.dumps(EMPTY_GRAPH), encoding="utf-8")
    ontology.write_text(json.dumps(EMPTY_ONTOLOGY), encoding="utf-8")
    assert main([*replay, str(log), "--graph", str(graph)]) == 0
    out = capsys.readouterr().out.splitlines()
    # B1 sees no call; B3 still fires, since nothing reaches check_item; T1's frappe.get_roles is known only from the
    # calls the graph records, so R-GUARD fires too
    assert [line.split()[:2] for line in out[:7]] == [["2", "pass"], ["3", "pass"], ["4", "fail"], ["5", "pass"],
                                                      ["6", "pass"], ["7", "pass"], ["8", "fail"]]
    assert all(f"graph={attempts.sha256(graph.read_bytes())}" in line for line in out)
    assert main([*replay, str(log), "--ontology", str(ontology)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[6].split()[:2] == ["8", "fail"]  # T1's guard names nothing an empty ontology has
    assert all(f"ontology={attempts.sha256(ontology.read_bytes())}" in line for line in out)
    assert main([*replay, str(log), "--lean"]) == 0  # LEAN runs no checks
    assert capsys.readouterr().out.split()[1::2] == ["pass"] * 8


def test_a_check_line_with_no_lane_before_it_is_not_recomputed(repo, tmp_path, capsys):
    base = git(repo, "rev-parse", "main")
    log = write(tmp_path / "attempts.jsonl", {"kind": "decision", "rule": "B2", "verdict": "pass", "acted": False,
                                              "rule_version": 1, "base": base, "head": base})
    assert main(["replay", "--repo", str(repo), "--item", "FO-1", "--at", AT, "--record", str(log)]) == 1
    assert capsys.readouterr().out.startswith("1 MISMATCH B2: no route, escalation or lane line")


# ---------------------------------------------------------------- the rules on a Django app (SPEC sections 2.4, 5.1)
DJANGO_APP = Path(__file__).parent / "fixtures" / "django_app"
DJANGO_CONFIG = """[ontology]
adapters = ["django"]
code_paths = ["src"]
graph_paths = ["src"]
framework_packages = ["djmoney", "django_fsm"]
access_calls = ["shop.auth.check_role"]
role_maps = ["shop.roles:role_tables"]
transition_decorators = ["shop.states.shop_transition"]
"""
SH_CONTRACTS = """from ontofactory.pdd.spec import Spec

spec = Spec("shop.models:PricedMixin.calculate_total", item="SH-1")
spec.trusted("T1", guards="shop.Order.post_save", assumes="Django runs shop.models.order_saved after each Order save",
             test="src/shop/tests.py::OrderTest::test_create")
spec.trusted("T2", guards="the session user's roles", assumes="x", test="src/shop/tests.py::OrderTest::test_list")
"""
NO_TEST = (": no test reaches it through calls, signal, save and transition dispatch, URL names, data migrations or "
           "AppConfig.ready")


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    """The Django fixture app under src/, with item SH-1's spec: a plan that names models.py and api.py, and contracts
    whose T1 guards a model event and T2 names nothing."""
    root = tmp_path_factory.mktemp("check-django") / "repo"
    shutil.copytree(DJANGO_APP, root / "src", ignore=shutil.ignore_patterns("__pycache__"))
    spec = root / "specs" / "SH-1"
    spec.mkdir(parents=True)
    (spec / "build-plan.md").write_text("## Tasks\n1. Files: `src/shop/models.py`, `src/shop/api.py`.\n",
                                        encoding="utf-8")
    (spec / "intent.md").write_text("# Intent: SH-1\n\n## Requirements\n- R1: an order stores its total.\n",
                                    encoding="utf-8")
    (spec / "contracts.py").write_text(SH_CONTRACTS, encoding="utf-8")
    (root / ".ontofactory").mkdir()
    (root / ".ontofactory" / "config.toml").write_text(DJANGO_CONFIG, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    for key, value in (("user.name", "t"), ("user.email", "t@example.test"), ("commit.gpgsign", "false"),
                       ("core.autocrlf", "false")):
        git(root, "config", key, value)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def edit(repo, files):
    """A commit on top of main that makes each (old, new) replacement, old occurring in the file."""
    git(repo, "checkout", "-q", "--detach", "main")
    for name, pairs in files.items():
        path = repo / name
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            assert old in text, (name, old)
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return git(repo, "rev-parse", "HEAD")


def shop_run(repo, tmp_path, head, lane, work=None):
    inputs = Inputs(repo, work or tempfile.mkdtemp(dir=tmp_path))
    return run(inputs, git(repo, "rev-parse", "main"), head, "SH-1", lane)


def test_django_b1_counts_framework_packages_and_b3_reaches_through_a_save_event(shop, tmp_path):
    """Money is djmoney's, a framework package of the config; gettext_lazy (bound to _) is left out. Order is a model
    the test module imports, so PricedMixin.save handles Event:shop.Order.save and reaches calculate_total, while no
    test reaches order_summary. T1 guards a model event; T2 names nothing."""
    head = edit(shop, {
        "src/shop/models.py": [("from django_fsm import transition\n",
                                "from django_fsm import transition\nfrom djmoney.money import Money\n"),
                               ("        total = 0\n", '        total = Money(0, "EUR")\n        _("a total")\n')],
        "src/shop/api.py": [("    return None\n", "    return []\n")]})
    proof = shop_run(shop, tmp_path, head, "proof")
    assert proof["B1"] == ["shop.models.PricedMixin.calculate_total calls djmoney.money.Money, and no trusted entry "
                           "in specs/SH-1/contracts.py names it"]
    assert proof["B2"] == [] and proof["R-COPY"] == []
    assert proof["B3"] == ["shop.api.order_summary" + NO_TEST]
    assert proof["R-GUARD"] == ["T2 guards \"the session user's roles\", which names no Symbol, Event, Model or Field "
                                "of the ontology"]


def test_django_b3_reaches_through_url_names_signals_data_migrations_and_ready(shop, tmp_path):
    """get_queryset: tests.py reverses api-order-list, which OrderList serves, and OrderMixin is its base. order_saved:
    a post_save receiver for Order. fill_totals: passed to RunPython. warm_cache: ShopConfig.ready calls it. No test
    names OrderLine or api-line-list, so perform_create stays unreached."""
    head = edit(shop, {
        "src/shop/api.py": [("        return Order.objects.all()\n", "        return Order.objects.all().distinct()\n"),
                            ("        serializer.save()\n", "        serializer.save(force=True)\n")],
        "src/shop/models.py": [("        print(instance.customer)\n", "        print(instance.customer, created)\n")],
        "src/shop/migrations/0002_fill_totals.py": [("        order.save()\n",
                                                     "        order.save(update_fields=None)\n")],
        "src/shop/tasks.py": [("    return []\n", "    return [1]\n")]})
    assert shop_run(shop, tmp_path, head, "test")["B3"] == ["shop.api.LineViewSet.perform_create" + NO_TEST]


def test_django_r_access_flags_role_maps_permission_declarations_hooks_and_access_calls(shop, tmp_path):
    head = edit(shop, {
        "src/shop/roles.py": [('"shop_line", "shop_customer"]', '"shop_line"]')],
        "src/shop/permissions.py": [('"""Allow sales staff."""', '"""Allow the sales staff."""'),
                                    ('"""Allow users who may change orders."""',
                                     '"""Allow the users who may change orders."""')],
        "src/shop/api.py": [("    permission_classes = [OrderPermission]\n", "    permission_classes = []\n")],
        "src/shop/models.py": [('permissions = [("approve_order", "Can approve an order")]', "permissions = []")]})
    assert shop_run(shop, tmp_path, head, "test")["R-ACCESS"] == [
        "src/shop/roles.py: its role map changed",
        "src/shop/api.py: permission_classes of OrderList changed",
        "src/shop/models.py: Meta.permissions of Order changed",
        "shop.permissions.OrderPermission.has_object_permission is a permission hook",
        "shop.permissions.OrderPermission.has_object_permission calls request.user.has_perm",
        "shop.permissions.OrderPermission.has_permission is a permission hook",
        "shop.permissions.OrderPermission.has_permission calls shop.auth.check_role"]


def test_django_r_access_counts_the_hooks_of_every_drf_permission_class_and_of_its_project_bases(shop, tmp_path):
    """StaffPermission subclasses DRF's IsAdminUser, not BasePermission, and inherits has_permission from the project
    mixin ScopeMixin: both hooks decide access."""
    head = edit(shop, {"src/shop/permissions.py": [('"""Allow staff."""', '"""Allow the staff."""'),
                                                   ('"""Allow a token with the staff scope."""',
                                                    '"""Allow a token that has the staff scope."""')]})
    assert shop_run(shop, tmp_path, head, "test")["R-ACCESS"] == [
        "shop.permissions.ScopeMixin.has_permission is a permission hook",
        "shop.permissions.StaffPermission.has_object_permission is a permission hook"]


def test_django_b2_leaves_out_test_modules_by_django_s_pattern(shop, tmp_path):
    """tests.py is a test module by Django's test*.py pattern, so a test the plan never named fires no B2."""
    head = edit(shop, {"src/shop/tests.py": [("    def test_create(self):\n",
                                              "    def test_none(self):\n"
                                              "        self.assertFalse(Order.objects.exists())\n\n"
                                              "    def test_create(self):\n")]})
    assert shop_run(shop, tmp_path, head, "proof")["B2"] == []


def test_django_r_money_reads_typed_field_flow_and_a_new_field_fires_nothing(shop, tmp_path):
    """update_total is a mixin method seeded with self typed as Order, so it writes Order's money field. A new text
    field on Order changes no function, and Django states no copy rules, so every rule is quiet."""
    head = edit(shop, {"src/shop/models.py": [("        if commit:\n", "        if commit and self.pk:\n")]})
    test = shop_run(shop, tmp_path, head, "test")
    assert test["R-MONEY"] == ["shop.models.PricedMixin.update_total writes shop.Order.total, a PriceField field"]
    assert fired(test) == ["R-MONEY"]
    head = edit(shop, {"src/shop/models.py": [("    priority = ",
                                               "    region = models.CharField(max_length=8, blank=True)\n"
                                               "    priority = ")]})
    work = tempfile.mkdtemp(dir=tmp_path)
    assert fired(shop_run(shop, tmp_path, head, "test", work)) == []
    assert fired(shop_run(shop, tmp_path, head, "proof", work)) == ["R-GUARD"]  # T2 only
    region = Inputs(shop, work).at(head).ontology.get("Field:shop.Order.region")
    assert region["props"]["semtype"] == "text"

