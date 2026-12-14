"""Worklist endpoints: list, read, edit, finalise and audit stored reports.

A report is immutable once signed. Edits are attributed, and the model's
original draft is kept alongside the signed content so the two can be compared.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from services.coding import NO_CODE_NOTE, VALIDATION_NOTE
from services.storage import (
    AttestationRequired, Report, ReportFinalised, ReportNotFound,
    finalise_report, get_report, list_events, list_reports, session_scope,
    update_report,
)

router = APIRouter(prefix="/v1/reports", tags=["worklist"])


# --- Schemas --------------------------------------------------------------

class FindingPayload(BaseModel):
    text: str
    location: Optional[str] = None
    severity: Optional[str] = None
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    supported_by_image: bool = False


class ReportSummary(BaseModel):
    study_id: str
    modality: str
    status: str
    finding_count: int
    # Severity breakdown travels with the summary so the quality view does not
    # have to fetch every report in the worklist to count them.
    severity_counts: dict[str, int]
    is_verified: Optional[bool] = None
    verification_confidence: Optional[float] = None
    edited_from_ai_draft: bool
    processing_time_ms: int
    approved_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ReportDetail(ReportSummary):
    # "model_version" sits in Pydantic v2's protected "model_" namespace; the
    # field name matches the API's existing vocabulary, so the guard is lifted
    # rather than the field renamed.
    model_config = ConfigDict(protected_namespaces=())

    anatomical_region: str
    clinical_indication: Optional[str] = None
    technique: Optional[str] = None
    findings: list[dict]
    impression: str
    icd_codes: list[str]
    cpt_codes: list[str]
    coding_note: Optional[str] = None
    verification: Optional[dict] = None
    model_version: Optional[str] = None
    ai_draft: dict
    approved_at: Optional[datetime] = None


class UpdateReportRequest(BaseModel):
    actor: str = Field(..., min_length=1, description="Who is making the edit")
    findings: Optional[list[FindingPayload]] = None
    impression: Optional[str] = None


class FinaliseRequest(BaseModel):
    actor: str = Field(
        ..., min_length=1, description="Attesting radiologist, name and credentials"
    )


class AuditEvent(BaseModel):
    id: int
    event_type: str
    actor: Optional[str] = None
    detail: dict
    created_at: datetime


# --- Serialisation --------------------------------------------------------

def _severity_counts(findings) -> dict[str, int]:
    counts: dict[str, int] = {}
    for finding in findings or []:
        key = str((finding or {}).get("severity") or "unknown").lower()
        counts[key] = counts.get(key, 0) + 1
    return counts


def _summary_fields(report: Report) -> dict:
    verification = report.verification or {}
    confidence = verification.get("confidence")
    return {
        "study_id": report.study_id,
        "modality": report.modality,
        "status": report.status,
        "finding_count": len(report.findings or []),
        "severity_counts": _severity_counts(report.findings),
        "is_verified": verification.get("is_verified"),
        "verification_confidence": (
            float(confidence) if isinstance(confidence, (int, float)) else None
        ),
        "edited_from_ai_draft": report.edited_by_human,
        "processing_time_ms": report.processing_time_ms or 0,
        "approved_by": report.approved_by,
        "created_at": report.created_at,
        "updated_at": report.updated_at,
    }


def to_summary(report: Report) -> ReportSummary:
    return ReportSummary(**_summary_fields(report))


def to_detail(report: Report) -> ReportDetail:
    # Derived rather than stored: the note is a fixed consequence of whether a
    # code is present, and adding a column would need a migration the project
    # has no mechanism for (create_all cannot ALTER an existing table).
    cpt_codes = report.cpt_codes or []
    return ReportDetail(
        **_summary_fields(report),
        anatomical_region=report.anatomical_region,
        clinical_indication=report.clinical_indication,
        technique=report.technique,
        findings=report.findings or [],
        impression=report.impression or "",
        icd_codes=report.icd_codes or [],
        cpt_codes=cpt_codes,
        coding_note=VALIDATION_NOTE if cpt_codes else NO_CODE_NOTE,
        verification=report.verification,
        model_version=report.model_version,
        ai_draft=report.ai_draft or {},
        approved_at=report.approved_at,
    )


# --- Routes ---------------------------------------------------------------

@router.get("", response_model=list[ReportSummary])
async def get_worklist(
    status: Optional[str] = Query(
        None, description="Filter by status: preliminary or finalised"
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """List stored reports, newest first."""
    with session_scope() as session:
        return [to_summary(r) for r in list_reports(session, status, limit, offset)]


@router.get("/{study_id}", response_model=ReportDetail)
async def read_report(study_id: str):
    """Fetch one report, including the model's original draft."""
    with session_scope() as session:
        try:
            return to_detail(get_report(session, study_id))
        except ReportNotFound:
            raise HTTPException(status_code=404, detail=f"No report {study_id}")


@router.patch("/{study_id}", response_model=ReportDetail)
async def edit_report(study_id: str, request: UpdateReportRequest):
    """Apply a radiologist's edit. Rejected once the report is signed."""
    with session_scope() as session:
        try:
            report = update_report(
                session,
                study_id,
                actor=request.actor,
                findings=(
                    [f.model_dump() for f in request.findings]
                    if request.findings is not None else None
                ),
                impression=request.impression,
            )
            return to_detail(report)
        except ReportNotFound:
            raise HTTPException(status_code=404, detail=f"No report {study_id}")
        except ReportFinalised:
            raise HTTPException(
                status_code=409,
                detail="This report has been finalised and can no longer be edited.",
            )


@router.post("/{study_id}/finalise", response_model=ReportDetail)
async def sign_report(study_id: str, request: FinaliseRequest):
    """Sign a report off against a named radiologist."""
    with session_scope() as session:
        try:
            return to_detail(finalise_report(session, study_id, request.actor))
        except ReportNotFound:
            raise HTTPException(status_code=404, detail=f"No report {study_id}")
        except ReportFinalised:
            raise HTTPException(
                status_code=409, detail="This report has already been finalised."
            )
        except AttestationRequired as e:
            raise HTTPException(status_code=422, detail=str(e))


@router.get("/{study_id}/audit", response_model=list[AuditEvent])
async def read_audit_trail(study_id: str):
    """Full history of what happened to this report."""
    with session_scope() as session:
        try:
            events = list_events(session, study_id)
        except ReportNotFound:
            raise HTTPException(status_code=404, detail=f"No report {study_id}")
        return [
            AuditEvent(
                id=e.id,
                event_type=e.event_type,
                actor=e.actor,
                detail=e.detail or {},
                created_at=e.created_at,
            )
            for e in events
        ]
