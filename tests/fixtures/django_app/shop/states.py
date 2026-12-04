"""The shop's transition decorator."""

from django_fsm import transition


def shop_transition(**kwargs):
    """django_fsm's transition, under the shop's own name."""
    return transition(**kwargs)
