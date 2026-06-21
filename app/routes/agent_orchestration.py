from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.auth.request_auth import validate_api_key
from app.dependencies import get_agent_orchestration_service
from app.schemas.foundry_agent import (
    AgentActionExecuteRequest,
    AgentDecision,
    AgentJobRequest,
    AgentKnowledgeOptionsRequest,
    AgentKnowledgeOptionsResponse,
    AgentPolicyValidateRequest,
    AgentPolicyValidateResponse,
    AgentProcessResult,
)
from app.services.agent_orchestration_service import AgentOrchestrationService
from app.services.policy_engine import PolicyResult


router = APIRouter(
    tags=["azure-foundry-agent-tools"],
    dependencies=[Depends(validate_api_key)],
)


@router.post("/agent/jobs/process", response_model=AgentProcessResult)
async def process_agent_job(
    req: AgentJobRequest,
    request: Request,
    service: AgentOrchestrationService = Depends(get_agent_orchestration_service),
):
    """
    Optional backend-controlled orchestration endpoint.

    For the preferred hosted-agent orchestration pattern, Azure Function should call
    the hosted agent /invocations endpoint directly with incident_sys_id.

    This endpoint is retained for backward compatibility. It invokes the hosted
    agent in decision-only mode, then backend validates and executes.
    """
    return await service.process_job(
        incident_sys_id=req.incident_sys_id,
        job_id=req.job_id,
        correlation_id=req.correlation_id or getattr(request.state, "correlation_id", None),
        authenticated_user_upn=req.authenticated_user_upn,
    )


@router.get("/agent/context/{incident_sys_id}")
async def get_agent_context(
    incident_sys_id: str,
    request: Request,
    job_id: str | None = None,
    authenticated_user_upn: str | None = None,
    service: AgentOrchestrationService = Depends(get_agent_orchestration_service),
):
    """
    Hosted agent tool: getIncidentContext.

    Builds normalized incident, caller, identity, policy, and KB context.
    Pass ServiceNow sys_id here, not incident number.
    """
    return await service.build_context(
        incident_sys_id=incident_sys_id,
        job_id=job_id,
        correlation_id=getattr(request.state, "correlation_id", None),
        authenticated_user_upn=authenticated_user_upn,
    )


@router.get("/agent/context/by-number/{incident_number}")
async def get_agent_context_by_number(
    incident_number: str,
    request: Request,
    authenticated_user_upn: str | None = None,
    service: AgentOrchestrationService = Depends(get_agent_orchestration_service),
):
    """
    Hosted agent tool: getIncidentContextByNumber.

    Resolves INC number to sys_id and returns the same context shape.
    """
    incident = await service.sn.get_incident_by_number(incident_number)
    incident_sys_id = incident.get("sys_id")

    if not incident_sys_id:
        raise HTTPException(
            status_code=404,
            detail=f"Incident not found for number: {incident_number}",
        )

    return await service.build_context(
        incident_sys_id=incident_sys_id,
        job_id=None,
        correlation_id=getattr(request.state, "correlation_id", None),
        authenticated_user_upn=authenticated_user_upn,
    )


@router.post(
    "/agent/knowledge/options",
    response_model=AgentKnowledgeOptionsResponse,
)
async def get_knowledge_options(
    req: AgentKnowledgeOptionsRequest,
    request: Request,
    service: AgentOrchestrationService = Depends(get_agent_orchestration_service),
):
    """
    Hosted agent tool: getKnowledgeOptions / searchAndClassifyKB.

    Returns normalized KB choices with customer-safe/internal-only/unsafe signals.
    The agent uses these choices to decide customer comment vs support handoff.
    """
    context: dict[str, Any]

    if req.incidentContext:
        context = req.incidentContext
    elif req.incident_sys_id:
        context = await service.build_context(
            incident_sys_id=req.incident_sys_id,
            job_id=req.job_id,
            correlation_id=req.correlation_id or getattr(request.state, "correlation_id", None),
            authenticated_user_upn=req.authenticated_user_upn,
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide either incident_sys_id or incidentContext.",
        )

    incident = context.get("incident") or {}
    kb = context.get("kb") or {}

    return AgentKnowledgeOptionsResponse(
        query=kb.get("query") or "",
        candidates=kb.get("candidates") or [],
        incidentNumber=incident.get("number"),
        incidentSysId=incident.get("sysId"),
    )


@router.post("/agent/policy/validate", response_model=AgentPolicyValidateResponse)
async def validate_agent_decision_policy_legacy(
    req: AgentPolicyValidateRequest,
    service: AgentOrchestrationService = Depends(get_agent_orchestration_service),
):
    """
    Backward-compatible Hosted agent tool: validateAutomationDecision.
    """
    return await _validate_decision(req, service)


@router.post("/agent/actions/validate", response_model=AgentPolicyValidateResponse)
async def validate_agent_action(
    req: AgentPolicyValidateRequest,
    service: AgentOrchestrationService = Depends(get_agent_orchestration_service),
):
    """
    Hosted agent tool: validateAction.

    Validates the proposed AgentDecision with backend policy before execution.
    """
    return await _validate_decision(req, service)


@router.post("/agent/actions/execute", response_model=AgentProcessResult)
async def execute_agent_action(
    req: AgentActionExecuteRequest,
    request: Request,
    service: AgentOrchestrationService = Depends(get_agent_orchestration_service),
):
    """
    Hosted agent tool: executeAction / executeApprovedAutomationAction.

    The hosted agent must call validateAction first and pass the returned
    policyResult here. Backend still checks policyResult.allowed before taking
    action and writes audit/job records.
    """
    decision = AgentDecision.model_validate(req.agentDecision)
    policy = _policy_result_from_tool(req.policyResult)

    context = dict(req.incidentContext or {})
    incident = context.get("incident") or {}
    job_context = context.get("job") or {}

    incident_sys_id = incident.get("sysId") or incident.get("sys_id")

    if not incident_sys_id:
        raise HTTPException(
            status_code=400,
            detail="incidentContext.incident.sysId is required.",
        )

    correlation_id = (
        job_context.get("correlationId")
        or getattr(request.state, "correlation_id", None)
    )

    if "job" not in context or not isinstance(context["job"], dict):
        context["job"] = {}

    context["job"]["correlationId"] = correlation_id

    job_id = req.job_id or job_context.get("jobId")

    if not job_id:
        job = await service._ensure_job(
            incident_sys_id=incident_sys_id,
            job_id=None,
            correlation_id=correlation_id,
        )
        job_id = str(job.id)
        context["job"]["jobId"] = job_id
    else:
        context["job"]["jobId"] = str(job_id)

    await service.repo.update_job_intent(str(job_id), decision.intent)

    await service.repo.create_policy_decision(
        job_id=str(job_id),
        incident_sys_id=incident_sys_id,
        policy_name=policy.policy_name,
        passed=policy.allowed,
        reason=policy.reason,
    )

    await service.audit.write_event(
        str(job_id),
        incident_sys_id,
        "hosted_foundry_agent",
        "execute_action_request",
        decision.recommendedAction,
        "accepted" if policy.allowed else "policy_denied",
        correlation_id,
        policy_result=policy.model_dump(),
        details={"agent_decision": decision.model_dump()},
    )

    return await service.execute_decision(
        job_id=str(job_id),
        incident_context=context,
        decision=decision,
        policy_result=policy,
        authenticated_user_upn=req.authenticated_user_upn,
    )


async def _validate_decision(
    req: AgentPolicyValidateRequest,
    service: AgentOrchestrationService,
) -> AgentPolicyValidateResponse:
    decision = AgentDecision.model_validate(req.agentDecision)

    policy = await service.validate_decision_policy(
        incident_context=req.incidentContext,
        decision=decision,
        authenticated_user_upn=req.authenticated_user_upn,
    )

    return AgentPolicyValidateResponse(
        allowed=policy.allowed,
        reason=policy.reason,
        failedRules=policy.failed_rules,
        riskLevel=policy.risk_level,
    )


def _policy_result_from_tool(policy_result: dict[str, Any]) -> PolicyResult:
    data = dict(policy_result or {})

    if "failedRules" in data and "failed_rules" not in data:
        data["failed_rules"] = data.pop("failedRules")

    if "riskLevel" in data and "risk_level" not in data:
        data["risk_level"] = data.pop("riskLevel")

    if "recommendedGroup" in data and "recommended_group" not in data:
        data["recommended_group"] = data.pop("recommendedGroup")

    data.setdefault("allowed", False)
    data.setdefault("reason", "policy_result_missing_reason")
    data.setdefault("policy_name", "hosted_agent_policy_validation")
    data.setdefault("risk_level", "low")
    data.setdefault("failed_rules", [])

    return PolicyResult.model_validate(data)
