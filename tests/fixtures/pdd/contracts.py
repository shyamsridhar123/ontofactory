"""Full spec for toy_policy.required_approval (pdd test fixture)."""

from ontofactory.pdd.spec import Spec, finite

RANK = {"none": 0, "manager": 1, "director": 2, "forbidden": 3}

spec = Spec(target="toy_policy:required_approval", item="TOY-1")
spec.domain(discount_bp=finite(range(-100, 10101)))


@spec.requires("P1")
def in_range(discount_bp):
    return 0 <= discount_bp <= 10000


@spec.ensures("C1", requirement="R1", text="10.00% or less needs no approval")
def c1(discount_bp, result):
    return discount_bp > 1000 or result == "none"


@spec.ensures("C2", requirement="R2", text="above 10.00% up to 20.00% needs a Sales Manager")
def c2(discount_bp, result):
    return not 1000 < discount_bp <= 2000 or result == "manager"


@spec.ensures("C3", requirement="R3", text="above 20.00% up to 35.00% needs the Sales Director")
def c3(discount_bp, result):
    return not 2000 < discount_bp <= 3500 or result == "director"


@spec.ensures("C4", requirement="R4", text="above 35.00% is not allowed")
def c4(discount_bp, result):
    return discount_bp <= 3500 or result == "forbidden"


@spec.ensures("C5", requirement="R5", text="more discount never needs less approval", relational=True)
def c5(call, discount_bp):
    return RANK[call(discount_bp)] <= RANK[call(min(discount_bp + 1, 10000))]


spec.trusted(
    "T1",
    guards="frappe.get_roles",
    assumes="returns the roles of the session user",
    test="tests/test_roles.py::test_get_roles_contract",
)
