"""Persistence models for generated reports and their audit trail.

Two rules shape this schema:

1. The model's original draft is never overwritten. It is snapshotted on
   ``Report.ai_draft`` when the report is created, so what the system proposed
   can always be compared against what a human signed.
2. Every change is recorded as an event with an actor. A report that has been
   edited and finalised carries the trail that says who did what, and when.
"""
from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import (
    JSON, DateTime, ForeignKey, Integer, String, Text, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for all persisted models."""


class ReportStatus(str, Enum):
    """Lifecycle of a report."""

    PRELIMINARY = "preliminary"
    FINALISED = "finalised"


class EventType(str, Enum):
    """Audit event kinds."""

    GENERATED = "generated"
    EDITED = "edited"
    FINALISED = "finalised"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Report(Base):
    """A generated radiology report and its review state."""

    __tablename__ = "reports"

    study_id: Mapped[str] = mapped_column(String(64), primary_key=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    # Study descriptors
    modality: Mapped[str] = mapped_column(String(32), nullable=False)
    anatomical_region: Mapped[str] = mapped_column(
        String(32), default="unknown", nullable=False
    )
    clinical_indication: Mapped[str | None] = mapped_column(Text)
    technique: Mapped[str | None] = mapped_column(Text)

    # Report content. Mutable: this is what a radiologist edits.
    findings: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    impression: Mapped[str] = mapped_column(Text, default="", nullable=False)
    icd_codes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    cpt_codes: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    # Provenance
    verification: Mapped[dict | None] = mapped_column(JSON)
    model_version: Mapped[str | None] = mapped_column(String(128))
    processing_time_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Immutable snapshot of the model's output, written once at creation.
    ai_draft: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    # Review state
    status: Mapped[str] = mapped_column(
        String(16), default=ReportStatus.PRELIMINARY.value, nullable=False
    )
    approved_by: Mapped[str | None] = mapped_column(String(200))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    events: Mapped[list["ReportEvent"]] = relationship(
        back_populates="report",
        cascade="all, delete-orphan",
        order_by="ReportEvent.id",
    )

    @property
    def is_finalised(self) -> bool:
        return self.status == ReportStatus.FINALISED.value

    @property
    def edited_by_human(self) -> bool:
        """True when the signed content differs from the model's draft."""
        draft = self.ai_draft or {}
        return (
            draft.get("impression") != self.impression
            or draft.get("findings") != self.findings
        )


class ReportEvent(Base):
    """An audit entry against a report."""

    __tablename__ = "report_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    study_id: Mapped[str] = mapped_column(
        ForeignKey("reports.study_id", ondelete="CASCADE"), index=True, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(16), nullable=False)

    # None for system-generated events; a named person otherwise.
    actor: Mapped[str | None] = mapped_column(String(200))
    detail: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    report: Mapped[Report] = relationship(back_populates="events")
