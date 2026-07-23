from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_session
from app.db.repository import Repository
from app.services.agent_orchestration_service import AgentOrchestrationService
from app.services.automation_runbook_client import AutomationRunbookClient
from app.services.dl_agent_orchestration_service import DLAgentOrchestrationService
from app.services.foundry_agent_client import FoundryAgentClient
from app.services.graph_client import GraphClient
from app.services.incident_processor import IncidentProcessor
from app.services.service_bus_client import ServiceBusClient
from app.services.servicenow_client import ServiceNowClient


def get_servicenow_client() -> ServiceNowClient:
    return ServiceNowClient()


def get_graph_client() -> GraphClient:
    return GraphClient()


def get_service_bus_client() -> ServiceBusClient:
    return ServiceBusClient()


def get_foundry_agent_client() -> FoundryAgentClient:
    return FoundryAgentClient()


def get_automation_runbook_client() -> AutomationRunbookClient:
    return AutomationRunbookClient()


async def get_repository(
    session: AsyncSession = Depends(get_session),
) -> Repository:
    return Repository(session)


def get_incident_processor(
    repo: Repository = Depends(get_repository),
    sn: ServiceNowClient = Depends(get_servicenow_client),
    graph: GraphClient = Depends(get_graph_client),
) -> IncidentProcessor:
    return IncidentProcessor(repo, sn, graph)


def get_agent_orchestration_service(
    repo: Repository = Depends(get_repository),
    sn: ServiceNowClient = Depends(get_servicenow_client),
    graph: GraphClient = Depends(get_graph_client),
    foundry_agent: FoundryAgentClient = Depends(get_foundry_agent_client),
) -> AgentOrchestrationService:
    return AgentOrchestrationService(
        repo=repo,
        servicenow_client=sn,
        graph_client=graph,
        foundry_agent_client=foundry_agent,
    )


def get_dl_agent_orchestration_service(
    repo: Repository = Depends(get_repository),
    sn: ServiceNowClient = Depends(get_servicenow_client),
    foundry_agent: FoundryAgentClient = Depends(get_foundry_agent_client),
    runbook: AutomationRunbookClient = Depends(get_automation_runbook_client),
) -> DLAgentOrchestrationService:
    return DLAgentOrchestrationService(
        repo=repo,
        servicenow_client=sn,
        foundry_agent_client=foundry_agent,
        automation_runbook_client=runbook,
    )