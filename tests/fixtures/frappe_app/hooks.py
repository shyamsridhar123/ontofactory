app_name = "frappe_app"
app_title = "Frappe App Fixture"
app_publisher = "ontofactory tests"

period_doctypes = ["Field Order"]

doc_events = {
    "*": {
        "on_trash": "frappe_app.handlers.audit_trash",
    },
    "Field Order": {
        "validate": "frappe_app.handlers.check_discount",
        "on_submit": [
            "frappe_app.handlers.record_submit",
            "frappe_app.handlers.missing_handler",
        ],
    },
    ("Field Order Item",): {
        "validate": "frappe_app.handlers.check_item",
    },
    "Ghost DocType": {
        "on_update": "frappe_app.handlers.record_submit",
    },
    # Not a literal (ERPNext writes keys like this); the reader skips it with a warning.
    tuple(period_doctypes): {
        "before_save": "frappe_app.handlers.check_discount",
    },
}
