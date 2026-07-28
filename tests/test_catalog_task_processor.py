import types

import pytest

from app.schemas.foundry_agent import AgentProcessResult
from app.services.catalog_task_processor import CatalogTaskProcessor


class FakeJob:
    def __init__(self, job_id="job-1", status="awaiting_approval", dl_request_json=None):
        self.id = job_id
        self.status = status
        self.correlation_id = "corr-1"
        self.dl_request_json = dl_request_json


class FakeRepo:
    def __init__(self, job):
        self.job = job
        self.audit_events = []

    async def get_job(self, job_id):
        return self.job if job_id == self.job.id else None

    async def get_latest_job_by_incident(self, task_sys_id):
        return self.job

    async def update_job_status(self, job_id, status, failure_reason=None):
        self.job.status = status

    async def create_audit_event(self, **kwargs):
        self.audit_events.append(kwargs)
        return types.SimpleNamespace(**kwargs)


class FakeServiceNowClient:
    def __init__(self):
        self.work_notes = []

    async def add_catalog_task_work_note(self, task_sys_id, note):
        self.work_notes.append((task_sys_id, note))
        return {"ok": True}


@pytest.mark.asyncio
async def test_approval_comment_transitions_job_to_approved():
    job = FakeJob()
    repo = FakeRepo(job)
    processor = CatalogTaskProcessor(repo=repo, servicenow_client=FakeServiceNowClient())

    result = await processor.process_approval_comment(
        task_sys_id="task-1",
        latest_comment="Looks good, approve",
        correlation_id="corr-1",
        job_id="job-1",
    )

    assert job.status == "approved"
    assert result["status"] == "approved"


@pytest.mark.asyncio
async def test_rejection_comment_cancels_job():
    job = FakeJob()
    repo = FakeRepo(job)
    sn = FakeServiceNowClient()
    processor = CatalogTaskProcessor(repo=repo, servicenow_client=sn)

    result = await processor.process_approval_comment(
        task_sys_id="task-1",
        latest_comment="Please reject this request",
        correlation_id="corr-1",
        job_id="job-1",
    )

    assert job.status == "cancelled"
    assert result["status"] == "cancelled"
    assert len(sn.work_notes) == 1


@pytest.mark.asyncio
async def test_unrelated_comment_is_ignored():
    job = FakeJob()
    repo = FakeRepo(job)
    processor = CatalogTaskProcessor(repo=repo, servicenow_client=FakeServiceNowClient())

    result = await processor.process_approval_comment(
        task_sys_id="task-1",
        latest_comment="What is the status of this?",
        correlation_id="corr-1",
        job_id="job-1",
    )

    assert job.status == "awaiting_approval"
    assert result["decision"] == "comment_not_approval_related"


class FakeDLAgentOrchestrationService:
    """
    Mirrors DLAgentOrchestrationService.process_job's real return type
    (AgentProcessResult, a pydantic model) - not a plain dict. The route
    handler and process_approval_comment both declare a dict[str, Any] return
    type, so FastAPI's implicit response validation rejects a raw model
    instance; a test that stubs this with a plain dict would miss that bug.
    """

    async def process_job(self, **kwargs):
        return AgentProcessResult(
            status="dl_creation_in_progress",
            decision="create_distribution_list",
            incident_sys_id=kwargs["task_sys_id"],
            job_id=kwargs["job_id"],
            correlation_id=kwargs["correlation_id"],
            reason="Human approval was confirmed; proceeding with DL creation.",
            internal_work_note_added=True,
            policy_allowed=True,
        )


@pytest.mark.asyncio
async def test_approval_comment_returns_plain_dict_when_agent_service_provided():
    job = FakeJob()
    repo = FakeRepo(job)
    processor = CatalogTaskProcessor(repo=repo, servicenow_client=FakeServiceNowClient())

    result = await processor.process_approval_comment(
        task_sys_id="task-1",
        latest_comment="approve",
        correlation_id="corr-1",
        job_id="job-1",
        dl_agent_orchestration_service=FakeDLAgentOrchestrationService(),
    )

    assert type(result) is dict
    assert result["decision"] == "create_distribution_list"


@pytest.mark.asyncio
async def test_comment_ignored_when_job_not_awaiting_approval():
    job = FakeJob(status="completed")
    repo = FakeRepo(job)
    processor = CatalogTaskProcessor(repo=repo, servicenow_client=FakeServiceNowClient())

    result = await processor.process_approval_comment(
        task_sys_id="task-1",
        latest_comment="approve",
        correlation_id="corr-1",
        job_id="job-1",
    )

    assert result["decision"] == "not_awaiting_approval"
