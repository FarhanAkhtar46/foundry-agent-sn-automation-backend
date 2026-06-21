from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.database import get_session
from app.mcp.tools import call_tool, tool_definitions
from app.schemas.mcp import JsonRpcRequest

router = APIRouter(tags=["mcp"])


def _success(request_id: str | int | None, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: str | int | None, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


@router.post("/mcp")
async def mcp_endpoint(request: JsonRpcRequest, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    if not settings.MCP_ENABLED:
        return _error(request.id, -32000, "MCP disabled")
    if request.method == "initialize":
        return _success(
            request.id,
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "servicenow-cowork-mcp", "version": "1.0.0"},
            },
        )
    if request.method == "notifications/initialized":
        return _success(request.id, {})
    if request.method == "tools/list":
        return _success(request.id, {"tools": tool_definitions()})
    if request.method == "tools/call":
        params = request.params or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            result = await call_tool(name, arguments, session)
            return _success(request.id, {"content": [{"type": "text", "text": str(result)}], "structuredContent": result})
        except Exception as exc:
            return _error(request.id, -32001, str(exc))
    return _error(request.id, -32601, f"Unsupported MCP method: {request.method}")
