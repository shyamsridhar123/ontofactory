"""Tests of the shop app, found by Django's test*.py pattern (pytest's default patterns skip this name)."""

from django.test import TestCase
from django.urls import reverse

from shop.models import Order


class OrderTest(TestCase):
    def test_list(self):
        self.assertEqual(self.client.get(reverse("api-order-list")).status_code, 200)

    def test_create(self):
        Order.objects.create(reference="A1")
