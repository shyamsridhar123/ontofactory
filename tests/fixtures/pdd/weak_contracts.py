"""A deliberately weak spec for toy_policy.required_approval (pdd test fixture).

C9 reads like a contract but constrains nothing a plausible bug would change, so the
mutation check should report it as vacuous.
"""

from ontofactory.pdd.spec import Spec, finite

spec = Spec(target="toy_policy:required_approval", item="TOY-1")
spec.domain(discount_bp=finite(range(0, 10001)))


@spec.ensures("C1", requirement="R1", text="10.00% or less needs no approval")
def c1(discount_bp, result):
    return discount_bp > 1000 or result == "none"


@spec.ensures("C9", requirement="R4", text="the result is a known approval tier")
def c9(result):
    return result in {"none", "manager", "director", "forbidden"}
