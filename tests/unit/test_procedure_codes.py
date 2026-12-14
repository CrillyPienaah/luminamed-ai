"""The billing path must be a table lookup or nothing.

These tests exist because the coding agent they replaced returned the same
hardcoded ICD-10 and CPT code for every study -- a chest radiograph code on
renal ultrasounds. The properties worth protecting are therefore not "the
right code comes back" but "no code comes back unless the table holds it".
"""
import pytest

from packages.types import AnatomicalRegion, Modality
from services.coding import (
    CPT_TABLE,
    NO_CODE_NOTE,
    QUALIFIER_LABELS,
    REQUIRED_QUALIFIER,
    VALIDATION_NOTE,
    lookup_cpt,
    supported_qualifiers,
    supported_regions,
)


# --- The invariant: nothing off-table, ever -------------------------------

ALL_CODES = {code for code, _descriptor in CPT_TABLE.values()}


def test_no_lookup_can_return_a_code_that_is_not_in_the_table():
    """Exhaustive over every modality/region/qualifier the enums allow."""
    qualifiers = [None, ""] + sorted(QUALIFIER_LABELS)
    for modality in Modality:
        for region in AnatomicalRegion:
            for qualifier in qualifiers:
                result = lookup_cpt(modality, region, qualifier)
                for code in result.code_values:
                    assert code in ALL_CODES, (
                        f"{modality.value}/{region.value}/{qualifier} produced "
                        f"{code}, which is not in CPT_TABLE"
                    )


def test_a_lookup_never_returns_more_than_one_code():
    """It must not pick between candidates on the caller's behalf."""
    for modality in Modality:
        for region in AnatomicalRegion:
            for qualifier in [None] + sorted(QUALIFIER_LABELS):
                assert len(lookup_cpt(modality, region, qualifier).codes) <= 1


def test_every_table_entry_is_reachable_and_returns_its_own_code():
    for (modality, region, qualifier), (code, _d) in CPT_TABLE.items():
        result = lookup_cpt(modality, region, qualifier)
        assert result.code_values == [code]
        assert result.requires_validation is True
        assert result.reason == ""


# --- Refusals -------------------------------------------------------------

def test_unknown_modality_yields_no_code():
    result = lookup_cpt(Modality.UNKNOWN, AnatomicalRegion.CHEST, "2")
    assert result.codes == []
    assert "Modality not recorded" in result.reason


def test_unknown_region_yields_no_code_and_says_why():
    """The case from the screenshot: a kidney scan with no region recorded."""
    result = lookup_cpt(Modality.ULTRASOUND, AnatomicalRegion.UNKNOWN, "complete")
    assert result.codes == []
    assert "region not recorded" in result.reason.lower()
    assert result.requires_validation is False


def test_missing_exam_detail_yields_no_code_rather_than_an_arbitrary_pick():
    """76770 and 76775 differ only by scope. Absent scope must mean no code."""
    result = lookup_cpt(
        Modality.ULTRASOUND, AnatomicalRegion.RETROPERITONEUM, None
    )
    assert result.codes == []
    assert "scope" in result.reason


@pytest.mark.parametrize("modality", sorted(REQUIRED_QUALIFIER, key=lambda m: m.value))
def test_every_modality_that_needs_a_qualifier_refuses_without_one(modality):
    for region in supported_regions(modality):
        result = lookup_cpt(modality, region, None)
        assert result.codes == []
        assert REQUIRED_QUALIFIER[modality] in result.reason


def test_a_combination_outside_the_table_yields_no_code():
    result = lookup_cpt(Modality.MRI, AnatomicalRegion.EXTREMITY, "with_contrast")
    assert result.codes == []
    assert "No validated code" in result.reason


def test_a_wrong_qualifier_for_the_modality_yields_no_code():
    """Contrast is not how a radiograph is coded."""
    result = lookup_cpt(Modality.XRAY, AnatomicalRegion.CHEST, "with_contrast")
    assert result.codes == []


# --- The distinctions the table exists to preserve ------------------------

def test_abdomen_and_retroperitoneum_ultrasound_code_differently():
    """Collapsing the two would code every renal scan as an abdominal one."""
    abdomen = lookup_cpt(
        Modality.ULTRASOUND, AnatomicalRegion.ABDOMEN, "complete"
    ).code_values
    renal = lookup_cpt(
        Modality.ULTRASOUND, AnatomicalRegion.RETROPERITONEUM, "complete"
    ).code_values
    assert abdomen == ["76700"]
    assert renal == ["76770"]


def test_chest_radiograph_views_select_different_codes():
    codes = [
        lookup_cpt(Modality.XRAY, AnatomicalRegion.CHEST, v).code_values[0]
        for v in ("1", "2", "3", "4+")
    ]
    assert codes == ["71045", "71046", "71047", "71048"]
    assert len(set(codes)) == 4


def test_ct_contrast_selects_different_codes():
    head = [
        lookup_cpt(Modality.CT, AnatomicalRegion.HEAD, q).code_values[0]
        for q in ("without_contrast", "with_contrast", "without_and_with_contrast")
    ]
    assert len(set(head)) == 3


# --- Option lists must not offer what the table cannot answer -------------

def test_every_offered_combination_resolves_to_a_code():
    """What supported_regions/supported_qualifiers offer is what the portal
    shows. An offered combination that yields no code is a silent dead end."""
    for modality in Modality:
        for region in supported_regions(modality):
            qualifiers = supported_qualifiers(modality, region)
            assert qualifiers, f"{modality.value}/{region.value} offers nothing"
            for qualifier in qualifiers:
                result = lookup_cpt(modality, region, qualifier)
                assert result.code_values, (
                    f"{modality.value}/{region.value}/{qualifier} is offered "
                    f"but resolves to no code: {result.reason}"
                )


def test_qualifiers_are_narrowed_by_region():
    """The modality-wide union is wider than any one region of it."""
    chest = supported_qualifiers(Modality.XRAY, AnatomicalRegion.CHEST)
    abdomen = supported_qualifiers(Modality.XRAY, AnatomicalRegion.ABDOMEN)
    assert "4+" in chest
    assert "4+" not in abdomen
    assert set(supported_qualifiers(Modality.XRAY)) >= set(chest) | set(abdomen)


def test_every_qualifier_in_the_table_has_a_human_label():
    for (_m, _r, qualifier) in CPT_TABLE:
        assert qualifier in QUALIFIER_LABELS, f"{qualifier} has no label"


def test_unknown_modality_offers_nothing():
    assert supported_regions(Modality.UNKNOWN) == []


# --- The notes that stop an empty field reading as "nothing to bill" ------

def test_the_validation_note_does_not_claim_the_code_is_billable():
    assert "not validated" in VALIDATION_NOTE.lower()
    assert "coder" in VALIDATION_NOTE.lower()


def test_the_absent_code_note_says_absent_rather_than_zero():
    assert "no procedure code" in NO_CODE_NOTE.lower()


def test_a_refusal_always_carries_a_reason():
    """An empty result with no explanation is the failure mode being fixed."""
    for modality in Modality:
        for region in AnatomicalRegion:
            for qualifier in [None] + sorted(QUALIFIER_LABELS):
                result = lookup_cpt(modality, region, qualifier)
                if not result.codes:
                    assert result.reason.strip(), (
                        f"{modality.value}/{region.value}/{qualifier} returned "
                        f"no code and no reason"
                    )
