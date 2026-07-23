from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth.request_auth import validate_runbook_callback_key
from app.db.repository import Repository
from app.dependencies import get_repository, get_servicenow_client
from app.services.audit_service import AuditService
from app.services.automation_runbook_client import AutomationRunbookClient
from app.services.dl_fulfillment_service import DLFulfillmentService
from app.services.servicenow_client import ServiceNowClient

router = APIRouter(prefix="/automation", tags=["automation-runbook-callback"])


class DLCreationCallbackPayload(BaseModel):
    job_id: str = Field(..., min_length=1)
    task_sys_id: str = Field(..., min_length=1)
    correlation_id: str = Field(..., min_length=1)
    status: str = Field(..., description="'success' or 'failed'")
    group_smtp_address: str | None = None
    error: str | None = None


@router.post(
    "/dl-callback",
    dependencies=[Depends(validate_runbook_callback_key)],
)
async def receive_dl_creation_callback(
    payload: DLCreationCallbackPayload,
    repo: Repository = Depends(get_repository),
    sn: ServiceNowClient = Depends(get_servicenow_client),
) -> dict:
    """
    Called by the Azure Automation Runbook once it finishes running
    New-DistributionGroup / Add-DistributionGroupMember against Exchange Online.

    The Runbook trigger (AutomationRunbookClient.trigger_create_distribution_list)
    is fire-and-forget, so this callback is the only place the actual DL creation
    result reaches the backend.
    """
    service = DLFulfillmentService(
        sn,
        AutomationRunbookClient(),
        repo,
        AuditService(repo),
    )

    return await service.finalize_dl_creation(
        job_id=payload.job_id,
        task_sys_id=payload.task_sys_id,
        correlation_id=payload.correlation_id,
        status=payload.status,
        group_smtp_address=payload.group_smtp_address,
        error=payload.error,
    )
