import pytest


@pytest.mark.asyncio
async def test_health(async_client):
    r = await async_client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_ready(async_client):
    r = await async_client.get("/health/ready")
    assert r.status_code == 200
    assert r.json()["status"] == "ready"
