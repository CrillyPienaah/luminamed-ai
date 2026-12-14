"""Report persistence operations and the rules that guard them."""
import copy
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from services.storage.models import EventType, Report, ReportEvent, ReportStatus


class ReportNotFound(LookupError):
    """No report exists with the requested study id."""


class ReportFinalised(RuntimeError):
    """The report has been signed and is no longer editable."""


class AttestationRequired(ValueError):
    """Finalising requires a named attesting radiologist."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def create_report(session: Session, payload: dict) -> Report:
    """Persist a freshly generated report.

    ``payload`` is the API's own report representation. The findings and
    impression are copied into ``ai_draft`` as well, giving an immutable record
    of what the model proposed before any human touched it.
    """
    metadata = payload.get("metadata") or {}
    study_id = metadata.get("study_id")
    if not study_id:
        raise ValueError("Report payload has no metadata.study_id")

    findings = copy.deepcopy(payload.get("findings") or [])
    impression = payload.get("impression") or ""

    report = Report(
        study_id=study_id,
        modality=metadata.get("modality") or "unknown",
        anatomical_region=metadata.get("anatomical_region") or "unknown",
        clinical_indication=payload.get("clinical_indication"),
        technique=payload.get("technique"),
        findings=findings,
        impression=impression,
        icd_codes=list(payload.get("icd_codes") or []),
        cpt_codes=list(payload.get("cpt_codes") or []),
        verification=metadata.get("verification_status"),
        model_version=metadata.get("model_version"),
        processing_time_ms=int(metadata.get("processing_time_ms") or 0),
        ai_draft={
            "findings": copy.deepcopy(findings),
            "impression": impression,
            "generated_at": _utcnow().isoformat(),
        },
        status=ReportStatus.PRELIMINARY.value,
    )
    session.add(report)
    session.flush()

    session.add(ReportEvent(
        study_id=study_id,
        event_type=EventType.GENERATED.value,
        actor=None,  # system
        detail={
            "model_version": report.model_version,
            "finding_count": len(findings),
            "verified": bool((report.verification or {}).get("is_verified")),
        },
    ))
    return report


def get_report(session: Session, study_id: str) -> Report:
    report = session.get(Report, study_id)
    if report is None:
        raise ReportNotFound(study_id)
    return report


def list_reports(
    session: Session,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Report]:
    """Worklist, newest first."""
    stmt = select(Report).order_by(Report.created_at.desc())
    if status:
        stmt = stmt.where(Report.status == status)
    return list(session.scalars(stmt.limit(limit).offset(offset)))


def count_reports(session: Session, status: Optional[str] = None) -> int:
    stmt = select(Report)
    if status:
        stmt = stmt.where(Report.status == status)
    return len(list(session.scalars(stmt)))


def update_report(
    session: Session,
    study_id: str,
    actor: str,
    findings: Optional[list] = None,
    impression: Optional[str] = None,
) -> Report:
    """Apply a human edit and record what changed.

    Raises:
        ReportFinalised: if the report has already been signed.
    """
    report = get_report(session, study_id)
    if report.is_finalised:
        raise ReportFinalised(study_id)

    changes: dict = {}

    if findings is not None and findings != report.findings:
        changes["findings"] = {
            "before_count": len(report.findings or []),
            "after_count": len(findings),
            "before": copy.deepcopy(report.findings),
        }
        # Reassigned rather than mutated: SQLAlchemy does not track in-place
        # changes to a JSON column.
        report.findings = copy.deepcopy(findings)

    if impression is not None and impression != report.impression:
        changes["impression"] = {"before": report.impression}
        report.impression = impression

    if not changes:
        return report

    report.updated_at = _utcnow()
    session.add(ReportEvent(
        study_id=study_id,
        event_type=EventType.EDITED.value,
        actor=actor or None,
        detail=changes,
    ))
    return report


def finalise_report(session: Session, study_id: str, actor: str) -> Report:
    """Sign a report off.

    Raises:
        ReportFinalised: if it has already been signed.
        AttestationRequired: if no attesting radiologist was named.
    """
    report = get_report(session, study_id)
    if report.is_finalised:
        raise ReportFinalised(study_id)

    actor = (actor or "").strip()
    if not actor:
        raise AttestationRequired(
            "A named attesting radiologist is required to finalise a report."
        )

    now = _utcnow()
    report.status = ReportStatus.FINALISED.value
    report.approved_by = actor
    report.approved_at = now
    report.updated_at = now

    session.add(ReportEvent(
        study_id=study_id,
        event_type=EventType.FINALISED.value,
        actor=actor,
        detail={
            "edited_from_ai_draft": report.edited_by_human,
            "finding_count": len(report.findings or []),
        },
    ))
    return report


def list_events(session: Session, study_id: str) -> list[ReportEvent]:
    get_report(session, study_id)  # 404 rather than an empty list
    stmt = (
        select(ReportEvent)
        .where(ReportEvent.study_id == study_id)
        .order_by(ReportEvent.id)
    )
    return list(session.scalars(stmt))
