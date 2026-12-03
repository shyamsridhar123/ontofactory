"""Fill the total of every order."""

from django.db import migrations


def fill_totals(apps, schema_editor):
    """Save every order, so its total is stored."""
    for order in apps.get_model("shop", "Order").objects.all():
        order.save()


class Migration(migrations.Migration):
    dependencies = [("shop", "0001_initial")]

    operations = [migrations.RunPython(fill_totals, reverse_code=migrations.RunPython.noop)]
