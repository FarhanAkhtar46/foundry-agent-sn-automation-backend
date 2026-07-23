from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


AgentIntent = Literal[
    "password_reset",
    "profile_update",
    "kb_customer_response",
    "kb_internal_work_note",
    "human_handoff",
    "no_action",
    "dl_creation",
    "dl_creation_confirmed",
    "dl_request_more_info",
]

RecommendedAction = Literal[
    "reset_password",
    "update_profile",
    "add_customer_kb_comment",
    "add_internal_work_note",
    "handoff_to_human",
    "no_action",
    "post_dl_approval_work_note",
    "create_distribution_list",
    "request_more_info",
]


class AgentDecision(BaseModel):
    incidentNumber: str = Field(..., min_length=1)
    incidentSysId: str = Field(..., min_length=1)
    intent: AgentIntent
    confidence: float = Field(..., ge=0.0, le=1.0)
    recommendedAction: RecommendedAction
    customerVisibleComment: str = ""
    internalWorkNote: str = ""
    shouldResolve: bool = False
    shouldMoveToAwaitingUser: bool = False
    requiresHumanHandoff: bool = False
    reason: str = Field(..., min_length=1)
    policySignals: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_consistency(self) -> "AgentDecision":
        if self.shouldResolve and self.shouldMoveToAwaitingUser:
            raise ValueError(
                "shouldResolve and shouldMoveToAwaitingUser cannot both be true"
            )

        expected_action_by_intent = {
            "password_reset": "reset_password",
            "profile_update": "update_profile",
            "kb_customer_response": "add_customer_kb_comment",
            "kb_internal_work_note": "add_internal_work_note",
            "human_handoff": "handoff_to_human",
            "no_action": "no_action",
            "dl_creation": "post_dl_approval_work_note",
            "dl_creation_confirmed": "create_distribution_list",
            "dl_request_more_info": "request_more_info",
        }

        expected_action = expected_action_by_intent[self.intent]

        if self.recommendedAction != expected_action:
            raise ValueError(
                f"recommendedAction must be {expected_action} when intent is {self.intent}"
            )

        if self.recommendedAction in {
            "reset_password",
            "update_profile",
            "add_customer_kb_comment",
            "create_distribution_list",
        } and not self.policySignals:
            raise ValueError(
                "policySignals cannot be empty when automation is recommended"
            )

        return self


class FoundryAgentInvocationResponse(BaseModel):
    success: bool
    decision: AgentDecision | None = None
    error: str | None = None
    details: Any | None = None


class AgentJobRequest(BaseModel):
    job_id: str | None = None
    incident_sys_id: str = Field(..., min_length=1)
    correlation_id: str | None = None
    authenticated_user_upn: str | None = None


class AgentProcessResult(BaseModel):
    status: str
    decision: str
    incident_sys_id: str
    incident_number: str | None = None
    job_id: str | None = None
    correlation_id: str
    reason: str | None = None
    customer_comment_added: bool = False
    internal_work_note_added: bool = False
    final_state: str | None = None
    agent_decision: dict[str, Any] | None = None
    policy_allowed: bool | None = None


class AgentPolicyValidateRequest(BaseModel):
    incidentContext: dict[str, Any]
    agentDecision: dict[str, Any]
    authenticated_user_upn: str | None = None


class AgentPolicyValidateResponse(BaseModel):
    allowed: bool
    reason: str
    failedRules: list[str] = Field(default_factory=list)
    riskLevel: str = "low"


class AgentActionExecuteRequest(BaseModel):
    """
    Request body used by Hosted Foundry Agent after policy validation.

    Field names intentionally match OpenAPI/agent JSON style.
    """

    incidentContext: dict[str, Any]
    agentDecision: dict[str, Any]
    policyResult: dict[str, Any]
    job_id: str | None = None
    authenticated_user_upn: str | None = None


class AgentKnowledgeOptionsRequest(BaseModel):
    """
    Generic KB options endpoint request.

    The hosted agent may send either:
    - incident_sys_id, so backend fetches latest ServiceNow context; or
    - incidentContext, so backend returns already-normalized KB candidates.
    """

    incident_sys_id: str | None = None
    incidentContext: dict[str, Any] | None = None
    job_id: str | None = None
    correlation_id: str | None = None
    authenticated_user_upn: str | None = None


class AgentKnowledgeOptionsResponse(BaseModel):
    query: str = ""
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    source: str = "backend_kb_classifier"
    incidentNumber: str | None = None
    incidentSysId: str | None = None
