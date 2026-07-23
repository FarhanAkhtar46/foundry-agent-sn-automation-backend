from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.auth.request_auth import validate_api_key
from app.dependencies import get_dl_agent_orchestration_service
from app.schemas.foundry_agent import (
    AgentActionExecuteRequest,
    AgentDecision,
    AgentPolicyValidateRequest,
    AgentPolicyValidateResponse,
    AgentProcessResult,
)
from app.services.dl_agent_orchestration_service import DLAgentOrchestrationService
from app.services.policy_engine import PolicyResult

router = APIRouter(
    tags=["azure-foundry-agent-dl-tools"],
    dependencies=[Depends(validate_api_key)],
)


@router.get("/agent/dl/context/{task_sys_id}")
async def get_dl_catalog_task_context(
    task_sys_id: str,
    request: Request,
    job_id: str | None = None,
    service: DLAgentOrchestrationService = Depends(get_dl_agent_orchestration_service),
):
    """
    Hosted agent tool: getCatalogTaskContext.

    Builds normalized catalog task + DL request context. Pass sc_task sys_id.
    """
    return await service.build_context(
        task_sys_id=task_sys_id,
        job_id=job_id,
        correlation_id=getattr(request.state, "correlation_id", None),
    )


@router.post("/agent/dl/actions/validate", response_model=AgentPolicyValidateResponse)
async def validate_dl_action(
    req: AgentPolicyValidateRequest,
    service: DLAgentOrchestrationService = Depends(get_dl_agent_orchestration_service),
):
    """
    Hosted agent tool: validateDLAction.

    Field names reuse incidentContext/agentDecision for hosted-agent tool-schema
    consistency; incidentContext here actually carries the DL/catalog-task context.
    """
    decision = AgentDecision.model_validate(req.agentDecision)
    dl_context = req.incidentContext
    approval_confirmed = bool(dl_context.get("approvalConfirmed"))

    policy = await service.validate_decision_policy(
        dl_context=dl_context,
        decision=decision,
        approval_confirmed=approval_confirmed,
    )

    return AgentPolicyValidateResponse(
        allowed=policy.allowed,
        reason=policy.reason,
        failedRules=policy.failed_rules,
        riskLevel=policy.risk_level,
    )


@router.post("/agent/dl/actions/execute", response_model=AgentProcessResult)
async def execute_dl_action(
    req: AgentActionExecuteRequest,
    service: DLAgentOrchestrationService = Depends(get_dl_agent_orchestration_service),
):
    """
    Hosted agent tool: executeDLAction.

    The hosted agent must call validateDLAction first and pass the returned
    policyResult here.
    """
    decision = AgentDecision.model_validate(req.agentDecision)

    data = dict(req.policyResult or {})
    if "failedRules" in data and "failed_rules" not in data:
        data["failed_rules"] = data.pop("failedRules")
    if "riskLevel" in data and "risk_level" not in data:
        data["risk_level"] = data.pop("riskLevel")
    data.setdefault("allowed", False)
    data.setdefault("reason", "policy_result_missing_reason")
    data.setdefault("policy_name", "dl_policy_validation")
    data.setdefault("risk_level", "low")
    data.setdefault("failed_rules", [])

    policy_result = PolicyResult.model_validate(data)

    dl_context = req.incidentContext
    job_context = dl_context.get("job") or {}
    job_id = req.job_id or job_context.get("jobId")

    return await service.execute_decision(
        job_id=str(job_id),
        dl_context=dl_context,
        decision=decision,
        policy_result=policy_result,
    )
