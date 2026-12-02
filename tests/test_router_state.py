"""routing_hits and routing_state (router/state.py): the concepts the routing path reads, and the code-graph and
ontology facts Decision-1.1 decides the lane from."""

import json

from ontofactory.ontology import Ontology, concepts_for_text
from ontofactory.router.state import BODY_KEEP, GENERIC_ROLES, STATE_MAX_CHARS, canonical, routing_hits, routing_state

PERMS = ("canRead", "canWrite", "canSubmit")
TEXT = ("Approval for big discounts on sales orders", "Above 20 percent needs a director.")


def shop() -> Ontology:
    """A Sales Order with a Percent, two Currency (grand_total and its company-currency mirror base_grand_total), a
    Float and a Link field; a handler of two of its events that calls framework code, an app helper and an app
    function, which reads the Percent field and the child table's Currency rate under three contracts; roles, the
    catch-all All among them; a child table, a Delivery Note with the same Link field, and a Page only System Manager
    opens. The edges are the ones the ontology build and the code graph make (ontology/schema.py)."""
    onto = Ontology()
    for doctype in ("Sales Order", "Sales Order Item", "Delivery Note", "Page"):
        onto.add_node(f"DocType:{doctype}")
    for doctype, name, label, fieldtype in (
            ("Sales Order", "base_grand_total", "Grand Total (Company Currency)", "Currency"),
            ("Sales Order", "discount_percentage", "Discount (%)", "Percent"),
            ("Sales Order", "grand_total", "Grand Total", "Currency"),
            ("Sales Order", "additional_discount_percentage", "Additional Discount Percentage", "Float"),
            ("Sales Order", "customer", "Customer", "Link"), ("Delivery Note", "customer", "Customer", "Link"),
            ("Sales Order Item", "rate", "Rate", "Currency")):
        onto.add_node(f"Field:{doctype}.{name}", label=label,
                      props={"doctype": doctype, "fieldname": name, "fieldtype": fieldtype})
        onto.add_edge(f"DocType:{doctype}", "hasField", f"Field:{doctype}.{name}")
    check, decide, helper = "Symbol:shop.approval.check", "Symbol:shop.policy.decide", "Symbol:shop.approval.helper"
    for event in ("validate", "on_submit"):
        onto.add_node(f"DocEvent:Sales Order.{event}", props={"doctype": "Sales Order", "event": event})
        onto.add_edge(f"DocEvent:Sales Order.{event}", "on", "DocType:Sales Order")
        onto.add_edge(check, "handles", f"DocEvent:Sales Order.{event}")
    for symbol, module in ((check, "Module:shop.approval"), (decide, "Module:shop.policy"),
                           (helper, "Module:shop.approval")):
        onto.add_node(module)
        onto.add_node(symbol, props={"kind": "function"})
        onto.add_edge(module, "defines", symbol)
    onto.add_node("Symbol:frappe.throw", props={"kind": "external"})
    onto.add_edge(check, "calls", "Symbol:frappe.throw")
    onto.add_edge(check, "calls", helper)
    onto.add_edge(check, "calls", decide)
    onto.add_edge(check, "calls", "Symbol:shop.approval.guess", status="proposed")  # an inferred edge is no fact
    onto.add_edge(decide, "readsField", "Field:Sales Order.discount_percentage")
    onto.add_edge(decide, "readsField", "Field:Sales Order Item.rate")
    for n in (10, 2, 1):
        onto.add_node(f"Contract:SO-1.C{n}", props={"clause": f"C{n}", "text": f"rule {n}"})
        onto.add_edge(f"Contract:SO-1.C{n}", "constrains", decide)
    for role, doctype, rels in (("Sales Manager", "Sales Order", PERMS), ("All", "Sales Order", PERMS[:1]),
                                ("System Manager", "Page", PERMS[:2])):
        onto.add_node(f"Role:{role}")
        for rel in rels:
            onto.add_edge(f"Role:{role}", rel, f"DocType:{doctype}")
    for role in ("Guest", "Desk User", "Employee"):
        onto.add_node(f"Role:{role}")
    return onto


def item(title, body, labels=()):
    return {"id": "SO-9", "title": title, "body": body, "labels": list(labels), "issue_url": "not read"}


CONTRACTS = [{"contract": f"SO-1.C{n}", "text": f"rule {n}", "constrains": "shop.policy.decide"} for n in (1, 2, 10)]
SALES_ORDER = {
    "doctype": "Sales Order",
    # the callee that contracts constrain or that reads a field first, then the other app code, then framework code;
    # the proposed edge is left out
    "handlers": [{"handler": "shop.approval.check", "events": ["on_submit", "validate"],
                  "calls": ["shop.policy.decide", "shop.approval.helper", "frappe.throw"]}],
    # the fields a handler's callee reads first, the child table's under its DocType's name, and a company-currency
    # mirror (base_) last; the Float and the Link hold no money
    "money_fields": [{"field": "discount_percentage", "label": "Discount (%)", "fieldtype": "Percent",
                      "read_by": ["shop.policy.decide"]},
                     {"field": "Sales Order Item.rate", "label": "Rate", "fieldtype": "Currency",
                      "read_by": ["shop.policy.decide"]},
                     {"field": "grand_total", "label": "Grand Total", "fieldtype": "Currency"},
                     {"field": "base_grand_total", "label": "Grand Total (Company Currency)", "fieldtype": "Currency"}],
    "roles": [{"role": "All", "permissions": ["read"]},
              {"role": "Sales Manager", "permissions": ["read", "write", "submit"]}],
    "contracts": CONTRACTS,  # C1, C2, C10
}


def test_routing_state_lists_handlers_calls_money_fields_and_roles():
    """One fact per DocType the routing hits name, with its DocEvent handlers and their code-graph calls, its Currency
    and Percent fields and those of other DocTypes its handlers read or write, the roles that may read, write or submit
    it and the contracts on the handlers' callees. A DocType that holds no money and runs no handler (the Page here)
    gets a fact only when the text names a role that may open it; an off-domain text or no ontology gets none. The
    state is plain JSON, the same on every build, and at most STATE_MAX_CHARS of canonical JSON. Over that, the body
    goes first down to BODY_KEEP characters, then fact entries from the end of the longest list (a base_ mirror before
    its total), and "trimmed" counts what went, so Decision-1.1 and the state's digest both see the cut."""
    onto = shop()
    state = routing_state(item(*TEXT, ["finance"]), onto)
    assert state == {"item": {"id": "SO-9", "title": TEXT[0], "body": TEXT[1], "labels": ["finance"]},
                     "facts": [SALES_ORDER]}
    assert routing_state(item(*TEXT, ["finance"]), onto) == state and json.loads(canonical(state)) == state
    assert canonical(state) == json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert [h[0] for h in routing_hits(onto, "Logo on the sign-in page is blurry")] == ["DocType:Page"]
    assert routing_state(item("Logo on the sign-in page is blurry", ""), onto)["facts"] == []
    assert routing_state(item("The System Manager cannot open the page", ""), onto)["facts"] == [
        {"doctype": "Page", "handlers": [], "money_fields": [], "contracts": [],
         "roles": [{"role": "System Manager", "permissions": ["read", "write"]}]}]
    assert routing_state(item("Bump the CI image", "The build runs on an old image."), onto)["facts"] == []
    assert routing_state(item(*TEXT), None) == {"item": {"id": "SO-9", "title": TEXT[0], "body": TEXT[1],
                                                         "labels": []}, "facts": []}

    long = routing_state(item(TEXT[0], "x" * 20000), onto)  # a pasted log: the body goes, the facts stay
    assert len(canonical(long)) <= STATE_MAX_CHARS and long["facts"] == state["facts"]
    assert long["trimmed"] == {"body": 20000 - len(long["item"]["body"])} and long["item"]["body"].startswith("x")

    for n in range(300):  # a DocType with hundreds of money fields
        onto.add_node(f"Field:Sales Order.amount_{n:03}", label=f"Amount {n}",
                      props={"doctype": "Sales Order", "fieldname": f"amount_{n:03}", "fieldtype": "Currency"})
        onto.add_edge("DocType:Sales Order", "hasField", f"Field:Sales Order.amount_{n:03}")
    big = routing_state(item(*TEXT, ["finance"]), onto)
    fact, cut = big["facts"][0], 304 - len(big["facts"][0]["money_fields"])
    assert STATE_MAX_CHARS - 200 < len(canonical(big)) <= STATE_MAX_CHARS and big["item"] == state["item"]
    assert {k: fact[k] for k in ("handlers", "roles", "contracts")} == {k: SALES_ORDER[k] for k in
                                                                         ("handlers", "roles", "contracts")}
    assert fact["money_fields"][:2] == SALES_ORDER["money_fields"][:2] and big["trimmed"] == {"money_fields": cut}
    assert "base_grand_total" not in {m["field"] for m in fact["money_fields"]} and 0 < cut < 300
    both = routing_state(item(TEXT[0], "x" * 20000), onto)  # the body down to BODY_KEEP before any fact entry
    assert both["item"]["body"] == "x" * BODY_KEEP and both["trimmed"]["body"] == 20000 - BODY_KEEP
    assert both["facts"][0]["handlers"] == SALES_ORDER["handlers"] and both["trimmed"]["money_fields"] > cut
    assert len(canonical(both)) <= STATE_MAX_CHARS


def test_routing_hits_drop_generic_roles_and_weak_matches():
    """The routing path's matcher is concepts_for_text with a minimum score: the score of the hit's whole name. A node
    counts when every word of its name is in the text, so one word of a longer name (Sales Order Item, System
    Manager) is no hit, and a Field counts only on the DocType the text names best (the Delivery Note's customer is
    no hit). Frappe's automatic and catch-all roles never count, whatever the text says."""
    onto = shop()
    text = "All desk users and the Sales Manager see the customer on sales orders\n\nGuests and each Employee do not."
    hits = routing_hits(onto, text)
    ids = [h[0] for h in hits]
    assert sorted(ids) == ["DocType:Sales Order", "Field:Sales Order.customer", "Role:Sales Manager"]
    assert set(GENERIC_ROLES) == {"Role:All", "Role:Guest", "Role:Desk User", "Role:Employee"}
    every = concepts_for_text(onto, text, limit=100)
    assert set(GENERIC_ROLES) <= {h[0] for h in every}  # the text names all four, and none of them is a routing hit
    assert {"DocType:Sales Order Item", "Field:Delivery Note.customer", "Role:System Manager"} <= {h[0] for h in every}
    assert [h for h in every if h[0] in ids] == hits  # concepts_for_text's hits, scores and order, filtered
    assert routing_hits(onto, "") == [] and [h[0] for h in routing_hits(onto, TEXT[0])] == ["DocType:Sales Order"]


def ids(hits):
    return [h[0] for h in hits]


def test_the_live_route_path_records_routing_hits_and_no_catch_all_role():
    """The runner's router, which route_at and replay also route with, records the routing hits as a route line's
    concepts: never one of Frappe's catch-all roles, so a route line cannot show Role:All for "all three teams". This
    guards what the frozen decision routing gate's check 3 read through typed_fact_hits until the rule was retired."""
    from dataclasses import replace

    from ontofactory.config import Config
    from ontofactory.lifecycle.model import WorkItem
    from ontofactory.lifecycle.runner import _default_router

    onto = shop()
    config = Config()
    config = replace(config, router=replace(config.router, backend="local"))
    wi = WorkItem("GEN-1", "All desk users and the Sales Manager see the customer on sales orders",
                  "Guests and each Employee do not.", [])
    decision = _default_router(config)(wi, onto)
    recorded = [c if isinstance(c, str) else c[0] for c in decision.provenance["concepts"]]
    assert not set(recorded) & set(GENERIC_ROLES)
    assert recorded == ids(routing_hits(onto, wi.text)) and recorded


def test_routing_hits_need_each_name_said_whole():
    """Every word of a hit's name is in the text, and for a multi-word DocType or Role in the order of the name and
    side by side, so "Sales" in a signature and "order" as a verb name no Sales Order. A Field counts only on a DocType
    the text names, the best of those it names: with none named, or its DocType named only in part, it is no hit."""
    onto = shop()
    assert ids(routing_hits(onto, "Please order 400 packs\n\nAsked by: Mara Quill, Sales")) == []
    assert ids(routing_hits(onto, "A manager in sales asked for the order list")) == []
    assert sorted(ids(routing_hits(onto, "Sales managers want the sales-order list"))) == [
        "DocType:Sales Order", "Role:Sales Manager"]
    assert ids(routing_hits(onto, "The grand total is off by a cent")) == []
    assert ids(routing_hits(onto, "The customer is missing on sales lines")) == []
    assert sorted(ids(routing_hits(onto, "The grand total on sales orders is off by a cent"))) == [
        "DocType:Sales Order", "Field:Sales Order.grand_total"]
