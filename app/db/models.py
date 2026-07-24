import datetime as dt
import uuid

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def new_id() -> str:
    return str(uuid.uuid4())


class AutomationJob(Base):
    __tablename__ = "automation_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    incident_sys_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    incident_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    intent: Mapped[str | None] = mapped_column(String(100), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON-serialized ParsedDLRequest, captured at webhook-receive time for the DL
    # creation path. CatalogTaskContextBuilder cannot re-derive this from
    # ServiceNow on round 2 (approval), so it must be persisted here and re-supplied
    # as dl_request_override when the job is re-processed after human approval.
    dl_request_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    audit_events: Mapped[list["AutomationAuditEvent"]] = relationship(back_populates="job")

    __table_args__ = (
        Index("ix_automation_jobs_source_status", "source", "status"),
    )


class AutomationAuditEvent(Base):
    __tablename__ = "automation_audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("automation_jobs.id"), nullable=False, index=True)
    incident_sys_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    decision: Mapped[str] = mapped_column(String(100), nullable=False)
    result: Mapped[str] = mapped_column(String(100), nullable=False)
    requester_upn: Mapped[str | None] = mapped_column(String(255), nullable=True)
    target_upn: Mapped[str | None] = mapped_column(String(255), nullable=True)
    policy_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    job: Mapped[AutomationJob] = relationship(back_populates="audit_events")


class KBDecision(Base):
    __tablename__ = "kb_decisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("automation_jobs.id"), nullable=False, index=True)
    incident_sys_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    kb_sys_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    kb_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    metadata_classification: Mapped[str | None] = mapped_column(String(50), nullable=True)
    content_classification: Mapped[str | None] = mapped_column(String(50), nullable=True)
    final_decision: Mapped[str] = mapped_column(String(50), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class PolicyDecision(Base):
    __tablename__ = "policy_decisions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("automation_jobs.id"), nullable=False, index=True)
    incident_sys_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    policy_name: Mapped[str] = mapped_column(String(100), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
