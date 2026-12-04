"""Two-step retrieval for the ontology brief: DocTypes first, then their own fields; roles by full name."""

from ontofactory.ontology.brief import brief
from ontofactory.ontology.query import fields_for_text, roles_for_text
from ontofactory.ontology.store import Ontology


def _field(onto: Ontology, doctype: str, fieldname: str, label: str, fieldtype: str = "Float") -> str:
    fid = f"Field:{doctype}.{fieldname}"
    onto.add_node(fid, label=label, props={"entity": doctype, "fieldname": fieldname, "fieldtype": fieldtype})
    onto.add_edge(f"Entity:{doctype}", "hasField", fid)
    return fid


def _onto() -> Ontology:
    onto = Ontology()
    for name, props in (("Sales Order", {"module": "Selling", "lockable": True}),
                        ("Sales Order Item", {"module": "Selling", "child": True}),
                        ("Payment Schedule", {"module": "Accounts", "child": True}),
                        ("Purchase Order", {"module": "Buying", "lockable": True})):
        onto.add_node(f"Entity:{name}", label=name, props=props)
    onto.add_edge("Entity:Sales Order", "hasChild", "Entity:Payment Schedule")
    onto.add_edge("Entity:Sales Order", "hasChild", "Entity:Sales Order Item")
    _field(onto, "Sales Order", "additional_discount_percentage", "Additional Discount Percentage")
    _field(onto, "Sales Order", "customer", "Customer", "Link")
    _field(onto, "Sales Order", "sales_order_date", "Sales Order Date", "Date")
    _field(onto, "Payment Schedule", "discount", "Discount")
    _field(onto, "Sales Order Item", "discount_percentage", "Discount (%) on Price List Rate")
    _field(onto, "Sales Order Item", "requested_qty", "Requested Qty")
    _field(onto, "Purchase Order", "discount_amount", "Discount Amount", "Currency")
    for role in ("Sales Manager", "Item Manager", "All", "Guest"):
        onto.add_node(f"Role:{role}", label=role)
    return onto


TEXT = "Approval for large discounts on sales orders\nFinance wants approval above 10%.\nRequested by: Dana"


def test_fields_rank_parent_fields_first_and_ignore_doctype_name_words():
    hits = fields_for_text(_onto(), ["Entity:Sales Order"], TEXT)
    ids = [fid for fid, _ in hits]
    assert ids[0] == "Field:Sales Order.additional_discount_percentage"
    assert "Field:Sales Order.sales_order_date" not in ids  # matches only the DocType's own name words
    assert "Field:Purchase Order.discount_amount" not in ids  # outside the chosen DocTypes
    assert set(ids) >= {"Field:Payment Schedule.discount", "Field:Sales Order Item.discount_percentage"}


def test_title_terms_outweigh_signature_lines():
    hits = dict(fields_for_text(_onto(), ["Entity:Sales Order"], TEXT))
    assert hits["Field:Sales Order Item.discount_percentage"] > hits["Field:Sales Order Item.requested_qty"]


def test_roles_need_their_whole_name_and_skip_pseudo_roles():
    text = "Above 10% needs a Sales Manager. Nothing at all above 35%."
    assert roles_for_text(_onto(), text, ("All", "Guest")) == ["Role:Sales Manager"]
    assert "Role:All" in roles_for_text(_onto(), text)  # only the adapter's words make All a pseudo-role


def test_brief_lists_the_discount_field_and_role():
    out = brief(_onto(), TEXT + "\nA Sales Manager approves.", max_tokens=400)
    assert "Sales Order.additional_discount_percentage" in out
    assert "Roles:" in out and "- Sales Manager" in out
    assert "Item Manager" not in out
