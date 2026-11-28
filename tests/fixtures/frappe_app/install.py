"""after_install of the fixture app: custom fields made in code. Tests parse it with ast; it is never imported."""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def make_order_source():
    create_custom_fields(
        {
            "Field Order": [
                {
                    "fieldname": "order_source",
                    "label": "Order Source",
                    "fieldtype": "Select",
                    "options": "\nPhone\nEmail",
                    "insert_after": "order_date",
                    "no_copy": 1,
                    "allow_on_submit": 0,
                    "reqd": 0,
                    "default": None,
                    "in_list_view": 1,
                },
                {"fieldname": "source_section", "label": "Source", "fieldtype": "Section Break"},
            ],
            ("Field Order", "Customer"): {"fieldname": "region", "label": "Region", "unique": 1},
        },
        update=True,
    )


def make_approval_fields():
    fields = [{"fieldname": f"approved_{part}", "fieldtype": "Data"} for part in ("on", "at")]
    create_custom_fields({"Field Order": fields})
    more = {"Customer": fields}
    create_custom_fields(more, update=True)
