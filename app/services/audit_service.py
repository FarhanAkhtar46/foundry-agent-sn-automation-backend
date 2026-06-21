from typing import Any

from app.db.repository import Repository


class AuditService:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    async def write_event(
        self,
        job_id: str,
        incident_sys_id: str,
        actor: str,
        action: str,
        decision: str,
        result: str,
        correlation_id: str,
        requester_upn: str | None = None,
        target_upn: str | None = None,
        policy_result: Any | None = None,
        details: Any | None = None,
    ):
        return await self.repo.create_audit_event(
            job_id=job_id,
            incident_sys_id=incident_sys_id,
            actor=actor,
            action=action,
            decision=decision,
            result=result,
            requester_upn=requester_upn,
            target_upn=target_upn,
            policy_result=policy_result,
            details=details,
            correlation_id=correlation_id,
        )
