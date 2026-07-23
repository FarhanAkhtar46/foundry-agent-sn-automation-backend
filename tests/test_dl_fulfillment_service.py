import types

import pytest

from app.services.audit_service import AuditService
from app.services.dl_fulfillment_service import DLFulfillmentService


class FakeRepo:
    def __init__(self):
        self.job_status = None
        self.failure_reason = None
        self.policy_decisions = []
        self.audit_events = []

    async def update_job_status(self, job_id, status, failure_reason=None):
        self.job_status = status
        self.failure_reason = failure_reason

    async def create_policy_decision(self, **kwargs):
        self.policy_decisions.append(kwargs)
        return types.SimpleNamespace(**kwargs)

    async def create_audit_event(self, **kwargs):
        self.audit_events.append(kwargs)
        return types.SimpleNamespace(**kwargs)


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


class FakeRunbookClient:
    def __init__(self, should_fail=False):
        self.should_fail = should_fail
        self.calls = []

    async def trigger_create_distribution_list(self, **kwargs):
        self.calls.append(kwargs)
        if self.should_fail:
            raise RuntimeError("runbook trigger failed")
        return {"status": "accepted"}


def _dl_request(**overrides):
    base = {
        "display_name": "IT-Support-DL",
        "mail_nickname": "it-support-dl",
        "owners": ["jane@example.com"],
        "members": ["a@example.com"],
        "allow_external_senders": False,
        "justification": "Team alias",
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_initiate_dl_creation_triggers_runbook_and_marks_in_progress():
    repo = FakeRepo()
    sn = FakeServiceNowClient()
    runbook = FakeRunbookClient()
    service = DLFulfillmentService(sn, runbook, repo, AuditService(repo))

    result = await service.initiate_dl_creation("job-1", "task-1", _dl_request(), "corr-1")

    assert result["status"] == "dl_creation_in_progress"
    assert repo.job_status == "dl_creation_in_progress"
    assert len(runbook.calls) == 1
    assert len(sn.work_notes) == 1


@pytest.mark.asyncio
async def test_initiate_dl_creation_denies_blocked_name():
    repo = FakeRepo()
    sn = FakeServiceNowClient()
    runbook = FakeRunbookClient()
    service = DLFulfillmentService(sn, runbook, repo, AuditService(repo))

    result = await service.initiate_dl_creation(
        "job-1", "task-1", _dl_request(display_name="All-Staff"), "corr-1"
    )

    assert result["status"] == "escalated"
    assert repo.job_status == "escalated"
    assert len(runbook.calls) == 0


@pytest.mark.asyncio
async def test_initiate_dl_creation_handles_runbook_failure():
    repo = FakeRepo()
    sn = FakeServiceNowClient()
    runbook = FakeRunbookClient(should_fail=True)
    service = DLFulfillmentService(sn, runbook, repo, AuditService(repo))

    result = await service.initiate_dl_creation("job-1", "task-1", _dl_request(), "corr-1")

    assert result["status"] == "failed"
    assert repo.job_status == "failed"


@pytest.mark.asyncio
async def test_finalize_dl_creation_success_closes_task():
    repo = FakeRepo()
    sn = FakeServiceNowClient()
    service = DLFulfillmentService(sn, FakeRunbookClient(), repo, AuditService(repo))

    result = await service.finalize_dl_creation(
        job_id="job-1",
        task_sys_id="task-1",
        correlation_id="corr-1",
        status="success",
        group_smtp_address="it-support-dl@example.com",
    )

    assert result["status"] == "completed"
    assert repo.job_status == "completed"
    assert len(sn.closed) == 1
    assert len(sn.comments) == 1


@pytest.mark.asyncio
async def test_finalize_dl_creation_failure_marks_job_failed():
    repo = FakeRepo()
    sn = FakeServiceNowClient()
    service = DLFulfillmentService(sn, FakeRunbookClient(), repo, AuditService(repo))

    result = await service.finalize_dl_creation(
        job_id="job-1",
        task_sys_id="task-1",
        correlation_id="corr-1",
        status="failed",
        error="Exchange Online timeout",
    )

    assert result["status"] == "failed"
    assert repo.job_status == "failed"
    assert len(sn.closed) == 0
