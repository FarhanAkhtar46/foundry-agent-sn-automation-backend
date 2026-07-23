import pytest

from app.dependencies import get_servicenow_client
from app.main import app


class FakeServiceNowClient:
    def __init__(self):
        self.work_notes = []
        self.comments = []
        self.closed = []

    async def add_catalog_task_work_note(self, task_sys_id, note):
        self.work_notes.append((task_sys_id, note))
        return {"ok": True}

    async def add_catalog_task_comment(self, task_sys_id, comment):
        self.comments.append((task_sys_id, comment))
        return {"ok": True}

    async def close_catalog_task(self, task_sys_id, state, close_notes):
        self.closed.append((task_sys_id, state, close_notes))
        return {"ok": True}


@pytest.fixture
def fake_sn():
    fake = FakeServiceNowClient()
    app.dependency_overrides[get_servicenow_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_servicenow_client, None)


@pytest.mark.asyncio
async def test_callback_rejects_invalid_key(async_client, fake_sn):
    r = await async_client.post(
        "/api/automation/dl-callback",
        json={"job_id": "job-1", "task_sys_id": "task-1", "correlation_id": "corr-1", "status": "success"},
        headers={"x-api-key": "bad"},
    )
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_callback_success_closes_task(async_client, fake_sn):
    r = await async_client.post(
        "/api/automation/dl-callback",
        json={
            "job_id": "job-1",
            "task_sys_id": "task-1",
            "correlation_id": "corr-1",
            "status": "success",
            "group_smtp_address": "it-support-dl@example.com",
        },
        headers={"x-api-key": "local-test-runbook-key"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "completed"
    assert len(fake_sn.closed) == 1


@pytest.mark.asyncio
async def test_callback_failure_does_not_close_task(async_client, fake_sn):
    r = await async_client.post(
        "/api/automation/dl-callback",
        json={
            "job_id": "job-1",
            "task_sys_id": "task-1",
            "correlation_id": "corr-1",
            "status": "failed",
            "error": "Exchange Online timeout",
        },
        headers={"x-api-key": "local-test-runbook-key"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    assert len(fake_sn.closed) == 0
