"""Sales Order doc event handlers (hooks.py doc_events point here)."""

import frappe

from lfs.policy.discount import required_approval
from . import audit


def validate(doc, method=None):
    """Set the approval fields from the order's discount."""
    discount_bp = round(doc.additional_discount_percentage * 100)
    level = required_approval(discount_bp, frappe.get_roles())
    doc.approval_level = level
    doc.approval_status = "Pending" if level != "none" else "Approved"
    doc.discount_checks += 1
    if doc.get("po_no") is None:
        doc.set("po_no", "UNSET")
    audit.record(doc.name, level)
    doc.save()


def on_submit(doc, method=None):
    if doc.approval_status != "Approved":
        frappe.throw("Sales Order needs approval before submit")
