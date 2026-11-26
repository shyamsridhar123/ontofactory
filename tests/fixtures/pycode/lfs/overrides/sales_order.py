"""Larkspur override of the ERPNext Sales Order controller."""

from erpnext.selling.doctype.sales_order.sales_order import SalesOrder

from lfs.policy import approval
from lfs.policy.base import PolicyMixin


class LarkspurSalesOrder(PolicyMixin, SalesOrder):
    def validate(self):
        super().validate()
        self.apply_discount_policy()
        self.log_policy("validate")

    def apply_discount_policy(self):
        approval.validate(self, "validate")
        if self.approval_status == "Pending":
            self.status = "Draft"

    @staticmethod
    def label():
        return "Larkspur Sales Order"
