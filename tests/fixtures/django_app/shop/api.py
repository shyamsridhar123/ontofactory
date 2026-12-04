"""The shop's JSON API."""

from rest_framework import generics, viewsets

from shop.models import Order, OrderLine
from shop.permissions import OrderPermission


class OrderMixin:
    """What the order endpoints share."""

    def get_queryset(self):
        """Every order."""
        return Order.objects.all()


class OrderList(OrderMixin, generics.ListAPIView):
    """The order list."""

    permission_classes = [OrderPermission]


class LineViewSet(viewsets.ModelViewSet):
    """Order lines."""

    queryset = OrderLine.objects.all()

    def perform_create(self, serializer):
        """Save a new line."""
        serializer.save()


def order_summary(request):
    """A summary of the orders."""
    return None
