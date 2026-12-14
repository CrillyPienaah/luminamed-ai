"""Deterministic CPT procedure-code lookup.

A CPT code describes *the examination that was performed* -- modality, body
region, contrast, number of views, complete versus limited. It is not an
inference about what the image shows, so nothing here looks at the pixels or
at the model's findings, and no language model is involved at any point. The
billing path is a table lookup or nothing.

This replaces a coding agent that returned a hardcoded ["R91.8"] / ["71046"]
for every study regardless of modality or findings -- chest codes stamped on
renal ultrasounds and brain MRIs.

Two rules hold everywhere in this module:

1. A code is only ever returned if it is present in CPT_TABLE. Nothing is
   derived, interpolated or guessed.
2. When the exam detail needed to choose between codes is missing, the lookup
   returns no code and says what is missing. A plausible-looking code is worse
   than an absent one, because the absent one gets noticed.

NOT VALIDATED FOR BILLING. The table below was assembled from standard CPT
descriptors and has not been reviewed by a certified coder. Treat every code it
returns as a suggestion requiring sign-off. Validate the table, then remove
this notice -- do not let the notice quietly outlive the review, and do not let
the codes quietly outlive the notice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from packages.types import AnatomicalRegion, Modality


# Qualifiers that distinguish codes within one modality + region. Each modality
# below declares which qualifier it needs; a study that does not supply it gets
# no code rather than an arbitrary pick between the candidates.
CONTRAST_WITHOUT = "without_contrast"
CONTRAST_WITH = "with_contrast"
CONTRAST_WITHOUT_AND_WITH = "without_and_with_contrast"

SCOPE_COMPLETE = "complete"
SCOPE_LIMITED = "limited"

VIEWS_1 = "1"
VIEWS_2 = "2"
VIEWS_3 = "3"
VIEWS_4_PLUS = "4+"

MAMMO_SCREENING = "screening"
MAMMO_DIAGNOSTIC = "diagnostic"


# How each qualifier reads to a human. One table, used for the report's
# technique line, the API's options endpoint and the portal's selector, so a
# value cannot be worded one way on screen and another way in the report.
QUALIFIER_LABELS: Dict[str, str] = {
    CONTRAST_WITHOUT: "without contrast",
    CONTRAST_WITH: "with contrast",
    CONTRAST_WITHOUT_AND_WITH: "without and with contrast",
    SCOPE_COMPLETE: "complete study",
    SCOPE_LIMITED: "limited study",
    VIEWS_1: "1 view",
    VIEWS_2: "2 views",
    VIEWS_3: "3 views",
    VIEWS_4_PLUS: "4 or more views",
    MAMMO_SCREENING: "screening",
    MAMMO_DIAGNOSTIC: "diagnostic",
}


# Which qualifier each modality needs before a code can be chosen at all.
REQUIRED_QUALIFIER: Dict[Modality, str] = {
    Modality.XRAY: "views",
    Modality.CT: "contrast",
    Modality.MRI: "contrast",
    Modality.ULTRASOUND: "scope",
    Modality.MAMMO: "mammogram type",
}


# (modality, region, qualifier) -> (code, descriptor)
#
# Deliberately small. An exam that is not represented here returns nothing,
# which is the correct behaviour for a table that has not been validated.
CPT_TABLE: Dict[Tuple[Modality, AnatomicalRegion, str], Tuple[str, str]] = {
    # --- Radiography -----------------------------------------------------
    (Modality.XRAY, AnatomicalRegion.CHEST, VIEWS_1):
        ("71045", "Radiologic examination, chest; single view"),
    (Modality.XRAY, AnatomicalRegion.CHEST, VIEWS_2):
        ("71046", "Radiologic examination, chest; 2 views"),
    (Modality.XRAY, AnatomicalRegion.CHEST, VIEWS_3):
        ("71047", "Radiologic examination, chest; 3 views"),
    (Modality.XRAY, AnatomicalRegion.CHEST, VIEWS_4_PLUS):
        ("71048", "Radiologic examination, chest; 4 or more views"),
    (Modality.XRAY, AnatomicalRegion.ABDOMEN, VIEWS_1):
        ("74018", "Radiologic examination, abdomen; 1 view"),
    (Modality.XRAY, AnatomicalRegion.ABDOMEN, VIEWS_2):
        ("74019", "Radiologic examination, abdomen; 2 views"),
    (Modality.XRAY, AnatomicalRegion.ABDOMEN, VIEWS_3):
        ("74021", "Radiologic examination, abdomen; 3 or more views"),

    # --- Computed tomography ---------------------------------------------
    (Modality.CT, AnatomicalRegion.HEAD, CONTRAST_WITHOUT):
        ("70450", "CT, head or brain; without contrast material"),
    (Modality.CT, AnatomicalRegion.HEAD, CONTRAST_WITH):
        ("70460", "CT, head or brain; with contrast material"),
    (Modality.CT, AnatomicalRegion.HEAD, CONTRAST_WITHOUT_AND_WITH):
        ("70470", "CT, head or brain; without contrast, followed by contrast"),
    (Modality.CT, AnatomicalRegion.CHEST, CONTRAST_WITHOUT):
        ("71250", "CT, thorax; without contrast material"),
    (Modality.CT, AnatomicalRegion.CHEST, CONTRAST_WITH):
        ("71260", "CT, thorax; with contrast material"),
    (Modality.CT, AnatomicalRegion.ABDOMEN, CONTRAST_WITHOUT):
        ("74150", "CT, abdomen; without contrast material"),
    (Modality.CT, AnatomicalRegion.ABDOMEN, CONTRAST_WITH):
        ("74160", "CT, abdomen; with contrast material"),

    # --- Magnetic resonance ----------------------------------------------
    (Modality.MRI, AnatomicalRegion.HEAD, CONTRAST_WITHOUT):
        ("70551", "MRI, brain; without contrast material"),
    (Modality.MRI, AnatomicalRegion.HEAD, CONTRAST_WITH):
        ("70552", "MRI, brain; with contrast material"),
    (Modality.MRI, AnatomicalRegion.HEAD, CONTRAST_WITHOUT_AND_WITH):
        ("70553", "MRI, brain; without contrast, followed by contrast"),

    # --- Ultrasound -------------------------------------------------------
    (Modality.ULTRASOUND, AnatomicalRegion.ABDOMEN, SCOPE_COMPLETE):
        ("76700", "Ultrasound, abdominal, real time; complete"),
    (Modality.ULTRASOUND, AnatomicalRegion.ABDOMEN, SCOPE_LIMITED):
        ("76705", "Ultrasound, abdominal, real time; limited"),
    (Modality.ULTRASOUND, AnatomicalRegion.RETROPERITONEUM, SCOPE_COMPLETE):
        ("76770", "Ultrasound, retroperitoneal (includes kidneys); complete"),
    (Modality.ULTRASOUND, AnatomicalRegion.RETROPERITONEUM, SCOPE_LIMITED):
        ("76775", "Ultrasound, retroperitoneal (includes kidneys); limited"),
    (Modality.ULTRASOUND, AnatomicalRegion.PELVIS, SCOPE_COMPLETE):
        ("76856", "Ultrasound, pelvic, non-obstetric, real time; complete"),
    (Modality.ULTRASOUND, AnatomicalRegion.PELVIS, SCOPE_LIMITED):
        ("76857", "Ultrasound, pelvic, non-obstetric, real time; limited"),

    # --- Mammography ------------------------------------------------------
    (Modality.MAMMO, AnatomicalRegion.BREAST, MAMMO_SCREENING):
        ("77067", "Screening mammography, bilateral, with CAD when performed"),
    (Modality.MAMMO, AnatomicalRegion.BREAST, MAMMO_DIAGNOSTIC):
        ("77066", "Diagnostic mammography, bilateral, with CAD when performed"),
}


# Shown wherever a looked-up code is displayed or returned. The code came from
# a table keyed on what was recorded about the exam, not from a model, and it
# has not been checked against a payer's rules.
VALIDATION_NOTE = (
    "Suggested from the exam detail recorded. Not validated for billing -- "
    "a certified coder must confirm it."
)

# Shown when a stored report carries no procedure code, so an empty field is
# never read as "there is nothing to bill".
NO_CODE_NOTE = "No procedure code recorded for this study."


@dataclass(frozen=True)
class CodeSuggestion:
    code: str
    description: str


@dataclass(frozen=True)
class CptLookup:
    """Outcome of a lookup. `codes` is empty unless the table matched."""
    codes: List[CodeSuggestion] = field(default_factory=list)
    # Why nothing was returned, phrased for a radiologist rather than a
    # developer. Empty when a code was found.
    reason: str = ""
    # True only for a table hit, so callers can label it as needing sign-off
    # rather than presenting it as a validated code.
    requires_validation: bool = False

    @property
    def code_values(self) -> List[str]:
        return [c.code for c in self.codes]


def lookup_cpt(
    modality: Modality,
    region: AnatomicalRegion,
    qualifier: Optional[str] = None,
) -> CptLookup:
    """Return the CPT code for an exam, or nothing and the reason why.

    Never returns a code that is not in CPT_TABLE, and never picks between
    candidate codes on the caller's behalf.
    """
    if modality == Modality.UNKNOWN:
        return CptLookup(reason="Modality not recorded, so no procedure applies.")

    if region in (AnatomicalRegion.UNKNOWN, None):
        return CptLookup(
            reason="Anatomical region not recorded. A procedure code is chosen "
                   "by the body part examined, not by the image."
        )

    needed = REQUIRED_QUALIFIER.get(modality)
    if needed and not qualifier:
        return CptLookup(
            reason=f"Exam detail missing: {needed} is needed to choose between "
                   f"the codes for this study."
        )

    entry = CPT_TABLE.get((modality, region, qualifier or ""))
    if entry is None:
        return CptLookup(
            reason=f"No validated code for {modality.value} of "
                   f"{region.value.replace('_', ' ')} in the current table."
        )

    code, description = entry
    return CptLookup(
        codes=[CodeSuggestion(code=code, description=description)],
        requires_validation=True,
    )


def supported_qualifiers(
    modality: Modality,
    region: Optional[AnatomicalRegion] = None,
) -> List[str]:
    """Qualifier values the table holds for a modality, or for one region of it.

    Used to build the exam-detail input so a user cannot select a combination
    the table has no answer for. Pass the region: the union across a modality
    is wider than any one region -- the table has a 4-or-more-views chest
    radiograph but no 4-view abdomen -- so a modality-wide list would offer
    choices that resolve to no code.
    """
    return sorted(
        {
            q for (m, r, q) in CPT_TABLE
            if m == modality and (region is None or r == region)
        }
    )


def supported_regions(modality: Modality) -> List[AnatomicalRegion]:
    return sorted(
        {r for (m, r, _q) in CPT_TABLE if m == modality},
        key=lambda r: r.value,
    )
