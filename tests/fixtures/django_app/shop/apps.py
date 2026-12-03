"""The shop app's configuration."""

from django.apps import AppConfig

from shop.tasks import warm_cache


class ShopConfig(AppConfig):
    """Django runs ready() when the app loads."""

    name = "shop"

    def ready(self):
        """Warm the cache."""
        warm_cache()
