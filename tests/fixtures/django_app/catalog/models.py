"""Models of the catalog app."""

from django.db import models


class Product(models.Model):
    """A product the shop sells."""

    sku = models.SlugField(unique=True)
    list_price = models.DecimalField(max_digits=10, decimal_places=2)
