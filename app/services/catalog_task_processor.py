from __future__ import annotations

import json
import re
from typing import Any

from app.config import settings
from app.services.audit_service import AuditService
from app.services.dl_agent_orchestration_service import DLAgentOrchestrationService


class CatalogTaskProcessor:
    """
    Handles the human-approval reply step of the DL creation flow.

    Mirrors IncidentProcessor.process_user_comment's regex-detection pattern,
    but classifies approve/reject instead of resolved/not-resolved.
    """

    def __init__(self, repo, servicenow_client) -> None:
        self.repo = repo
        self.sn = servicenow_client
        self.audit = AuditService(repo)

    async def process_approval_comment(
        self,
        *,
        task_sys_id: str,
        latest_comment: str,
        correlation_id: str,
        job_id: str | None = None,
        dl_agent_orchestration_service: DLAgentOrchestrationService | None = None,
    ) -> dict[str, Any]:
        job = await self.repo.get_job(job_id) if job_id else await self.repo.get_latest_job_by_incident(task_sys_id)

        if not job or job.status != "awaiting_approval":
            return {
                "status": "ignored",
                "decision": "not_awaiting_approval",
                "task_sys_id": task_sys_id,
                "correlation_id": correlation_id,
            }

        if self._is_approval(latest_comment):
            await self.repo.update_job_status(str(job.id), "approved")

            await self.audit.write_event(
                str(job.id),
                task_sys_id,
                "catalog_task_processor",
                "dl_approval_comment",
                "approve",
                "approved",
                correlation_id,
                details={"latest_comment": latest_comment[:500]},
            )

            if dl_agent_orchestration_service is None:
                return {
                    "status": "approved",
                    "decision": "dl_creation_approved",
                    "task_sys_id": task_sys_id,
                    "job_id": str(job.id),
                    "correlation_id": correlation_id,
                }

            # CatalogTaskContextBuilder can't re-derive the original DL request
            # from ServiceNow on this round - it must come from what was
            # persisted on the job when the webhook first created it.
            dl_request_override = None
            if job.dl_request_json:
                try:
                    dl_request_override = json.loads(job.dl_request_json)
                except (TypeError, ValueError):
                    dl_request_override = None

            result = await dl_agent_orchestration_service.process_job(
                task_sys_id=task_sys_id,
                job_id=str(job.id),
                correlation_id=correlation_id,
                dl_request_override=dl_request_override,
                approval_confirmed=True,
            )
            # process_job returns an AgentProcessResult model, but this method's
            # (and the route's) declared return type is dict[str, Any] - FastAPI's
            # implicit response validation rejects a raw model instance there.
            return result.model_dump()

        if self._is_rejection(latest_comment):
            await self.sn.add_catalog_task_work_note(
                task_sys_id,
                (
                    "Requester/approver rejected the proposed distribution list.\n"
                    f"Latest comment: {latest_comment[:500]}\n"
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.repo.update_job_status(str(job.id), "cancelled")

            await self.audit.write_event(
                str(job.id),
                task_sys_id,
                "catalog_task_processor",
                "dl_approval_comment",
                "reject",
                "cancelled",
                correlation_id,
                details={"latest_comment": latest_comment[:500]},
            )

            return {
                "status": "cancelled",
                "decision": "dl_creation_rejected",
                "task_sys_id": task_sys_id,
                "job_id": str(job.id),
                "correlation_id": correlation_id,
            }

        return {
            "status": "ignored",
            "decision": "comment_not_approval_related",
            "task_sys_id": task_sys_id,
            "job_id": str(job.id),
            "correlation_id": correlation_id,
        }

    @staticmethod
    def _is_approval(text: str) -> bool:
        text = (text or "").lower()
        keywords = [re.escape(k.lower()) for k in settings.DL_APPROVAL_KEYWORDS_APPROVE]
        return any(re.search(rf"\b{keyword}\b", text) for keyword in keywords)

    @staticmethod
    def _is_rejection(text: str) -> bool:
        text = (text or "").lower()
        keywords = [re.escape(k.lower()) for k in settings.DL_APPROVAL_KEYWORDS_REJECT]
        return any(re.search(rf"\b{keyword}\b", text) for keyword in keywords)
