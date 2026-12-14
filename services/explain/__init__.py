"""Patient-facing explanation helpers.

Nothing here invents content. See services/explain/glossary.py for why the
glossary only returns terms the report actually contains.
"""
from services.explain.glossary import GLOSSARY, terms_in

__all__ = ["GLOSSARY", "terms_in"]
