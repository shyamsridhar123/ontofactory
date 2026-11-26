"""Toy discount policy for the fictitious Larkspur Field Supply Co. (pdd test fixture).

Discounts are integer basis points of the price-list value: 1000 = 10.00%.
"""

TIER_ROLE = {"manager": "Sales Manager", "director": "Sales Director"}


def required_approval(discount_bp: int) -> str:
    """Who must approve an order with this discount."""
    if discount_bp < 0:
        raise ValueError("discount cannot be negative")
    if discount_bp <= 1000:
        return "none"
    if discount_bp <= 2000:
        return "manager"
    if discount_bp <= 3500:
        return "director"
    return "forbidden"


def may_approve(discount_bp: int, roles: tuple[str, ...], is_creator: bool) -> bool:
    """Whether a person holding these roles may approve the order's discount."""
    tier = required_approval(discount_bp)
    if tier == "forbidden" or is_creator and tier != "none":
        return False
    if not roles:
        return tier == "none"
    return tier == "none" or TIER_ROLE[tier] in roles or "Sales Director" in roles
