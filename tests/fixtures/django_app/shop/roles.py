"""Which tables each role may use."""

from enum import Enum

from django.conf import settings


class Role(str, Enum):
    """The shop's roles."""

    SALES = "sales"
    STOCK = "stock"


def role_tables():
    """Tables per role."""
    tables = {
        Role.SALES: ["shop_order", "shop_line", "shop_customer"],
        Role.STOCK: ["catalog_product", "auth_user"],
        "admin": ["auth_group"],
    }
    if settings.DEBUG:
        tables["admin"].append("shop_debug")
    return tables
