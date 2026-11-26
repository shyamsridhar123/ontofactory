"""Discount approval policy, in basis points (1% = 100 bp)."""

MANAGER_LIMIT_BP = 1000
DIRECTOR_LIMIT_BP = 2000


def _role_limit(roles):
    if "Sales Director" in roles:
        return DIRECTOR_LIMIT_BP
    if "Sales Manager" in roles:
        return MANAGER_LIMIT_BP
    return 0


def required_approval(discount_bp, roles):
    """Return "none", "manager" or "director" for a discount and the user's roles."""
    if discount_bp <= MANAGER_LIMIT_BP or discount_bp <= _role_limit(roles):
        return "none"
    if discount_bp <= DIRECTOR_LIMIT_BP:
        return "manager"
    return "director"
