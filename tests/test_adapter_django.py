"""The Django adapter (SPEC section 2.4) on the fixture app in tests/fixtures/django_app, read with ast: no Django is
installed or imported. The app has an abstract mixin with a money field of a project subclass, a related_name with
CASCADE, a receiver, a save override and two transitions, an alias property, URL names and a router, a role map keyed
by a string enum, an AppConfig.ready, a RunPython migration and a test module."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ontofactory import adapters
from ontofactory.ast_index import build_code_graph
from ontofactory.config import from_dict
from ontofactory.ontology import NEUTRAL_WORDS, build_ontology
from ontofactory.ontology.words import show_id

APP = Path(__file__).parent / "fixtures" / "django_app"
SRC = Path(__file__).resolve().parents[1] / "src"
SETTINGS = {"role_maps": ["shop.roles:role_tables"], "transition_decorators": ["shop.states.shop_transition"]}


def build(**extra):
    return build_ontology({"adapters": ["django"]}, root=APP, code_paths=["."], **SETTINGS,
                          code_graph=build_code_graph([APP], "pyast"), **extra)


@pytest.fixture(scope="module")
def onto():
    return build()


def props(onto, nid):
    node = onto.get(nid)
    assert node is not None, f"no node {nid}"
    return node["props"]


def confirmed(onto, src, rel, dst):
    edge = onto.edges.get((src, rel, dst))
    return edge is not None and edge["status"] == "confirmed"


def test_the_build_is_valid_and_names_its_adapter(onto):
    assert onto.validate() == []
    assert onto.meta == {"adapters": {"django": 1}}


def test_concrete_models_are_entities_keyed_app_label_dot_class(onto):
    order = onto.get("Entity:shop.Order")
    assert (order["label"], order["props"]) == ("Sales Order", {"module": "shop", "table": "shop_order"})
    assert onto.get("Entity:shop.OrderLine")["label"] == "Order Line"  # the class name split into words
    assert props(onto, "Entity:shop.OrderLine")["table"] == "shop_line"  # Meta.db_table
    assert props(onto, "Entity:catalog.Product") == {"module": "catalog", "table": "catalog_product"}
    assert onto.get("Entity:shop.PricedMixin") is None  # Meta.abstract
    assert props(onto, "Entity:auth.User") == {"stub": True}  # settings.AUTH_USER_MODEL
    for model in ("shop.Order", "shop.OrderLine", "shop.Customer", "catalog.Product"):
        module, name = model.split(".")
        assert confirmed(onto, f"Symbol:{module}.models.{name}", "implements", f"Entity:{model}")


def test_fields_carry_the_native_class_a_semtype_and_the_flags_their_keywords_state(onto):
    total = onto.get("Field:shop.Order.total")  # declared on the abstract mixin, passed to the concrete model
    assert total["label"] == "Total"
    assert total["props"] == {"entity": "shop.Order", "fieldname": "total", "fieldtype": "PriceField",
                              "semtype": "money", "required": False}
    assert props(onto, "Field:shop.Order.total_currency")["semtype"] == "currency"
    assert props(onto, "Field:shop.Order.reference") == {
        "entity": "shop.Order", "fieldname": "reference", "fieldtype": "CharField", "semtype": "text", "unique": True}
    assert props(onto, "Field:shop.Order.placed") == {
        "entity": "shop.Order", "fieldname": "placed", "fieldtype": "DateTimeField", "semtype": "temporal",
        "column": "placed_at", "required": False, "read_only": True}
    assert props(onto, "Field:shop.Order.priority")["semtype"] == "enum"  # a literal choices=
    assert props(onto, "Field:shop.Order.priority")["default"] == "low"
    assert (props(onto, "Field:shop.Order.status")["semtype"], props(onto, "Field:shop.Order.status")["default"]) \
        == ("status", 10)  # the configured transition's field=status
    assert props(onto, "Field:shop.OrderLine.state")["semtype"] == "status"  # django_fsm's transition, field="state"
    assert props(onto, "Field:shop.OrderLine.quantity")["semtype"] == "number"
    assert props(onto, "Field:shop.Customer.vip")["semtype"] == "boolean"
    assert props(onto, "Field:catalog.Product.sku")["semtype"] == "identifier"  # SlugField
    assert props(onto, "Field:shop.Order.id") == {"entity": "shop.Order", "fieldname": "id", "fieldtype": "AutoField",
                                                  "semtype": "identifier"}  # implicit primary key
    assert props(onto, "Field:shop.Customer.uid")["semtype"] == "identifier"  # UUIDField with primary_key
    assert onto.get("Field:shop.Customer.id") is None


def test_an_alias_property_is_a_field_with_its_targets_type(onto):
    assert props(onto, "Field:shop.OrderLine.amount") == {
        "entity": "shop.OrderLine", "fieldname": "amount", "fieldtype": "PriceField", "semtype": "money",
        "alias_of": "price"}


def test_relations_link_to_their_targets_and_related_names_add_children(onto):
    customer = props(onto, "Field:shop.Order.customer")
    assert (customer["semtype"], customer["target"], customer["fieldtype"]) == ("reference", "shop.Customer",
                                                                               "ForeignKey")
    assert confirmed(onto, "Field:shop.Order.customer", "linksTo", "Entity:shop.Customer")  # "Customer": same app
    assert confirmed(onto, "Field:shop.Order.created_by", "linksTo", "Entity:auth.User")
    assert confirmed(onto, "Field:shop.OrderLine.order", "linksTo", "Entity:shop.Order")  # a class
    assert confirmed(onto, "Field:shop.OrderLine.product", "linksTo", "Entity:catalog.Product")  # "app.Model"
    assert props(onto, "Field:shop.Order.lines") == {"entity": "shop.Order", "fieldname": "lines",
                                                     "fieldtype": "reverse", "semtype": "children",
                                                     "target": "shop.OrderLine"}
    assert confirmed(onto, "Entity:shop.Order", "hasChild", "Entity:shop.OrderLine")  # on_delete=CASCADE
    assert props(onto, "Field:shop.Customer.orders")["target"] == "shop.Order"
    assert ("Entity:shop.Customer", "hasChild", "Entity:shop.Order") not in onto.edges  # PROTECT
    assert onto.get("Field:auth.User.+") is None  # related_name="+" adds nothing


def test_declared_and_rule_found_personal_data(onto):
    assert (props(onto, "Field:shop.Customer.email")["pii"], props(onto, "Field:shop.Customer.email")["pii_from"]) \
        == ("email_address", "declared")  # EmailField
    assert (props(onto, "Field:shop.Customer.phone")["pii"], props(onto, "Field:shop.Customer.phone")["pii_from"]) \
        == ("phone_number", "autoontology.rules")


def test_a_role_map_grants_its_tables_and_skips_later_changes_with_a_warning(onto):
    granted = sorted((e["src"], e["rel"], e["dst"]) for e in onto.edges.values() if e["src"].startswith("Role:"))
    assert granted == sorted((f"Role:{role}", rel, f"Entity:{model}") for role, model in (
        ("sales", "shop.Order"), ("sales", "shop.OrderLine"), ("sales", "shop.Customer"),
        ("stock", "catalog.Product"), ("stock", "auth.User")) for rel in ("canRead", "canWrite"))
    assert onto.get("Role:admin") is not None  # auth_group names no model, so the role grants nothing
    warnings = "\n".join(onto.report["warnings"])
    assert "auth_group" in warnings
    assert "shop/roles.py:23" in warnings  # the append after the dict is built is skipped


def test_signals_overrides_and_transitions_are_events_with_handlers(onto):
    for handler, event in (("shop.models.order_saved", "shop.Order.post_save"),
                           ("shop.models.user_saved", "auth.User.post_save"),  # sender=get_user_model()
                           ("shop.models.PricedMixin.save", "shop.Order.save"),
                           ("shop.models.Order.issue", "shop.Order.issue"),
                           ("shop.models.OrderLine.ship", "shop.OrderLine.ship")):
        assert confirmed(onto, f"Symbol:{handler}", "handles", f"Event:{event}"), event
        entity = event.rsplit(".", 1)[0]
        assert confirmed(onto, f"Event:{event}", "on", f"Entity:{entity}")
        assert props(onto, f"Event:{event}") == {"entity": entity, "event": event.rsplit(".", 1)[1]}
    assert onto.get("Event:shop.PricedMixin.save") is None


def test_field_flow_types_self_instance_and_child_rows(onto):
    assert confirmed(onto, "Symbol:shop.models.PricedMixin.update_total", "writesField", "Field:shop.Order.total")
    assert confirmed(onto, "Symbol:shop.models.PricedMixin.calculate_total", "readsField",
                     "Field:shop.OrderLine.amount")  # for line in self.lines.all()
    assert confirmed(onto, "Symbol:shop.models.order_saved", "readsField", "Field:shop.Order.customer")
    assert confirmed(onto, "Symbol:shop.models.Order.issue", "writesField", "Field:shop.Order.placed")


def test_url_names_and_router_basenames_are_entry_points(onto):
    for name, view in (("api-order-list", "shop.api.OrderList"), ("api-order-summary", "shop.api.order_summary"),
                       ("api-line-list", "shop.api.LineViewSet"), ("api-line-detail", "shop.api.LineViewSet")):
        assert props(onto, f"EntryPoint:{name}") == {"name": name, "kind": "url"}
        assert confirmed(onto, f"Symbol:{view}", "serves", f"EntryPoint:{name}")
    assert len(onto.nodes_of("EntryPoint")) == 4


def test_two_hash_seeds_save_the_same_bytes(tmp_path):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from tests_build import build; "
            "build().save(sys.argv[2])")
    helper = tmp_path / "tests_build.py"
    helper.write_text(
        "from pathlib import Path\nfrom ontofactory.ast_index import build_code_graph\n"
        "from ontofactory.ontology import build_ontology\n"
        f"APP = Path({str(APP)!r})\n"
        f"def build():\n    return build_ontology({{'adapters': ['django']}}, root=APP, code_paths=['.'], "
        f"code_graph=build_code_graph([APP], 'pyast'), **{SETTINGS!r})\n", encoding="utf-8")
    saved = []
    for seed in ("0", "12345"):
        out = tmp_path / f"{seed}.json"
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(SRC)}
        subprocess.run([sys.executable, "-c", code, str(tmp_path), str(out)], check=True, env=env)
        saved.append(out.read_bytes())
    assert saved[0] == saved[1]


def test_the_django_words_and_keys():
    config = from_dict({"ontology": {"role_maps": ["shop.roles:role_tables"]}})
    assert config.ontology.settings == {"role_maps": ["shop.roles:role_tables"]}
    assert [a.name for a in adapters.enabled(config)] == ["django"]
    words = adapters.words(config)
    assert set(words) == set(NEUTRAL_WORDS)
    assert (words["Entity"], words["Entities"], words["Event"], words["entities_key"], words["implements_note"]) == (
        "Model", "Models", "Event", "models", "model class of")
    assert show_id("Entity:order.SalesOrder", words) == "Model:order.SalesOrder"
    django = adapters.available()["django"]
    assert django.test_module("tests") and django.test_module("test_api") and not django.test_module("unit_test")
    assert set(django.owns) == {"role_maps", "transition_decorators"}
