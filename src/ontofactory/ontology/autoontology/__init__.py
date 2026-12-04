"""NVIDIA Auto Ontology's metadata-only PII rules, vendored from auto_ontology/pii_detection at commit d5217e0.

models.py and rules.py are the upstream files, unchanged but for rules.py line 10, which imports from .models. They
read a column name and a table name, never a value, and import only re, dataclasses and enum. LICENSE is Auto
Ontology's Apache-2.0 license.
"""

from .models import ColumnInput, PiiDecision, PiiStatus
from .rules import evaluate_rules

__all__ = ["ColumnInput", "PiiDecision", "PiiStatus", "evaluate_rules"]
