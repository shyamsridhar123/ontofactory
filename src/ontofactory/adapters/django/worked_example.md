"""Contracts for EX-9: stock adjustments above 50 units need a Stock Manager."""

from ontofactory.pdd.spec import Spec, finite, subsets

STRICTNESS = ("allow", "needs_manager", "refused")

spec = Spec(target="stock.policy:adjustment_decision", item="EX-9")
spec.domain(
    units=finite(range(0, 1001)),
    roles=finite(subsets(["Stock User", "Stock Manager", "Other Role"])),
)


# R1: an adjustment of 50 units or fewer needs no approval.
@spec.ensures("C1", requirement="R1", text="50 units or fewer is allowed without approval")
def small_is_allowed(units, roles, result):
    return units > 50 or result == "allow"


# R2: from 51 to 500 units, a user without the Stock Manager role needs approval.
@spec.ensures("C2", requirement="R2", text="51 to 500 units needs a Stock Manager")
def medium_needs_manager(units, roles, result):
    return not (50 < units <= 500 and "Stock Manager" not in roles) or result == "needs_manager"


# R2: a Stock Manager may adjust 51 to 500 units without further approval.
@spec.ensures("C3", requirement="R2", text="a Stock Manager may adjust up to 500 units")
def manager_may_adjust(units, roles, result):
    return not (50 < units <= 500 and "Stock Manager" in roles) or result == "allow"


# R3: more than 500 units is refused for everyone.
@spec.ensures("C4", requirement="R3", text="more than 500 units is refused")
def large_is_refused(units, roles, result):
    return units <= 500 or result == "refused"


# R2: adding a unit never gives a less strict answer.
@spec.ensures("C5", requirement="R2", text="more units never need less approval", relational=True)
def more_units_never_looser(call, units, roles):
    more = min(units + 1, 1000)
    return STRICTNESS.index(call(units=units, roles=roles)) <= STRICTNESS.index(call(units=more, roles=roles))


# R2: the glue reads the request user's groups from Django; the proof does not cover that call.
spec.trusted(
    "T1",
    guards="stock.auth.user_roles",
    assumes="returns the name of every group the request user belongs to, including groups given through a role",
    test="stock/tests.py::AdjustmentTest::test_user_roles_include_every_group",
)

# R2, R3: a pre_save receiver runs the check before every StockAdjustment save, and its error blocks the save.
spec.trusted(
    "T2",
    guards="stock.StockAdjustment.pre_save",
    assumes="Django runs stock.signals.check_adjustment before each StockAdjustment save, and a ValidationError raised there stops the save",
    test="stock/tests.py::AdjustmentTest::test_save_blocked_without_manager",
)
