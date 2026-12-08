from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="policy:allow_access")
spec.domain(enabled=finite((False, True)), granted=finite((False, True)))


@spec.ensures("both_required", requirement="R1", text="Only the (enabled, granted) pair (True, True) allows access.")
def both_required(enabled, granted, result):
    return result is ((enabled, granted) == (True, True))
