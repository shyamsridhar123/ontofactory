from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="policy:add_zero")
spec.domain(n=finite(range(2_000_001)))


@spec.ensures("right_zero", requirement="R1", text="Adding zero on the right returns the input.")
def right_zero(n, result):
    return result == n
