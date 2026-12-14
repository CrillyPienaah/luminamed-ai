"""Billing-code lookup.

Deterministic only. No model output reaches a billing code: see
services/coding/procedure_codes.py for why.
"""
from services.coding.procedure_codes import (
    CPT_TABLE,
    NO_CODE_NOTE,
    QUALIFIER_LABELS,
    REQUIRED_QUALIFIER,
    VALIDATION_NOTE,
    CodeSuggestion,
    CptLookup,
    lookup_cpt,
    supported_qualifiers,
    supported_regions,
)

__all__ = [
    "CPT_TABLE",
    "NO_CODE_NOTE",
    "QUALIFIER_LABELS",
    "REQUIRED_QUALIFIER",
    "VALIDATION_NOTE",
    "CodeSuggestion",
    "CptLookup",
    "lookup_cpt",
    "supported_qualifiers",
    "supported_regions",
]
