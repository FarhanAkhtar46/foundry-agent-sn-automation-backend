import json
from typing import Any

from sqlalchemy import desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AutomationAuditEvent, AutomationJob, KBDecision, PolicyDecision
from app.utils.sanitization import sanitize_for_log

ACTIVE_JOB_STATUSES = ("queued", "queued_local", "processing")


class Repository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_job(
        self,
        incident_sys_id: str,
        source: str,
        correlation_id: str,
        incident_number: str | None = None,
        status: str = "queued",
        intent: str | None = None,
        failure_reason: str | None = None,
        dl_request_json: str | None = None,
    ) -> AutomationJob:
        job = AutomationJob(
            incident_sys_id=incident_sys_id,
            incident_number=incident_number,
            source=source,
            status=status,
            intent=intent,
            correlation_id=correlation_id,
            failure_reason=failure_reason,
            dl_request_json=dl_request_json,
        )
        self.session.add(job)
        await self.session.commit()
        await self.session.refresh(job)
        return job

    async def find_active_job_by_incident(self, incident_sys_id: str, source: str | None = None) -> AutomationJob | None:
        query = select(AutomationJob).where(
            AutomationJob.incident_sys_id == incident_sys_id,
            AutomationJob.status.in_(ACTIVE_JOB_STATUSES),
        )
        if source:
            query = query.where(AutomationJob.source == source)
        query = query.order_by(desc(AutomationJob.created_at))
        result = await self.session.execute(query)
        return result.scalars().first()

    async def get_job(self, job_id: str) -> AutomationJob | None:
        result = await self.session.execute(select(AutomationJob).where(AutomationJob.id == job_id))
        return result.scalar_one_or_none()

    async def get_latest_job_by_incident(self, incident_sys_id: str) -> AutomationJob | None:
        result = await self.session.execute(
            select(AutomationJob)
            .where(AutomationJob.incident_sys_id == incident_sys_id)
            .order_by(desc(AutomationJob.created_at))
        )
        return result.scalars().first()

    async def update_job_status(self, job_id: str, status: str, failure_reason: str | None = None) -> None:
        await self.session.execute(
            update(AutomationJob)
            .where(AutomationJob.id == job_id)
            .values(status=status, failure_reason=failure_reason)
        )
        await self.session.commit()

    async def update_job_intent(self, job_id: str, intent: str) -> None:
        await self.session.execute(update(AutomationJob).where(AutomationJob.id == job_id).values(intent=intent))
        await self.session.commit()

    async def increment_retry(self, job_id: str) -> AutomationJob | None:
        job = await self.get_job(job_id)
        if not job:
            return None
        job.retry_count = (job.retry_count or 0) + 1
        self.session.add(job)
        await self.session.commit()
        await self.session.refresh(job)
        return job

    async def create_audit_event(self, **kwargs: Any) -> AutomationAuditEvent:
        for key in ("policy_result", "details"):
            if key in kwargs and kwargs[key] is not None and not isinstance(kwargs[key], str):
                kwargs[key] = json.dumps(sanitize_for_log(kwargs[key]), default=str)
        event = AutomationAuditEvent(**kwargs)
        self.session.add(event)
        await self.session.commit()
        await self.session.refresh(event)
        return event

    async def create_kb_decision(self, **kwargs: Any) -> KBDecision:
        item = KBDecision(**kwargs)
        self.session.add(item)
        await self.session.commit()
        await self.session.refresh(item)
        return item

    async def create_policy_decision(self, **kwargs: Any) -> PolicyDecision:
        item = PolicyDecision(**kwargs)
        self.session.add(item)
        await self.session.commit()
        await self.session.refresh(item)
        return item
