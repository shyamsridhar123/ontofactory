"""API permissions of the shop app."""

from rest_framework import permissions

import shop.auth


class OrderPermission(permissions.BasePermission):
    """Sales staff may use the order API."""

    def has_permission(self, request, view):
        """Allow sales staff."""
        return shop.auth.check_role(request.user, "sales")

    def has_object_permission(self, request, view, obj):
        """Allow users who may change orders."""
        return request.user.has_perm("shop.change_order")
