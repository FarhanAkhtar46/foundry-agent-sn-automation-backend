from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import settings
from app.services.dl_powershell_script_builder import build_create_dl_powershell_script
from app.services.exceptions import ExternalServiceDisabledError, ExternalServiceError
from app.utils.sanitization import sanitize_error

logger = logging.getLogger(__name__)


class AutomationRunbookClient:
    """
    Triggers the Azure Automation Runbook that runs Exchange Online PowerShell
    cmdlets (New-DistributionGroup / Add-DistributionGroupMember) via app-only
    certificate auth.

    Azure Automation HTTP-triggered webhooks respond immediately (job accepted)
    and run the runbook asynchronously — this call does NOT return the DL
    creation result. The runbook's final step must POST results back to
    POST /api/automation/dl-callback (app/routes/automation_callback.py).
    """

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.enabled = settings.AUTOMATION_RUNBOOK_ENABLED
        self.webhook_url = (settings.AUTOMATION_RUNBOOK_WEBHOOK_URL or "").strip()
        self.timeout = settings.AUTOMATION_RUNBOOK_TIMEOUT_SECONDS
        self._client = client

    async def trigger_create_distribution_list(
        self,
        *,
        job_id: str,
        task_sys_id: str,
        display_name: str,
        mail_nickname: str,
        description: str,
        owners: list[str],
        members: list[str],
        allow_external_senders: bool,
        correlation_id: str,
    ) -> dict[str, Any]:
        if not self.enabled:
            raise ExternalServiceDisabledError("Azure Automation Runbook integration is disabled")

        if not self.webhook_url:
            raise ExternalServiceDisabledError("AUTOMATION_RUNBOOK_WEBHOOK_URL is missing")

        body = {
            "job_id": job_id,
            "task_sys_id": task_sys_id,
            "display_name": display_name,
            "mail_nickname": mail_nickname,
            "description": description,
            "owners": owners,
            "members": members,
            "allow_external_senders": allow_external_senders,
            "correlation_id": correlation_id,
            # Informational only - the Runbook is expected to use the structured
            # fields above, not eval this text. Included so the Automation job
            # history shows exactly what the human approved.
            "powershell_preview": build_create_dl_powershell_script(
                {
                    "display_name": display_name,
                    "mail_nickname": mail_nickname,
                    "justification": description,
                    "owners": owners,
                    "members": members,
                    "allow_external_senders": allow_external_senders,
                }
            ),
        }

        async def send(client: httpx.AsyncClient) -> dict[str, Any]:
            response = await client.post(
                self.webhook_url,
                json=body,
                timeout=self.timeout,
            )

            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                logger.exception("Azure Automation Runbook trigger failed")
                raise ExternalServiceError(sanitize_error(exc)) from exc

            data = response.json() if response.content else {}
            return data if isinstance(data, dict) else {"raw": data}

        if self._client:
            return await send(self._client)

        async with httpx.AsyncClient() as client:
            return await send(client)
