from frappe.model.document import Document


class FieldOrder(Document):
    def validate(self):
        if self.discount_percent and self.discount_percent < 0:
            self.discount_percent = 0
