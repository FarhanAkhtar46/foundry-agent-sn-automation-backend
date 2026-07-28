import pytest

from app.schemas.catalog import ParsedDLRequest
from app.services.dl_identity_resolver import resolve_dl_participant_emails


class FakeSN:
    def __init__(self, directory: dict[str, str | None]):
        self.directory = directory
        self.lookups: list[str] = []

    async def find_user_email_by_name(self, display_name: str) -> str | None:
        self.lookups.append(display_name)
        return self.directory.get(display_name)


@pytest.mark.asyncio
async def test_resolves_display_name_owner_to_email():
    sn = FakeSN({"Farhan Akhtar": "farhan.akhtar@example.com"})
    parsed = ParsedDLRequest(owners=["Farhan Akhtar"], members=[])

    resolved, unresolved = await resolve_dl_participant_emails(parsed, sn)

    assert resolved.owners == ["farhan.akhtar@example.com"]
    assert unresolved == []
    assert sn.lookups == ["Farhan Akhtar"]


@pytest.mark.asyncio
async def test_skips_lookup_for_values_already_shaped_like_email():
    sn = FakeSN({})
    parsed = ParsedDLRequest(owners=["jane@example.com"], members=["a@example.com"])

    resolved, unresolved = await resolve_dl_participant_emails(parsed, sn)

    assert resolved.owners == ["jane@example.com"]
    assert resolved.members == ["a@example.com"]
    assert unresolved == []
    assert sn.lookups == []


@pytest.mark.asyncio
async def test_leaves_unresolvable_display_name_unchanged_and_reports_it():
    sn = FakeSN({})
    parsed = ParsedDLRequest(owners=["Nobody Here"], members=["Also Unknown"])

    resolved, unresolved = await resolve_dl_participant_emails(parsed, sn)

    assert resolved.owners == ["Nobody Here"]
    assert resolved.members == ["Also Unknown"]
    assert set(unresolved) == {"Nobody Here", "Also Unknown"}


@pytest.mark.asyncio
async def test_lookup_failure_falls_back_to_original_value():
    class BoomSN:
        async def find_user_email_by_name(self, display_name: str) -> str | None:
            raise RuntimeError("ServiceNow unavailable")

    parsed = ParsedDLRequest(owners=["Farhan Akhtar"], members=[])

    resolved, unresolved = await resolve_dl_participant_emails(parsed, BoomSN())

    assert resolved.owners == ["Farhan Akhtar"]
    assert unresolved == ["Farhan Akhtar"]
