from __future__ import annotations

from typing import Any

from app.schemas.catalog import DLRequestInfo, ParsedDLRequest, parse_dl_request


class CatalogTaskContextBuilder:
    """
    Builds the normalized context the hosted Foundry agent receives for the DL
    creation catalog automation path. Mirrors AgentContextBuilder's shape
    (job/incident/policy sections) but is catalog-task-shaped rather than
    incident-shaped.
    """

    def __init__(self, servicenow_client) -> None:
        self.sn = servicenow_client

    async def build(
        self,
        *,
        task_sys_id: str,
        job_id: str | None,
        correlation_id: str | None,
        dl_request_override: dict[str, Any] | None = None,
        approval_confirmed: bool = False,
    ) -> dict[str, Any]:
        task = await self.sn.get_catalog_task(task_sys_id)

        if dl_request_override is not None:
            # dl_request_override is already ParsedDLRequest-shaped (display_name,
            # mail_nickname, owners, members, ...) - the same shape stored on the
            # job at webhook time and used everywhere downstream (agent payload,
            # Runbook trigger, policy validator). It is NOT the raw ServiceNow
            # DLRequestInfo webhook shape, so it must not be round-tripped through
            # DLRequestInfo/parse_dl_request - their field names don't match and
            # doing so silently produces an empty dlRequest.
            parsed = ParsedDLRequest.model_validate(dl_request_override)
        else:
            parsed = parse_dl_request(DLRequestInfo())

        return {
            "job": {
                "jobId": job_id,
                "correlationId": correlation_id,
            },
            "catalogTask": {
                "sysId": task.get("sys_id") or task_sys_id,
                "number": task.get("number"),
                "state": task.get("state"),
                "shortDescription": task.get("short_description"),
                "assignmentGroup": task.get("assignment_group"),
                "assignedTo": task.get("assigned_to"),
            },
            "dlRequest": parsed.model_dump(),
            "approvalConfirmed": approval_confirmed,
        }
