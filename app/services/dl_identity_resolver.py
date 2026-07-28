from __future__ import annotations

import logging

from app.schemas.catalog import ParsedDLRequest
from app.services.servicenow_client import ServiceNowClient

logger = logging.getLogger(__name__)


async def _resolve_identity(value: str, sn: ServiceNowClient) -> tuple[str, bool]:
    if "@" in value:
        return value, True

    try:
        email = await sn.find_user_email_by_name(value)
    except Exception:
        logger.warning("ServiceNow user lookup failed for DL identity %r", value, exc_info=True)
        return value, False

    if email:
        return email, True

    return value, False


async def resolve_dl_participant_emails(
    parsed: ParsedDLRequest,
    sn: ServiceNowClient,
) -> tuple[ParsedDLRequest, list[str]]:
    """
    Owners/members submitted through the ServiceNow DL catalog form arrive as
    free-text display names (e.g. "Farhan Akhtar"), not emails/UPNs - but
    Exchange Online's New-DistributionGroup -ManagedBy and
    Add-DistributionGroupMember both require a resolvable identity. Resolve
    each display name against ServiceNow's sys_user table before the request
    is persisted/queued, so the round-1 approval preview and the round-2
    Runbook execution both see the same already-resolved values.

    Entries that already look like an email (contain "@") are passed through
    unchanged without a lookup. Entries that can't be resolved are left as
    their original display name and reported back so callers can flag them.
    """
    unresolved: list[str] = []

    resolved_owners: list[str] = []
    for owner in parsed.owners:
        value, ok = await _resolve_identity(owner, sn)
        resolved_owners.append(value)
        if not ok:
            unresolved.append(owner)

    resolved_members: list[str] = []
    for member in parsed.members:
        value, ok = await _resolve_identity(member, sn)
        resolved_members.append(value)
        if not ok:
            unresolved.append(member)

    resolved = parsed.model_copy(update={"owners": resolved_owners, "members": resolved_members})
    return resolved, unresolved
