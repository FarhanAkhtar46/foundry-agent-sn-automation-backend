from typing import Any

from pydantic import BaseModel, Field


class AnalyzeIncidentRequest(BaseModel):
    incident_sys_id: str
    authenticated_user_upn: str | None = None


class AnalyzeIncidentResponse(BaseModel):
    incident_sys_id: str
    incident_number: str | None = None
    detected_intent: str
    confidence: float
    policy_allowed: bool
    recommended_action: str
    reason: str
    correlation_id: str


class RunAutomationRequest(BaseModel):
    incident_sys_id: str
    authenticated_user_upn: str | None = None


class RunAutomationResponse(BaseModel):
    incident_sys_id: str
    incident_number: str | None = None
    job_id: str | None = None
    status: str
    decision: str | None = None
    customer_comment_added: bool = False
    internal_work_note_added: bool = False
    final_state: str | None = None
    correlation_id: str
    reason: str | None = None


class JobStatusResponse(BaseModel):
    job_id: str | None = None
    incident_sys_id: str
    incident_number: str | None = None
    status: str | None = None
    intent: str | None = None
    failure_reason: str | None = None
    correlation_id: str | None = None


class KBSearchRequest(BaseModel):
    incident_sys_id: str | None = None
    query: str | None = None
    category: str | None = None
    limit: int = Field(default=5, ge=1, le=20)


class KBClassifyRequest(BaseModel):
    article: dict[str, Any]


class AddInternalWorkNoteRequest(BaseModel):
    incident_sys_id: str
    note: str


class IncidentOnlyRequest(BaseModel):
    incident_sys_id: str
    authenticated_user_upn: str | None = None
