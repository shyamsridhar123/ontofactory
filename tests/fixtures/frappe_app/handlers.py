"""Doc event handlers of the fixture app. Tests parse this file with ast; it is never imported."""

import frappe


def check_discount(doc, method=None):
    if doc.discount_percent > 10 and not doc.get("approved_by"):
        doc.approval_status = "Pending Approval"
    if doc.legacy_discount_flag:
        doc.flags.ignore_mandatory = True
    for row in doc.items:
        row.amount = row.qty * row.rate
    doc.save()
    return required_approval(doc.discount_percent, frappe.get_roles())


def record_submit(doc, method=None):
    doc.set("approval_status", "Submitted")
    if not doc.get("order_source"):
        doc.order_source = "Phone"
    frappe.msgprint(doc.name)
    total_rows(doc)


def check_item(doc, method=None):
    if doc.qty <= 0:
        frappe.throw("Quantity must be positive")


def audit_trash(doc, method=None):
    frappe.log_error(doc.doctype, doc.name)


def required_approval(discount_percent, roles):
    """Pure policy: who has to approve a discount."""
    if discount_percent <= 10:
        return "none"
    if discount_percent <= 20 or "Field Sales Manager" in roles:
        return "manager"
    return "director"


def total_rows(order):
    """A helper a handler passes its doc to; it passes each row on to a helper of its own."""
    order.grand_total = sum(line_amount(order, line) for line in order.get("items") or ())


def line_amount(order, line):
    return line.qty * line.rate * (100 - order.discount_percent) / 100
