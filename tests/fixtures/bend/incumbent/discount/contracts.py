from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="policy:permit")
spec.domain(basis_points=finite(range(10_001)), manager_approved=finite((False, True)))


@spec.ensures("unapproved_limit", requirement="R1", text="Without approval, allow at most 1,000 basis points.")
def unapproved_limit(basis_points, manager_approved, result):
    return manager_approved or result is (not basis_points > 1000)


@spec.ensures("approved_allowed", requirement="R2", text="Manager approval always allows the request.")
def approved_allowed(manager_approved, result):
    return not manager_approved or result is True
