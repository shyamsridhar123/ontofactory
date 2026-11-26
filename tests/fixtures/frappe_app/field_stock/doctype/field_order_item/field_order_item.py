from frappe.model.document import Document


class OrderLine(Document):
    """Named against the Frappe convention (FieldOrderItem), so the build drops `implements`."""
