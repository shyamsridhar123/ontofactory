"""Model fields of the shop app."""

from djmoney.models.fields import MoneyField


class PriceField(MoneyField):
    """A money field with the shop's precision."""

    def __init__(self, **kwargs):
        kwargs.setdefault("max_digits", 19)
        kwargs.setdefault("decimal_places", 4)
        super().__init__(**kwargs)
