from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth.request_auth import validate_api_key
from app.config import settings
from app.db.repository import Repository
from app.dependencies import get_repository, get_service_bus_client
from app.schemas.servicenow import ServiceNowIncidentWebhook, WebhookResponse
from app.services.audit_service import AuditService
from app.services.graph_client import GraphClient
from app.services.incident_processor import IncidentProcessor
from app.services.policy_engine import PolicyEngine
from app.services.service_bus_client import ServiceBusClient
from app.services.servicenow_client import ServiceNowClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["servicenow-webhook"])


class IncidentCommentWebhookPayload(BaseModel):
    sys_id: str = Field(..., description="ServiceNow incident sys_id")
    number: str | None = None
    state: str | None = None
    latest_comment: str = Field(..., description="Latest customer-visible comment")
    caller_id: str | None = None
    caller_display: str | None = None
    source: str | None = "servicenow_customer_comment_business_rule"

    cowork_job_id: str | None = None
    cowork_correlation_id: str | None = None
    cowork_decision: str | None = None
    cowork_last_status: str | None = None


async def _safe_update_cowork_tracking(
    *,
    incident_sys_id: str,
    processed: bool | None = None,
    job_id: str | None = None,
    correlation_id: str | None = None,
    decision: str | None = None,
    last_status: str | None = None,
    authenticated_user_upn: str | None = None,
) -> None:
    try:
        sn = ServiceNowClient()

        await sn.update_cowork_tracking(
            incident_sys_id,
            processed=processed,
            job_id=job_id,
            correlation_id=correlation_id,
            decision=decision,
            last_status=last_status,
            authenticated_user_upn=authenticated_user_upn,
        )

    except Exception as exc:
        logger.warning(
            "Failed to update ServiceNow Cowork tracking fields. "
            "incident_sys_id=%s job_id=%s correlation_id=%s error=%s",
            incident_sys_id,
            job_id,
            correlation_id,
            exc,
        )


@router.post(
    "/incidents",
    response_model=WebhookResponse,
    dependencies=[Depends(validate_api_key)],
)
async def receive_incident_webhook(
    payload: ServiceNowIncidentWebhook,
    request: Request,
    repo: Repository = Depends(get_repository),
    service_bus: ServiceBusClient = Depends(get_service_bus_client),
) -> WebhookResponse:
    correlation_id = request.state.correlation_id

    if str(payload.state or "").lower() not in {
        value.lower() for value in settings.SERVICENOW_STATE_NEW_VALUES
    }:
        await _safe_update_cowork_tracking(
            incident_sys_id=payload.sys_id,
            processed=False,
            correlation_id=correlation_id,
            decision="ignored_incident_not_new",
            last_status="ignored",
            authenticated_user_upn=payload.u_authenticated_user_upn,
        )

        return WebhookResponse(
            status="ignored",
            reason="incident_not_new",
            incident_sys_id=payload.sys_id,
            correlation_id=correlation_id,
        )

    existing = await repo.find_active_job_by_incident(payload.sys_id)

    if existing:
        await _safe_update_cowork_tracking(
            incident_sys_id=payload.sys_id,
            processed=False,
            job_id=str(existing.id),
            correlation_id=existing.correlation_id,
            decision="duplicate_active_job",
            last_status="duplicate",
            authenticated_user_upn=payload.u_authenticated_user_upn,
        )

        return WebhookResponse(
            status="duplicate",
            reason="duplicate_active_job",
            job_id=existing.id,
            incident_sys_id=payload.sys_id,
            correlation_id=existing.correlation_id,
        )

    policy = PolicyEngine().precheck_webhook_payload(payload.model_dump())

    job = await repo.create_job(
        incident_sys_id=payload.sys_id,
        incident_number=payload.number,
        source=payload.source or "servicenow_webhook",
        status="queued",
        correlation_id=correlation_id,
    )

    await repo.create_policy_decision(
        job_id=job.id,
        incident_sys_id=payload.sys_id,
        policy_name="webhook_precheck",
        passed=policy.allowed,
        reason=policy.reason,
    )

    await AuditService(repo).write_event(
        job.id,
        payload.sys_id,
        "servicenow_webhook",
        "webhook_received",
        "queued",
        "success",
        correlation_id,
        details={
            "number": payload.number,
            "precheck": policy.model_dump(),
        },
    )

    bus_result = await service_bus.send_incident_job(
        job.id,
        payload.sys_id,
        correlation_id,
    )

    if bus_result.get("status") == "disabled":
        await repo.update_job_status(job.id, "queued_local")

        await _safe_update_cowork_tracking(
            incident_sys_id=payload.sys_id,
            processed=False,
            job_id=str(job.id),
            correlation_id=correlation_id,
            decision="queued_for_local_processing",
            last_status="queued_local",
            authenticated_user_upn=payload.u_authenticated_user_upn,
        )

        return WebhookResponse(
            status="queued_local",
            job_id=job.id,
            incident_sys_id=payload.sys_id,
            correlation_id=correlation_id,
        )

    await _safe_update_cowork_tracking(
        incident_sys_id=payload.sys_id,
        processed=False,
        job_id=str(job.id),
        correlation_id=correlation_id,
        decision="queued_for_automation",
        last_status="queued",
        authenticated_user_upn=payload.u_authenticated_user_upn,
    )

    return WebhookResponse(
        status="queued",
        job_id=job.id,
        incident_sys_id=payload.sys_id,
        correlation_id=correlation_id,
    )


@router.post(
    "/incident-comments",
    dependencies=[Depends(validate_api_key)],
)
async def receive_incident_comment_webhook(
    payload: IncidentCommentWebhookPayload,
    request: Request,
    repo: Repository = Depends(get_repository),
) -> dict[str, Any]:
    correlation_id = (
        payload.cowork_correlation_id
        or getattr(request.state, "correlation_id", None)
    )

    processor = IncidentProcessor(
        repo=repo,
        servicenow_client=ServiceNowClient(),
        graph_client=GraphClient(),
    )

    return await processor.process_user_comment(
        incident_sys_id=payload.sys_id,
        latest_comment=payload.latest_comment,
        correlation_id=correlation_id,
        job_id=payload.cowork_job_id,
        caller_display=payload.caller_display,
    )