from __future__ import annotations

from typing import Any

from app.config import settings
from app.services.audit_service import AuditService
from app.services.automation_runbook_client import AutomationRunbookClient
from app.services.dl_policy_validator import DLPolicyValidator
from app.utils.sanitization import sanitize_error


class DLFulfillmentService:
    """
    Executes DL (Distribution List) creation via the Azure Automation Runbook,
    mirroring the ProfileUpdateService / PasswordResetService fulfillment pattern.

    Split into two phases because the Runbook is asynchronous:
    - initiate_dl_creation: validates policy, fires the Runbook webhook, marks the
      job "dl_creation_in_progress". Does not wait for Exchange Online to finish.
    - finalize_dl_creation: called by the Runbook's callback (POST
      /api/automation/dl-callback) once Exchange Online has actually run.
    """

    def __init__(
        self,
        servicenow_client,
        automation_runbook_client: AutomationRunbookClient,
        repo,
        audit_service: AuditService,
    ) -> None:
        self.sn = servicenow_client
        self.runbook = automation_runbook_client
        self.repo = repo
        self.audit = audit_service
        self.policy = DLPolicyValidator()

    async def initiate_dl_creation(
        self,
        job_id: str,
        task_sys_id: str,
        dl_request: dict[str, Any],
        correlation_id: str,
        *,
        existing_dl_name_conflict: bool | None = None,
        privileged_result: dict | None = None,
    ) -> dict[str, Any]:
        policy = self.policy.evaluate(
            dl_request,
            action="dl_creation",
            approval_confirmed=True,
            existing_dl_name_conflict=existing_dl_name_conflict,
            privileged_result=privileged_result,
        )

        await self.repo.create_policy_decision(
            job_id=job_id,
            incident_sys_id=task_sys_id,
            policy_name=policy.policy_name,
            passed=policy.allowed,
            reason=policy.reason,
        )

        if not policy.allowed:
            await self.sn.add_catalog_task_work_note(
                task_sys_id,
                (
                    "Foundry Agent DL automation blocked after approval. "
                    f"Reason: {policy.reason}. "
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.repo.update_job_status(job_id, "escalated", failure_reason=policy.reason)

            await self.audit.write_event(
                job_id,
                task_sys_id,
                "dl_fulfillment_service",
                "dl_creation",
                "deny",
                policy.reason,
                correlation_id,
                policy_result=policy.model_dump(),
            )

            return {"status": "escalated", "reason": policy.reason}

        try:
            display_name = str(dl_request.get("display_name") or "")
            mail_nickname = str(dl_request.get("mail_nickname") or "")

            await self.runbook.trigger_create_distribution_list(
                job_id=job_id,
                task_sys_id=task_sys_id,
                display_name=display_name,
                mail_nickname=mail_nickname,
                description=str(dl_request.get("justification") or ""),
                owners=list(dl_request.get("owners") or []),
                members=list(dl_request.get("members") or []),
                allow_external_senders=bool(dl_request.get("allow_external_senders")),
                correlation_id=correlation_id,
            )

            await self.sn.add_catalog_task_work_note(
                task_sys_id,
                (
                    "Foundry Agent triggered Exchange Online distribution list creation. "
                    f"Name: {display_name}. Awaiting Automation Runbook completion. "
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.repo.update_job_status(job_id, "dl_creation_in_progress")

            await self.audit.write_event(
                job_id,
                task_sys_id,
                "dl_fulfillment_service",
                "dl_creation",
                "approve",
                "runbook_triggered",
                correlation_id,
                policy_result=policy.model_dump(),
                details={"display_name": display_name, "mail_nickname": mail_nickname},
            )

            return {"status": "dl_creation_in_progress"}
        except Exception as exc:
            safe_error = sanitize_error(exc)

            await self.sn.add_catalog_task_work_note(
                task_sys_id,
                (
                    "Foundry Agent could not trigger DL creation automation. "
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.repo.update_job_status(job_id, "failed", failure_reason="runbook_trigger_failed")

            await self.audit.write_event(
                job_id,
                task_sys_id,
                "dl_fulfillment_service",
                "dl_creation",
                "error",
                "failed",
                correlation_id,
                details={"error": safe_error},
            )

            return {"status": "failed", "reason": "runbook_trigger_failed"}

    async def finalize_dl_creation(
        self,
        *,
        job_id: str,
        task_sys_id: str,
        correlation_id: str,
        status: str,
        group_smtp_address: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        if status == "success":
            await self.sn.add_catalog_task_work_note(
                task_sys_id,
                (
                    "Exchange Online distribution list created successfully. "
                    f"Address: {group_smtp_address}. "
                    f"Correlation ID: {correlation_id}"
                ),
            )

            await self.sn.add_catalog_task_comment(
                task_sys_id,
                f"Your distribution list has been created: {group_smtp_address}",
            )

            await self.sn.close_catalog_task(
                task_sys_id,
                settings.SERVICENOW_CATALOG_TASK_STATE_CLOSED_COMPLETE,
                "Distribution list created by Foundry Agent automation via Exchange Online.",
            )

            await self.repo.update_job_status(job_id, "completed")

            await self.audit.write_event(
                job_id,
                task_sys_id,
                "dl_fulfillment_service",
                "dl_creation",
                "approve",
                "completed",
                correlation_id,
                details={"group_smtp_address": group_smtp_address},
            )

            return {"status": "completed", "group_smtp_address": group_smtp_address}

        safe_error = sanitize_error(error or "dl_creation_failed")

        await self.sn.add_catalog_task_work_note(
            task_sys_id,
            (
                "Exchange Online distribution list creation failed. "
                f"Correlation ID: {correlation_id}"
            ),
        )

        await self.repo.update_job_status(job_id, "failed", failure_reason="dl_creation_failed")

        await self.audit.write_event(
            job_id,
            task_sys_id,
            "dl_fulfillment_service",
            "dl_creation",
            "error",
            "failed",
            correlation_id,
            details={"error": safe_error},
        )

        return {"status": "failed", "reason": "dl_creation_failed"}
