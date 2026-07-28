import os
import tempfile
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./test.db")
os.environ.setdefault("COWORK_API_KEY", "local-test-key")

# Force-disable every side-effecting external integration for the test run,
# overriding (not just defaulting) whatever the developer's real .env has -
# tests must never be able to reach live Service Bus / Automation Runbook /
# Graph / Foundry Agent regardless of local dev configuration. Without this,
# running pytest in a dev environment configured for real end-to-end testing
# silently sends real messages/requests to live external systems.
os.environ["SERVICE_BUS_ENABLED"] = "false"
os.environ["AUTOMATION_RUNBOOK_ENABLED"] = "false"
os.environ["GRAPH_ENABLED"] = "false"
os.environ["FOUNDRY_AGENT_ENABLED"] = "false"

from app.db.database import get_session
from app.db.models import Base
from app.main import app


@pytest_asyncio.fixture
async def async_client() -> AsyncGenerator[AsyncClient, None]:
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def override_session():
        async with Session() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()
    await engine.dispose()
    try:
        os.remove(db_path)
    except OSError:
        pass


class FakeServiceNowClient:
    def __init__(self, incident=None, caller=None, kb=None):
        self.incident = incident or {
            "sys_id": "inc-1",
            "number": "INC0010001",
            "state": "New",
            "category": "access",
            "assignment_group": "service-desk",
            "priority": "3",
            "short_description": "Forgot password",
            "description": "Please reset password",
            "caller_id": "user-1",
        }
        self.caller = caller or {"email": "user@example.com", "name": "User Example", "vip": False}
        self.kb = kb or []
        self.customer_comments = []
        self.work_notes = []
        self.resolved = []
        self.awaiting = []

    async def get_incident(self, sys_id):
        return dict(self.incident, sys_id=sys_id)

    async def get_user(self, user_sys_id):
        return self.caller

    async def search_kb(self, query, category=None, limit=5):
        return self.kb[:limit]

    async def add_customer_comment(self, incident_sys_id, comment):
        self.customer_comments.append((incident_sys_id, comment))
        return {"ok": True}

    async def add_work_note(self, incident_sys_id, note):
        self.work_notes.append((incident_sys_id, note))
        return {"ok": True}

    async def update_incident(self, incident_sys_id, fields):
        return {"ok": True, "fields": fields}

    async def resolve_incident(self, incident_sys_id, resolution_code, close_notes):
        self.resolved.append((incident_sys_id, resolution_code, close_notes))
        return {"ok": True}

    async def assign_to_group(self, incident_sys_id, group_sys_id):
        return {"ok": True}

    async def move_to_awaiting_user(self, incident_sys_id, reason):
        self.awaiting.append((incident_sys_id, reason))
        return {"ok": True}


class FakeGraphClient:
    def __init__(self, privileged=False):
        self.privileged = privileged
        self.reset_calls = []
        self.profile_updates = []

    async def check_privileged_account(self, user_upn):
        return {"is_privileged": self.privileged}

    async def reset_password(self, user_id_or_upn, temporary_password, force_change_next_sign_in=True):
        self.reset_calls.append((user_id_or_upn, "[captured-but-not-returned]", force_change_next_sign_in))
        assert temporary_password
        return {"ok": True}

    async def update_user_profile(self, user_id_or_upn, updates):
        self.profile_updates.append((user_id_or_upn, updates))
        return {"ok": True}
