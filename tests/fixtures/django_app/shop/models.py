"""Models of the shop app."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from django_fsm import transition

from shop.fields import PriceField
from shop.states import shop_transition


class PricedMixin(models.Model):
    """An abstract model with a stored total."""

    class Meta:
        abstract = True

    total = PriceField(null=True, blank=True, verbose_name=_("Total"))

    def update_total(self, commit=True):
        """Store the sum of the lines."""
        self.total = self.calculate_total()
        if commit:
            self.save()

    def calculate_total(self):
        """The sum of the line amounts."""
        total = 0
        for line in self.lines.all():
            total += line.amount
        return total

    def save(self, *args, **kwargs):
        """Keep the total in step with the lines."""
        self.update_total(commit=False)
        super().save(*args, **kwargs)


class Customer(models.Model):
    """A customer of the shop."""

    uid = models.UUIDField(primary_key=True)
    name = models.CharField(max_length=100, verbose_name=_("Name"))
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    vip = models.BooleanField(default=False)


class Order(PricedMixin):
    """A customer order."""

    class Meta:
        verbose_name = _("Sales Order")
        permissions = [("approve_order", "Can approve an order")]

    reference = models.CharField(max_length=20, unique=True)
    customer = models.ForeignKey("Customer", on_delete=models.PROTECT, related_name="orders")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                   related_name="+")
    status = models.IntegerField(default=10)
    placed = models.DateTimeField(null=True, editable=False, db_column="placed_at")
    priority = models.CharField(max_length=10, choices=[("low", "Low"), ("high", "High")], default="low")

    @shop_transition(field=status, source=10, target=20)
    def issue(self):
        """Issue the order."""
        self.placed = self.created_by.last_login


class OrderLine(models.Model):
    """One line of an order."""

    class Meta:
        db_table = "shop_line"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey("catalog.Product", on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    price = PriceField()
    state = models.CharField(max_length=10, default="open")

    @property
    def amount(self):
        """The price of the line."""
        return self.price

    @transition(field="state", source="open", target="shipped")
    def ship(self):
        """Mark the line shipped."""


@receiver(post_save, sender=Order)
def order_saved(sender, instance, created, **kwargs):
    """Show the customer of a new order."""
    if created:
        print(instance.customer)


@receiver(post_save, sender=get_user_model())
def user_saved(sender, instance, **kwargs):
    """Swappable users are read as auth.User."""
    return instance.username
