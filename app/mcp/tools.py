from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repository import Repository
from app.services.catalog_task_context_builder import CatalogTaskContextBuilder
from app.services.dl_agent_orchestration_service import DLAgentOrchestrationService
from app.services.dl_policy_validator import DLPolicyValidator
from app.services.foundry_agent_client import FoundryAgentClient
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
        {
            "name": "analyze_catalog_task",
            "description": "Analyze a ServiceNow DL creation catalog task and return policy precheck (no side effects).",
            "inputSchema": {"type": "object", "properties": {"task_sys_id": {"type": "string"}}, "required": ["task_sys_id"]},
        },
        {
            "name": "run_dl_creation_automation",
            "description": "Drive the DL creation automation round trip (propose approval work note) for a catalog task.",
            "inputSchema": {"type": "object", "properties": {"task_sys_id": {"type": "string"}}, "required": ["task_sys_id"]},
        },
        {
            "name": "get_dl_automation_job_status",
            "description": "Get latest DL creation automation job status for a catalog task.",
            "inputSchema": {"type": "object", "properties": {"task_sys_id": {"type": "string"}}, "required": ["task_sys_id"]},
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
    if name == "analyze_catalog_task":
        task_sys_id = arguments["task_sys_id"]
        context = await CatalogTaskContextBuilder(sn).build(
            task_sys_id=task_sys_id,
            job_id=None,
            correlation_id=None,
        )
        policy = DLPolicyValidator().precheck_webhook_payload(context.get("dlRequest") or {})
        return {
            "task_sys_id": task_sys_id,
            "policy_allowed": policy.allowed,
            "reason": policy.reason,
            "dl_request": context.get("dlRequest"),
        }
    if name == "run_dl_creation_automation":
        dl_service = DLAgentOrchestrationService(repo, sn, FoundryAgentClient())
        result = await dl_service.process_job(task_sys_id=arguments["task_sys_id"])
        return result.model_dump()
    if name == "get_dl_automation_job_status":
        job = await repo.get_latest_job_by_incident(arguments["task_sys_id"])
        return {"task_sys_id": arguments["task_sys_id"], "job_id": getattr(job, "id", None), "status": getattr(job, "status", None), "failure_reason": getattr(job, "failure_reason", None)}
    raise ValueError(f"Unknown MCP tool: {name}")
