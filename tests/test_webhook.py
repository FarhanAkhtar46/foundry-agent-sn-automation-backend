import pytest


@pytest.mark.asyncio
async def test_webhook_rejects_invalid_key(async_client):
    r = await async_client.post("/api/servicenow/webhook/incidents", json={"sys_id": "1", "state": "New"}, headers={"x-api-key": "bad"})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_webhook_ignores_non_new(async_client):
    r = await async_client.post("/api/servicenow/webhook/incidents", json={"sys_id": "2", "state": "Closed"}, headers={"x-api-key": "local-test-key"})
    assert r.status_code == 200
    assert r.json()["status"] == "ignored"


@pytest.mark.asyncio
async def test_webhook_creates_and_dedupes_job(async_client):
    payload = {"sys_id": "3", "number": "INC3", "state": "New", "category": "access", "priority": "3"}
    r1 = await async_client.post("/api/servicenow/webhook/incidents", json=payload, headers={"x-api-key": "local-test-key"})
    assert r1.status_code == 200
    assert r1.json()["status"] in {"queued", "queued_local"}
    r2 = await async_client.post("/api/servicenow/webhook/incidents", json=payload, headers={"x-api-key": "local-test-key"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "duplicate"
