"""Tests for the report store.

The rules under test are the ones that make an attestation mean something:
the model's draft is never overwritten, a signed report cannot be edited,
signing requires a named radiologist, and everything that happened is recorded.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from services.storage.database import normalise_database_url
from services.storage.models import Base, EventType, ReportStatus
from services.storage.repository import (
    AttestationRequired, ReportFinalised, ReportNotFound,
    count_reports, create_report, finalise_report, get_report, list_events,
    list_reports, update_report,
)


@pytest.fixture()
def session():
    """An isolated in-memory database per test."""
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    s = factory()
    try:
        yield s
    finally:
        s.close()
        engine.dispose()


def payload(study_id="study_1", impression="No acute abnormality.", findings=None):
    """A report payload shaped like the API's own model_dump()."""
    return {
        "clinical_indication": "Cough, three weeks",
        "technique": "XRAY examination performed",
        "findings": findings if findings is not None else [
            {
                "text": "Right lower lobe opacity.",
                "location": "right lower lobe",
                "severity": "moderate",
                "confidence": 0.71,
                "supported_by_image": True,
            }
        ],
        "impression": impression,
        "icd_codes": ["J18.9"],
        "cpt_codes": ["71046"],
        "metadata": {
            "study_id": study_id,
            "modality": "xray",
            "anatomical_region": "chest",
            "model_version": "gemini-test",
            "processing_time_ms": 1234,
            "verification_status": {
                "is_verified": True,
                "confidence": 0.8,
                "hallucination_score": 0.1,
            },
        },
    }


# --- Creation -------------------------------------------------------------

def test_create_report_persists_content(session):
    report = create_report(session, payload())
    session.commit()

    stored = get_report(session, "study_1")
    assert stored.modality == "xray"
    assert stored.impression == "No acute abnormality."
    assert stored.icd_codes == ["J18.9"]
    assert stored.status == ReportStatus.PRELIMINARY.value
    assert report.study_id == stored.study_id


def test_create_report_requires_a_study_id(session):
    bad = payload()
    bad["metadata"]["study_id"] = None
    with pytest.raises(ValueError):
        create_report(session, bad)


def test_creation_logs_a_generated_event(session):
    create_report(session, payload())
    session.commit()

    events = list_events(session, "study_1")
    assert [e.event_type for e in events] == [EventType.GENERATED.value]
    assert events[0].actor is None  # system, not a person
    assert events[0].detail["finding_count"] == 1


def test_new_report_is_not_marked_as_human_edited(session):
    report = create_report(session, payload())
    session.commit()
    assert report.edited_by_human is False
    assert report.is_finalised is False


# --- The AI draft is immutable -------------------------------------------

def test_ai_draft_survives_an_edit(session):
    create_report(session, payload())
    session.commit()

    update_report(
        session, "study_1", actor="Dr. Mensah",
        impression="Findings consistent with pneumonia.",
    )
    session.commit()

    stored = get_report(session, "study_1")
    assert stored.impression == "Findings consistent with pneumonia."
    # The model's original wording is still recoverable.
    assert stored.ai_draft["impression"] == "No acute abnormality."
    assert stored.edited_by_human is True


def test_ai_draft_findings_are_a_copy_not_a_reference(session):
    data = payload()
    create_report(session, data)
    session.commit()

    # Mutating the caller's payload after the fact must not reach the store.
    data["findings"][0]["text"] = "mutated after the call"

    stored = get_report(session, "study_1")
    assert stored.ai_draft["findings"][0]["text"] == "Right lower lobe opacity."
    assert stored.findings[0]["text"] == "Right lower lobe opacity."


# --- Editing --------------------------------------------------------------

def test_edit_replaces_findings_and_records_the_before_state(session):
    create_report(session, payload())
    session.commit()

    update_report(session, "study_1", actor="Dr. Mensah", findings=[])
    session.commit()

    stored = get_report(session, "study_1")
    assert stored.findings == []

    edits = [e for e in list_events(session, "study_1")
             if e.event_type == EventType.EDITED.value]
    assert len(edits) == 1
    assert edits[0].actor == "Dr. Mensah"
    assert edits[0].detail["findings"]["before_count"] == 1
    assert edits[0].detail["findings"]["after_count"] == 0
    assert edits[0].detail["findings"]["before"][0]["text"] == "Right lower lobe opacity."


def test_a_no_op_edit_writes_no_event(session):
    create_report(session, payload())
    session.commit()

    update_report(session, "study_1", actor="Dr. Mensah",
                  impression="No acute abnormality.")
    session.commit()

    assert [e.event_type for e in list_events(session, "study_1")] == [
        EventType.GENERATED.value
    ]


def test_editing_an_unknown_report_raises(session):
    with pytest.raises(ReportNotFound):
        update_report(session, "nope", actor="Dr. Mensah", impression="x")


# --- Finalising -----------------------------------------------------------

def test_finalise_records_the_attesting_radiologist(session):
    create_report(session, payload())
    session.commit()

    report = finalise_report(session, "study_1", "Dr. A. Mensah, FRCR")
    session.commit()

    assert report.status == ReportStatus.FINALISED.value
    assert report.approved_by == "Dr. A. Mensah, FRCR"
    assert report.approved_at is not None
    assert report.is_finalised is True


def test_finalise_requires_a_name(session):
    create_report(session, payload())
    session.commit()

    for blank in ("", "   ", None):
        with pytest.raises(AttestationRequired):
            finalise_report(session, "study_1", blank)

    assert get_report(session, "study_1").status == ReportStatus.PRELIMINARY.value


def test_a_finalised_report_cannot_be_edited(session):
    create_report(session, payload())
    finalise_report(session, "study_1", "Dr. Mensah")
    session.commit()

    with pytest.raises(ReportFinalised):
        update_report(session, "study_1", actor="Dr. Mensah", impression="changed")

    session.rollback()
    assert get_report(session, "study_1").impression == "No acute abnormality."


def test_a_report_cannot_be_finalised_twice(session):
    create_report(session, payload())
    finalise_report(session, "study_1", "Dr. Mensah")
    session.commit()

    with pytest.raises(ReportFinalised):
        finalise_report(session, "study_1", "Dr. Someone Else")


def test_finalise_event_says_whether_the_draft_was_edited(session):
    create_report(session, payload())
    update_report(session, "study_1", actor="Dr. Mensah", impression="Pneumonia.")
    finalise_report(session, "study_1", "Dr. Mensah")
    session.commit()

    final = [e for e in list_events(session, "study_1")
             if e.event_type == EventType.FINALISED.value][0]
    assert final.detail["edited_from_ai_draft"] is True


def test_finalise_event_marks_an_unedited_draft_as_unedited(session):
    create_report(session, payload())
    finalise_report(session, "study_1", "Dr. Mensah")
    session.commit()

    final = [e for e in list_events(session, "study_1")
             if e.event_type == EventType.FINALISED.value][0]
    assert final.detail["edited_from_ai_draft"] is False


# --- Audit trail ----------------------------------------------------------

def test_audit_trail_is_in_order(session):
    create_report(session, payload())
    update_report(session, "study_1", actor="Dr. Mensah", impression="Pneumonia.")
    finalise_report(session, "study_1", "Dr. Mensah")
    session.commit()

    assert [e.event_type for e in list_events(session, "study_1")] == [
        EventType.GENERATED.value,
        EventType.EDITED.value,
        EventType.FINALISED.value,
    ]


def test_audit_of_an_unknown_report_raises(session):
    with pytest.raises(ReportNotFound):
        list_events(session, "nope")


# --- Worklist -------------------------------------------------------------

def test_list_reports_is_newest_first(session):
    from datetime import datetime, timedelta, timezone

    for i in range(3):
        report = create_report(session, payload(study_id=f"study_{i}"))
        # created_at defaults to "now" for all three inside one test, so it is
        # set explicitly to make the ordering unambiguous.
        report.created_at = datetime.now(timezone.utc) + timedelta(seconds=i)
    session.commit()

    assert [r.study_id for r in list_reports(session)] == [
        "study_2", "study_1", "study_0"
    ]


def test_list_reports_filters_by_status(session):
    create_report(session, payload(study_id="a"))
    create_report(session, payload(study_id="b"))
    finalise_report(session, "b", "Dr. Mensah")
    session.commit()

    preliminary = list_reports(session, status=ReportStatus.PRELIMINARY.value)
    finalised = list_reports(session, status=ReportStatus.FINALISED.value)

    assert [r.study_id for r in preliminary] == ["a"]
    assert [r.study_id for r in finalised] == ["b"]
    assert count_reports(session) == 2
    assert count_reports(session, status=ReportStatus.FINALISED.value) == 1


def test_list_reports_paginates(session):
    for i in range(5):
        create_report(session, payload(study_id=f"study_{i}"))
    session.commit()

    assert len(list_reports(session, limit=2)) == 2
    assert len(list_reports(session, limit=2, offset=4)) == 1


def test_get_unknown_report_raises(session):
    with pytest.raises(ReportNotFound):
        get_report(session, "nope")


# --- Connection URLs ------------------------------------------------------

def test_legacy_postgres_scheme_is_normalised():
    # Railway and Heroku both inject "postgres://", which SQLAlchemy rejects.
    assert normalise_database_url("postgres://u:p@host:5432/db") == \
        "postgresql://u:p@host:5432/db"


def test_other_database_urls_are_left_alone():
    for url in (
        "postgresql://u:p@host/db",
        "postgresql+psycopg://u:p@host/db",
        "sqlite:///./luminamed.db",
    ):
        assert normalise_database_url(url) == url
