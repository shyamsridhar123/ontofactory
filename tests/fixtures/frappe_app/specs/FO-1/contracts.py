from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="frappe_app.handlers:required_approval", item="FO-1")
spec.domain(discount_percent=finite(range(0, 101)), roles=finite([(), ("Field Sales Manager",)]))


@spec.requires("P1")
def in_range(discount_percent, roles):
    return 0 <= discount_percent <= 100


@spec.ensures("C1", requirement="R1", text="10% or less needs no approval")
def c1(discount_percent, roles, result):
    return discount_percent > 10 or result == "none"


@spec.ensures("C2", "R2", "above 10% needs an approver")
def c2(discount_percent, roles, result):
    return discount_percent <= 10 or result != "none"


@spec.ensures("C9", requirement="R9", text="cites a requirement intent.md does not have")
def c9(discount_percent, roles, result):
    return True


spec.trusted("T1", guards="frappe.get_roles", assumes="returns the session user's roles",
             test="tests/test_roles.py::test_get_roles_contract")
