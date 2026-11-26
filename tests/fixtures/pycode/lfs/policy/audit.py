"""Approval audit log."""

import logging

log = logging.getLogger(__name__)


def record(name, level):
    log.info("approval %s %s", name, level)
