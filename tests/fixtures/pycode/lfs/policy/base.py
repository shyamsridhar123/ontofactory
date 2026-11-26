"""Shared behaviour for Larkspur document controllers."""

from lfs.policy import audit


class PolicyMixin:
    def log_policy(self, event):
        audit.record(self.name, event)
