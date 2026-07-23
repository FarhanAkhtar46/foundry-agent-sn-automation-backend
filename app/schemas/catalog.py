from __future__ import annotations

import re

from pydantic import BaseModel, Field


class CatalogTaskInfo(BaseModel):
    sys_id: str = Field(..., min_length=1)
    number: str | None = None
    state: str | None = None
    short_description: str | None = None
    assignment_group: str | None = None
    assigned_to: str | None = None


class RitmInfo(BaseModel):
    sys_id: str | None = None
    number: str | None = None
    request_number: str | None = None
    catalog_item: str | None = None
    stage: str | None = None
    state: str | None = None
    requested_for: str | None = None
    opened_by: str | None = None


class DLRequestInfo(BaseModel):
    distribution_list_display_name: str | None = None
    preferred_email_alias: str | None = None
    department_business_unit: str | None = None
    business_purpose_justification: str | None = None
    requestor_contact_number: str | None = None
    requested_for: str | None = None
    primary_owner: str | None = None
    additional_owners: str | None = None
    initial_members: str | None = None
    allow_external_senders: str | None = None


class AutomationInfo(BaseModel):
    automation_type: str | None = None
    approval_mode: str | None = None
    expected_next_step: str | None = None


class ServiceNowCatalogTaskWebhook(BaseModel):
    event_type: str | None = None
    source: str | None = None
    table: str | None = None
    task: CatalogTaskInfo
    ritm: RitmInfo = Field(default_factory=RitmInfo)
    dl_request: DLRequestInfo = Field(default_factory=DLRequestInfo)
    automation: AutomationInfo = Field(default_factory=AutomationInfo)
    correlation_id: str | None = None
    created_at: str | None = None


class CatalogTaskWebhookResponse(BaseModel):
    status: str
    reason: str | None = None
    job_id: str | None = None
    task_sys_id: str | None = None
    correlation_id: str


class CatalogTaskCommentWebhookPayload(BaseModel):
    sys_id: str = Field(..., description="ServiceNow sc_task sys_id")
    number: str | None = None
    latest_comment: str = Field(..., description="Latest work note or comment on the task")
    commenter_display: str | None = None
    source: str | None = "servicenow_catalog_comment_business_rule"

    foundry_job_id: str | None = None
    foundry_correlation_id: str | None = None


class ParsedDLRequest(BaseModel):
    display_name: str = ""
    mail_nickname: str = ""
    department: str = ""
    justification: str = ""
    contact_number: str = ""
    requested_for: str = ""
    owners: list[str] = Field(default_factory=list)
    members: list[str] = Field(default_factory=list)
    allow_external_senders: bool = False


_TRUTHY_VALUES = {"true", "1", "yes", "y"}
_SPLIT_PATTERN = re.compile(r"[,;]")


def _split_names(value: str | None) -> list[str]:
    if not value:
        return []
    parts = [p.strip() for p in _SPLIT_PATTERN.split(value) if p.strip()]
    deduped: list[str] = []
    for part in parts:
        if part.lower() not in {d.lower() for d in deduped}:
            deduped.append(part)
    return deduped


def parse_dl_request(dl_request: DLRequestInfo) -> ParsedDLRequest:
    owners = _split_names(dl_request.primary_owner) + [
        o
        for o in _split_names(dl_request.additional_owners)
        if o.lower() not in {p.lower() for p in _split_names(dl_request.primary_owner)}
    ]

    return ParsedDLRequest(
        display_name=(dl_request.distribution_list_display_name or "").strip(),
        mail_nickname=(dl_request.preferred_email_alias or "").strip(),
        department=(dl_request.department_business_unit or "").strip(),
        justification=(dl_request.business_purpose_justification or "").strip(),
        contact_number=(dl_request.requestor_contact_number or "").strip(),
        requested_for=(dl_request.requested_for or "").strip(),
        owners=owners,
        members=_split_names(dl_request.initial_members),
        allow_external_senders=str(dl_request.allow_external_senders or "").strip().lower() in _TRUTHY_VALUES,
    )
