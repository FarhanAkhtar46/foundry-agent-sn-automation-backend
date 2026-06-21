from fastapi import APIRouter, Depends, HTTPException, Request

from app.auth.request_auth import validate_api_key
from app.db.repository import Repository
from app.dependencies import get_incident_processor, get_repository, get_servicenow_client
from app.schemas.cowork import (
    AddInternalWorkNoteRequest,
    AnalyzeIncidentRequest,
    AnalyzeIncidentResponse,
    IncidentOnlyRequest,
    JobStatusResponse,
    KBClassifyRequest,
    KBSearchRequest,
    RunAutomationRequest,
    RunAutomationResponse,
)
from app.services.incident_processor import IncidentProcessor
from app.services.kb_classifier import KBClassifier
from app.services.kb_search_service import KBSearchService
from app.services.servicenow_client import ServiceNowClient

router = APIRouter(tags=["cowork-tools"], dependencies=[Depends(validate_api_key)])


@router.post("/incidents/analyze", response_model=AnalyzeIncidentResponse)
async def analyze_incident(req: AnalyzeIncidentRequest, request: Request, processor: IncidentProcessor = Depends(get_incident_processor)):
    return await processor.analyze_incident(req.incident_sys_id, req.authenticated_user_upn, request.state.correlation_id)


@router.post("/incidents/run-automation", response_model=RunAutomationResponse)
async def run_automation(req: RunAutomationRequest, request: Request, processor: IncidentProcessor = Depends(get_incident_processor)):
    return await processor.run_incident_automation(req.incident_sys_id, req.authenticated_user_upn, correlation_id=request.state.correlation_id)


@router.get("/incidents/{incident_sys_id}/job-status", response_model=JobStatusResponse)
async def job_status(incident_sys_id: str, repo: Repository = Depends(get_repository)):
    job = await repo.get_latest_job_by_incident(incident_sys_id)
    if not job:
        return JobStatusResponse(incident_sys_id=incident_sys_id)
    return JobStatusResponse(job_id=job.id, incident_sys_id=incident_sys_id, incident_number=job.incident_number, status=job.status, intent=job.intent, failure_reason=job.failure_reason, correlation_id=job.correlation_id)


@router.post("/kb/search")
async def search_kb(req: KBSearchRequest, sn: ServiceNowClient = Depends(get_servicenow_client)):
    service = KBSearchService(sn)
    if req.incident_sys_id:
        incident = await sn.get_incident(req.incident_sys_id)
        return {"articles": await service.search(incident, limit=req.limit)}
    if not req.query:
        raise HTTPException(status_code=400, detail="query_or_incident_sys_id_required")
    articles = await sn.search_kb(req.query, req.category, req.limit)
    return {"articles": service.rank_articles(articles, {"category": req.category}, req.query)}


@router.post("/kb/classify")
async def classify_kb(req: KBClassifyRequest):
    classifier = KBClassifier()
    return classifier.classify(req.article, score=float(req.article.get("score") or 0)).model_dump()


@router.post("/incidents/internal-work-note")
async def add_internal_work_note(req: AddInternalWorkNoteRequest, sn: ServiceNowClient = Depends(get_servicenow_client)):
    await sn.add_work_note(req.incident_sys_id, req.note)
    return {"status": "work_note_added", "incident_sys_id": req.incident_sys_id}


@router.post("/entra/password-reset")
async def password_reset(req: IncidentOnlyRequest, request: Request, processor: IncidentProcessor = Depends(get_incident_processor)):
    return await processor.run_incident_automation(req.incident_sys_id, req.authenticated_user_upn, correlation_id=request.state.correlation_id)


@router.post("/entra/profile-update")
async def profile_update(req: IncidentOnlyRequest, request: Request, processor: IncidentProcessor = Depends(get_incident_processor)):
    return await processor.run_incident_automation(req.incident_sys_id, req.authenticated_user_upn, correlation_id=request.state.correlation_id)
