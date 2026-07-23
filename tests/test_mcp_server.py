import pytest


@pytest.mark.asyncio
async def test_mcp_initialize(async_client):
    r = await async_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r.status_code == 200
    assert r.json()["result"]["serverInfo"]["name"] == "servicenow-cowork-mcp"


@pytest.mark.asyncio
async def test_mcp_tools_list(async_client):
    r = await async_client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert r.status_code == 200
    names = [t["name"] for t in r.json()["result"]["tools"]]
    assert "analyze_incident" in names
    assert "run_incident_automation" in names
    assert "analyze_catalog_task" in names
    assert "run_dl_creation_automation" in names
    assert "get_dl_automation_job_status" in names
