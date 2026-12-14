"""The patient glossary must describe the report in front of the reader.

It previously returned the same eight chest-radiography terms for every
explanation. A patient whose renal ultrasound was clear was handed definitions
of pneumothorax, pleural effusion and cardiomegaly. These tests exist to keep
that from coming back.
"""
from services.explain import GLOSSARY, terms_in


RENAL_REPORT = (
    "IMPRESSION: Normal ultrasound of the right kidney. No hydronephrosis or "
    "focal mass. Preserved corticomedullary differentiation."
)

CHEST_REPORT = (
    "FINDINGS: Patchy consolidation in the right lower lobe. No pneumothorax. "
    "Small pleural effusion on the left."
)


# --- The regression that prompted this ------------------------------------

def test_a_kidney_report_is_not_given_chest_definitions():
    found = terms_in(RENAL_REPORT)
    for lung_term in (
        "pneumothorax", "pleural effusion", "cardiomegaly", "atelectasis",
        "consolidation", "infiltrate", "costophrenic angle", "cardiac silhouette",
    ):
        assert lung_term not in found, (
            f"{lung_term!r} was offered for a renal ultrasound"
        )


def test_a_kidney_report_gets_its_own_terms():
    found = terms_in(RENAL_REPORT)
    assert "hydronephrosis" in found
    assert "corticomedullary differentiation" in found


def test_a_chest_report_still_gets_chest_terms():
    found = terms_in(CHEST_REPORT)
    assert "consolidation" in found
    assert "pneumothorax" in found
    assert "pleural effusion" in found


# --- The invariant --------------------------------------------------------

def test_every_returned_term_occurs_in_the_report():
    for report in (RENAL_REPORT, CHEST_REPORT):
        lowered = report.lower()
        for term in terms_in(report):
            assert term.split()[0] in lowered, (
                f"{term!r} was returned but its first word is not in the report"
            )


def test_nothing_is_returned_for_a_report_with_no_jargon():
    assert terms_in("IMPRESSION: Everything looks fine.") == {}


def test_empty_input_returns_nothing():
    assert terms_in("") == {}
    assert terms_in("   ") == {}
    assert terms_in(None) == {}


def test_only_known_terms_are_ever_returned():
    for report in (RENAL_REPORT, CHEST_REPORT, "fracture oedema stenosis"):
        assert set(terms_in(report)) <= set(GLOSSARY)


# --- Matching behaviour ---------------------------------------------------

def test_matching_ignores_case():
    assert "hydronephrosis" in terms_in("No HYDRONEPHROSIS seen.")


def test_matching_is_whole_word_not_substring():
    """"no sedation" must not match "edema" / "oedema" style substrings."""
    assert "edema" not in terms_in("The patient required no sedation.")


def test_plural_and_inflected_forms_match():
    assert "nodule" in terms_in("Two small nodules in the right upper lobe.")
    assert "fracture" in terms_in("No acute fractures identified.")


def test_multi_word_terms_tolerate_extra_spacing():
    assert "pleural effusion" in terms_in("A small pleural  effusion is noted.")


def test_output_is_ordered_independently_of_the_glossary():
    found = terms_in(CHEST_REPORT)
    assert list(found) == sorted(found)


# --- The definitions themselves -------------------------------------------

def test_every_definition_is_plain_prose():
    for term, definition in GLOSSARY.items():
        assert definition.strip(), f"{term} has an empty definition"
        assert definition[0].isupper(), f"{term}: definition should read as a sentence"
        assert definition.rstrip().endswith("."), f"{term}: definition should end in a full stop"


def test_reassuring_terms_are_covered():
    """Words that frighten patients unnecessarily are worth defining."""
    assert "unremarkable" in terms_in("The study is otherwise unremarkable.")
    assert "lesion" in terms_in("A 4 mm lesion is noted.")
