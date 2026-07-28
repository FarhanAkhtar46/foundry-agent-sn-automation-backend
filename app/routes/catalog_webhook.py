from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.auth.request_auth import validate_api_key
from app.db.repository import Repository
from app.dependencies import get_repository, get_service_bus_client, get_servicenow_client
from app.schemas.catalog import (
    CatalogTaskCommentWebhookPayload,
    CatalogTaskWebhookResponse,
    ServiceNowCatalogTaskWebhook,
    parse_dl_request,
)
from app.services.audit_service import AuditService
from app.services.catalog_task_processor import CatalogTaskProcessor
from app.services.dl_agent_orchestration_service import DLAgentOrchestrationService
from app.services.dl_identity_resolver import resolve_dl_participant_emails
from app.services.dl_policy_validator import DLPolicyValidator
from app.services.foundry_agent_client import FoundryAgentClient
from app.services.service_bus_client import ServiceBusClient
from app.services.servicenow_client import ServiceNowClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["servicenow-catalog-webhook"])


async def _safe_update_catalog_tracking(
    *,
    task_sys_id: str,
    processed: bool | None = None,
    job_id: str | None = None,
    correlation_id: str | None = None,
    decision: str | None = None,
    last_status: str | None = None,
) -> None:
    try:
        sn = ServiceNowClient()

        await sn.update_catalog_task_tracking(
            task_sys_id,
            processed=processed,
            job_id=job_id,
            correlation_id=correlation_id,
            decision=decision,
            last_status=last_status,
        )
    except Exception as exc:
        logger.warning(
            "Failed to update ServiceNow Foundry tracking fields on sc_task. "
            "task_sys_id=%s job_id=%s correlation_id=%s error=%s",
            task_sys_id,
            job_id,
            correlation_id,
            exc,
        )


@router.post(
    "/catalog-tasks",
    response_model=CatalogTaskWebhookResponse,
    dependencies=[Depends(validate_api_key)],
)
async def receive_catalog_task_webhook(
    payload: ServiceNowCatalogTaskWebhook,
    request: Request,
    repo: Repository = Depends(get_repository),
    service_bus: ServiceBusClient = Depends(get_service_bus_client),
    sn: ServiceNowClient = Depends(get_servicenow_client),
) -> CatalogTaskWebhookResponse:
    correlation_id = payload.correlation_id or request.state.correlation_id
    task_sys_id = payload.task.sys_id

    if (payload.automation.automation_type or "").lower() != "dl_creation":
        await _safe_update_catalog_tracking(
            task_sys_id=task_sys_id,
            processed=False,
            correlation_id=correlation_id,
            decision="ignored_not_dl_creation",
            last_status="ignored",
        )

        return CatalogTaskWebhookResponse(
            status="ignored",
            reason="not_dl_creation",
            task_sys_id=task_sys_id,
            correlation_id=correlation_id,
        )

    existing = await repo.find_active_job_by_incident(task_sys_id, source="servicenow_catalog_dl_webhook")

    if existing:
        await _safe_update_catalog_tracking(
            task_sys_id=task_sys_id,
            processed=False,
            job_id=str(existing.id),
            correlation_id=existing.correlation_id,
            decision="duplicate_active_job",
            last_status="duplicate",
        )

        return CatalogTaskWebhookResponse(
            status="duplicate",
            reason="duplicate_active_job",
            job_id=existing.id,
            task_sys_id=task_sys_id,
            correlation_id=existing.correlation_id,
        )

    parsed_dl_request = parse_dl_request(payload.dl_request)
    parsed_dl_request, unresolved_dl_identities = await resolve_dl_participant_emails(parsed_dl_request, sn)
    policy = DLPolicyValidator().precheck_webhook_payload(parsed_dl_request.model_dump())

    job = await repo.create_job(
        incident_sys_id=task_sys_id,
        incident_number=payload.task.number,
        source="servicenow_catalog_dl_webhook",
        status="queued",
        correlation_id=correlation_id,
        dl_request_json=json.dumps(parsed_dl_request.model_dump()),
    )

    await repo.create_policy_decision(
        job_id=job.id,
        incident_sys_id=task_sys_id,
        policy_name="catalog_webhook_precheck",
        passed=policy.allowed,
        reason=policy.reason,
    )

    await AuditService(repo).write_event(
        job.id,
        task_sys_id,
        "servicenow_catalog_webhook",
        "webhook_received",
        "queued",
        "success",
        correlation_id,
        details={
            "ritm_number": payload.ritm.number,
            "dl_request": parsed_dl_request.model_dump(),
            "precheck": policy.model_dump(),
            "unresolved_dl_identities": unresolved_dl_identities,
        },
    )

    bus_result = await service_bus.send_catalog_task_job(
        job.id,
        task_sys_id,
        payload.ritm.sys_id,
        correlation_id,
        dl_request=parsed_dl_request.model_dump(),
    )

    if bus_result.get("status") == "disabled":
        await repo.update_job_status(job.id, "queued_local")

        await _safe_update_catalog_tracking(
            task_sys_id=task_sys_id,
            processed=False,
            job_id=str(job.id),
            correlation_id=correlation_id,
            decision="queued_for_local_processing",
            last_status="queued_local",
        )

        return CatalogTaskWebhookResponse(
            status="queued_local",
            job_id=job.id,
            task_sys_id=task_sys_id,
            correlation_id=correlation_id,
        )

    await _safe_update_catalog_tracking(
        task_sys_id=task_sys_id,
        processed=False,
        job_id=str(job.id),
        correlation_id=correlation_id,
        decision="queued_for_automation",
        last_status="queued",
    )

    return CatalogTaskWebhookResponse(
        status="queued",
        job_id=job.id,
        task_sys_id=task_sys_id,
        correlation_id=correlation_id,
    )


@router.post(
    "/catalog-task-comments",
    dependencies=[Depends(validate_api_key)],
)
async def receive_catalog_task_comment_webhook(
    payload: CatalogTaskCommentWebhookPayload,
    request: Request,
    repo: Repository = Depends(get_repository),
) -> dict[str, Any]:
    correlation_id = (
        payload.foundry_correlation_id
        or getattr(request.state, "correlation_id", None)
    )

    processor = CatalogTaskProcessor(repo=repo, servicenow_client=ServiceNowClient())

    dl_agent_service = DLAgentOrchestrationService(
        repo=repo,
        servicenow_client=ServiceNowClient(),
        foundry_agent_client=FoundryAgentClient(),
    )

    return await processor.process_approval_comment(
        task_sys_id=payload.sys_id,
        latest_comment=payload.latest_comment,
        correlation_id=correlation_id,
        job_id=payload.foundry_job_id,
        dl_agent_orchestration_service=dl_agent_service,
    )
