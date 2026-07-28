import pytest

from app.dependencies import get_servicenow_client
from app.main import app


def _payload(sys_id: str = "task-1", number: str = "SCTASK0000001") -> dict:
    return {
        "event_type": "dl_catalog_task_created",
        "source": "servicenow",
        "table": "sc_task",
        "task": {
            "sys_id": sys_id,
            "number": number,
            "state": "Open",
            "short_description": "Create distribution list",
            "assignment_group": "service-desk",
            "assigned_to": "",
        },
        "ritm": {
            "sys_id": "ritm-1",
            "number": "RITM0000001",
            "request_number": "REQ0000001",
            "catalog_item": "Distribution List",
            "stage": "fulfillment",
            "state": "Work in Progress",
            "requested_for": "Jane Doe",
            "opened_by": "Jane Doe",
        },
        "dl_request": {
            "distribution_list_display_name": "IT-Support-DL",
            "preferred_email_alias": "it-support-dl",
            "department_business_unit": "IT",
            "business_purpose_justification": "Team alias",
            "requestor_contact_number": "555-1234",
            "requested_for": "jane@example.com",
            "primary_owner": "jane@example.com",
            "additional_owners": "",
            "initial_members": "a@example.com, b@example.com",
            "allow_external_senders": "false",
        },
        "automation": {
            "automation_type": "dl_creation",
            "approval_mode": "work_notes",
            "expected_next_step": "foundry_agent_prepare_dl_work_note_for_human_approval",
        },
        "correlation_id": "corr-1",
        "created_at": "2026-01-01 00:00:00",
    }


@pytest.mark.asyncio
async def test_catalog_webhook_rejects_invalid_key(async_client):
    r = await async_client.post(
        "/api/servicenow/webhook/catalog-tasks",
        json=_payload(),
        headers={"x-api-key": "bad"},
    )
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_catalog_webhook_ignores_non_dl_creation(async_client):
    payload = _payload(sys_id="task-2", number="SCTASK0000002")
    payload["automation"]["automation_type"] = "something_else"
    r = await async_client.post(
        "/api/servicenow/webhook/catalog-tasks",
        json=payload,
        headers={"x-api-key": "local-test-key"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"


@pytest.mark.asyncio
async def test_catalog_webhook_creates_and_dedupes_job(async_client):
    payload = _payload(sys_id="task-3", number="SCTASK0000003")

    r1 = await async_client.post(
        "/api/servicenow/webhook/catalog-tasks",
        json=payload,
        headers={"x-api-key": "local-test-key"},
    )
    assert r1.status_code == 200
    assert r1.json()["status"] in {"queued", "queued_local"}
    assert r1.json()["job_id"]

    r2 = await async_client.post(
        "/api/servicenow/webhook/catalog-tasks",
        json=payload,
        headers={"x-api-key": "local-test-key"},
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "duplicate"


@pytest.mark.asyncio
async def test_catalog_webhook_resolves_display_name_owner_to_email(async_client):
    class FakeSNUserLookup:
        async def find_user_email_by_name(self, display_name):
            if display_name == "Farhan Akhtar":
                return "farhan.akhtar@example.com"
            return None

    app.dependency_overrides[get_servicenow_client] = lambda: FakeSNUserLookup()
    try:
        payload = _payload(sys_id="task-4", number="SCTASK0000004")
        payload["dl_request"]["primary_owner"] = "Farhan Akhtar"
        payload["dl_request"]["initial_members"] = "Unknown Person, a@example.com"

        r = await async_client.post(
            "/api/servicenow/webhook/catalog-tasks",
            json=payload,
            headers={"x-api-key": "local-test-key"},
        )
        assert r.status_code == 200
        assert r.json()["status"] in {"queued", "queued_local"}
    finally:
        del app.dependency_overrides[get_servicenow_client]
