from pydantic import BaseModel, Field


class ServiceNowIncidentWebhook(BaseModel):
    sys_id: str = Field(..., min_length=1)
    number: str | None = None
    state: str | None = None
    category: str | None = None
    subcategory: str | None = None
    assignment_group: str | None = None
    caller_id: str | None = None
    caller_display: str | None = None
    priority: str | int | None = None
    short_description: str | None = None
    description: str | None = None
    source: str | None = None
    created_on: str | None = None
    u_authenticated_user_upn: str | None = None


class WebhookResponse(BaseModel):
    status: str
    reason: str | None = None
    job_id: str | None = None
    incident_sys_id: str | None = None
    correlation_id: str
