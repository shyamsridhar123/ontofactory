"""routing_hits and routing_state (router/state.py): the concepts the routing path reads, and the code-graph and
ontology facts Decision-1.1 decides the lane from."""

import json

from ontofactory.ontology import Ontology, concepts_for_text
from ontofactory.router.state import GENERIC_ROLES, STATE_MAX_CHARS, canonical, routing_hits, routing_state

PERMS = ("canRead", "canWrite", "canSubmit")
TEXT = ("Approval for big discounts on sales orders", "Above 20 percent needs a director.")


def shop() -> Ontology:
    """A Sales Order with a Percent, a Currency, a Float and a Link field; a handler of two of its events that calls
    framework code and an app function, which reads the Percent field under three contracts; roles, the catch-all All
    among them; a child table, a Delivery Note with the same Link field, and a Page only System Manager opens. The
    edges are the ones the ontology build and the code graph make (ontology/schema.py)."""
    onto = Ontology()
    for doctype in ("Sales Order", "Sales Order Item", "Delivery Note", "Page"):
        onto.add_node(f"DocType:{doctype}")
    for doctype, name, label, fieldtype in (
            ("Sales Order", "discount_percentage", "Discount (%)", "Percent"),
            ("Sales Order", "grand_total", "Grand Total", "Currency"),
            ("Sales Order", "additional_discount_percentage", "Additional Discount Percentage", "Float"),
            ("Sales Order", "customer", "Customer", "Link"), ("Delivery Note", "customer", "Customer", "Link")):
        onto.add_node(f"Field:{doctype}.{name}", label=label,
                      props={"doctype": doctype, "fieldname": name, "fieldtype": fieldtype})
        onto.add_edge(f"DocType:{doctype}", "hasField", f"Field:{doctype}.{name}")
    check, decide = "Symbol:shop.approval.check", "Symbol:shop.policy.decide"
    for event in ("validate", "on_submit"):
        onto.add_node(f"DocEvent:Sales Order.{event}", props={"doctype": "Sales Order", "event": event})
        onto.add_edge(f"DocEvent:Sales Order.{event}", "on", "DocType:Sales Order")
        onto.add_edge(check, "handles", f"DocEvent:Sales Order.{event}")
    for symbol, module in ((check, "Module:shop.approval"), (decide, "Module:shop.policy")):
        onto.add_node(module)
        onto.add_node(symbol, props={"kind": "function"})
        onto.add_edge(module, "defines", symbol)
    onto.add_node("Symbol:frappe.throw", props={"kind": "external"})
    onto.add_edge(check, "calls", "Symbol:frappe.throw")
    onto.add_edge(check, "calls", decide)
    onto.add_edge(check, "calls", "Symbol:shop.approval.guess", status="proposed")  # an inferred edge is no fact
    onto.add_edge(decide, "readsField", "Field:Sales Order.discount_percentage")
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
    # app code first; the proposed edge is left out
    "handlers": [{"handler": "shop.approval.check", "events": ["on_submit", "validate"],
                  "calls": ["shop.policy.decide", "frappe.throw"]}],
    # the field a handler's callee reads first; the Float and the Link hold no money
    "money_fields": [{"field": "discount_percentage", "label": "Discount (%)", "fieldtype": "Percent",
                      "read_by": ["shop.policy.decide"]},
                     {"field": "grand_total", "label": "Grand Total", "fieldtype": "Currency"}],
    "roles": [{"role": "All", "permissions": ["read"]},
              {"role": "Sales Manager", "permissions": ["read", "write", "submit"]}],
    "contracts": CONTRACTS,  # C1, C2, C10
}


def test_routing_state_lists_handlers_calls_money_fields_and_roles():
    """One fact per DocType the routing hits name, with its DocEvent handlers and their code-graph calls, its Currency
    and Percent fields, the roles that may read, write or submit it and the contracts on the handlers' callees. A
    DocType that holds no money and runs no handler (the Page here) gets no fact, nor does an off-domain text or no
    ontology. The state is plain JSON, the same on every build, and at most STATE_MAX_CHARS of canonical JSON."""
    onto = shop()
    state = routing_state(item(*TEXT, ["finance"]), onto)
    assert state == {"item": {"id": "SO-9", "title": TEXT[0], "body": TEXT[1], "labels": ["finance"]},
                     "facts": [SALES_ORDER]}
    assert routing_state(item(*TEXT, ["finance"]), onto) == state and json.loads(canonical(state)) == state
    assert canonical(state) == json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert [h[0] for h in routing_hits(onto, "Logo on the sign-in page is blurry")] == ["DocType:Page"]
    assert routing_state(item("Logo on the sign-in page is blurry", ""), onto)["facts"] == []
    assert routing_state(item("Bump the CI image", "The build runs on an old image."), onto)["facts"] == []
    assert routing_state(item(*TEXT), None) == {"item": {"id": "SO-9", "title": TEXT[0], "body": TEXT[1],
                                                         "labels": []}, "facts": []}

    for n in range(300):  # a DocType with hundreds of money fields: the longest list is trimmed first
        onto.add_node(f"Field:Sales Order.amount_{n:03}", label=f"Amount {n}",
                      props={"doctype": "Sales Order", "fieldname": f"amount_{n:03}", "fieldtype": "Currency"})
        onto.add_edge("DocType:Sales Order", "hasField", f"Field:Sales Order.amount_{n:03}")
    big = routing_state(item(*TEXT, ["finance"]), onto)
    fact = big["facts"][0]
    assert STATE_MAX_CHARS - 200 < len(canonical(big)) <= STATE_MAX_CHARS and big["item"] == state["item"]
    assert {k: fact[k] for k in ("handlers", "roles", "contracts")} == {k: SALES_ORDER[k] for k in
                                                                         ("handlers", "roles", "contracts")}
    assert fact["money_fields"][0] == SALES_ORDER["money_fields"][0] and len(fact["money_fields"]) < 300
    long = routing_state(item(TEXT[0], "x" * 20000), onto)  # then the facts, and last the body
    assert len(canonical(long)) <= STATE_MAX_CHARS and long["facts"] == [] and long["item"]["body"].startswith("x")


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
    assert [h.fieldtype for h in hits] == [None if not i.startswith("Field:") else "Link" for i in ids]
    assert routing_hits(onto, "") == [] and [h[0] for h in routing_hits(onto, TEXT[0])] == ["DocType:Sales Order"]
