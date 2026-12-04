"""URL names of the shop app."""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from shop import api

router = DefaultRouter()
router.register("lines", api.LineViewSet, basename="api-line")

urlpatterns = [
    path("orders/", api.OrderList.as_view(), name="api-order-list"),
    path("summary/", api.order_summary, name="api-order-summary"),
    path("", include(router.urls)),
]
