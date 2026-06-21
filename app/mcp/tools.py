from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repository import Repository
from app.services.graph_client import GraphClient
from app.services.incident_processor import IncidentProcessor
from app.services.kb_classifier import KBClassifier
from app.services.kb_search_service import KBSearchService
from app.services.servicenow_client import ServiceNowClient


def tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "analyze_incident",
            "description": "Analyze a ServiceNow incident and return intent, policy result, and recommended action.",
            "inputSchema": {"type": "object", "properties": {"incident_sys_id": {"type": "string"}, "authenticated_user_upn": {"type": "string"}}, "required": ["incident_sys_id"]},
        },
        {
            "name": "run_incident_automation",
            "description": "Run backend-enforced safe automation for a ServiceNow incident.",
            "inputSchema": {"type": "object", "properties": {"incident_sys_id": {"type": "string"}, "authenticated_user_upn": {"type": "string"}}, "required": ["incident_sys_id"]},
        },
        {
            "name": "get_automation_job_status",
            "description": "Get latest automation job status for an incident.",
            "inputSchema": {"type": "object", "properties": {"incident_sys_id": {"type": "string"}}, "required": ["incident_sys_id"]},
        },
        {
            "name": "search_kb_articles",
            "description": "Search ServiceNow KB for an incident or query.",
            "inputSchema": {"type": "object", "properties": {"incident_sys_id": {"type": "string"}, "query": {"type": "string"}, "limit": {"type": "integer"}}},
        },
        {
            "name": "classify_kb_article",
            "description": "Classify a KB article as customer_safe, internal_only, unsafe, or unclear.",
            "inputSchema": {"type": "object", "properties": {"article": {"type": "object"}}, "required": ["article"]},
        },
    ]


async def call_tool(name: str, arguments: dict[str, Any], session: AsyncSession) -> dict[str, Any]:
    repo = Repository(session)
    sn = ServiceNowClient()
    graph = GraphClient()
    processor = IncidentProcessor(repo, sn, graph)
    if name == "analyze_incident":
        return await processor.analyze_incident(arguments["incident_sys_id"], arguments.get("authenticated_user_upn"))
    if name == "run_incident_automation":
        return await processor.run_incident_automation(arguments["incident_sys_id"], arguments.get("authenticated_user_upn"))
    if name == "get_automation_job_status":
        job = await repo.get_latest_job_by_incident(arguments["incident_sys_id"])
        return {"incident_sys_id": arguments["incident_sys_id"], "job_id": getattr(job, "id", None), "status": getattr(job, "status", None), "failure_reason": getattr(job, "failure_reason", None)}
    if name == "search_kb_articles":
        service = KBSearchService(sn)
        if arguments.get("incident_sys_id"):
            incident = await sn.get_incident(arguments["incident_sys_id"])
            return {"articles": await service.search(incident, limit=int(arguments.get("limit") or 5))}
        articles = await sn.search_kb(arguments.get("query") or "", limit=int(arguments.get("limit") or 5))
        return {"articles": service.rank_articles(articles, {}, arguments.get("query") or "")}
    if name == "classify_kb_article":
        article = arguments["article"]
        return KBClassifier().classify(article, score=float(article.get("score") or 0)).model_dump()
    raise ValueError(f"Unknown MCP tool: {name}")
