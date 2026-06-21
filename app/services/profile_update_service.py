import re
from typing import Any

from app.config import settings
from app.services.audit_service import AuditService
from app.services.identity_verifier import IdentityVerifier
from app.services.policy_engine import PolicyEngine
from app.utils.sanitization import sanitize_error

ALLOWED_PROFILE_FIELDS = {
    "mobilePhone",
    "businessPhones",
    "streetAddress",
    "city",
    "state",
    "postalCode",
    "country",
    "givenName",
    "surname",
    "displayName",
}
BLOCKED_PROFILE_FIELDS = {
    "userPrincipalName", "mail", "manager", "department", "jobTitle", "groups", "roles",
    "licenses", "privilegedAttributes", "adminAttributes", "mfaMethods", "securitySettings",
}


def normalize_phone(value: str) -> str | None:
    value = value.strip()
    digits = re.sub(r"\D", "", value)
    if value.startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    if 8 <= len(digits) <= 15:
        return "+" + digits
    return None


class ProfileUpdateService:
    def __init__(self, servicenow_client, graph_client, repo, audit_service: AuditService) -> None:
        self.sn = servicenow_client
        self.graph = graph_client
        self.repo = repo
        self.audit = audit_service
        self.identity = IdentityVerifier()
        self.policy = PolicyEngine()

    def extract_profile_updates(self, text: str) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        for pattern in [r"(?:update|change|add)\s+(?:my\s+)?(?:mobile number|mobile|phone number|phone)\s+to\s+([+0-9\s\-()]{8,30})"]:
            match = re.search(pattern, text, flags=re.I)
            if match:
                phone = normalize_phone(match.group(1))
                if phone:
                    updates["mobilePhone"] = phone
        office = re.search(r"(?:update|change)\s+(?:my\s+)?office phone\s+to\s+([+0-9\s\-()]{8,30})", text, flags=re.I)
        if office:
            phone = normalize_phone(office.group(1))
            if phone:
                updates["businessPhones"] = [phone]
        display = re.search(r"(?:update|change|correct)\s+(?:my\s+)?(?:display name|name)\s+to\s+([A-Za-z ,.'-]{2,80})", text, flags=re.I)
        if display:
            updates["displayName"] = display.group(1).strip()
        first = re.search(r"(?:update|change|correct)\s+(?:my\s+)?(?:first name|given name)\s+to\s+([A-Za-z ,.'-]{2,80})", text, flags=re.I)
        if first:
            updates["givenName"] = first.group(1).strip()
        last = re.search(r"(?:update|change|correct)\s+(?:my\s+)?(?:last name|surname)\s+to\s+([A-Za-z ,.'-]{2,80})", text, flags=re.I)
        if last:
            updates["surname"] = last.group(1).strip()
        address = re.search(r"(?:update|change)\s+(?:my\s+)?(?:mailing\s+)?address\s+to\s+(.{5,255})", text, flags=re.I | re.S)
        if address:
            updates["streetAddress"] = address.group(1).strip()[:255]
        return updates

    def validate_profile_value(self, field: str, value: Any) -> bool:
        if field in BLOCKED_PROFILE_FIELDS or field not in ALLOWED_PROFILE_FIELDS:
            return False
        if field == "mobilePhone":
            return isinstance(value, str) and normalize_phone(value) is not None
        if field == "businessPhones":
            return isinstance(value, list) and all(isinstance(v, str) and normalize_phone(v) for v in value)
        if field in {"givenName", "surname", "displayName", "city", "state", "country"}:
            return isinstance(value, str) and 2 <= len(value.strip()) <= 80
        if field == "postalCode":
            return isinstance(value, str) and 1 <= len(value.strip()) <= 20
        if field == "streetAddress":
            return isinstance(value, str) and 5 <= len(value.strip()) <= 255
        return False

    async def handle_profile_update(
        self,
        job_id: str,
        incident: dict,
        caller: dict,
        correlation_id: str,
        authenticated_user_upn: str | None = None,
    ) -> dict:
        incident_id = incident.get("sys_id") or incident.get("incident_sys_id")
        text = f"{incident.get('short_description') or ''}\n{incident.get('description') or ''}"
        updates = self.extract_profile_updates(text)
        safe_updates = {field: value for field, value in updates.items() if self.validate_profile_value(field, value)}
        if not safe_updates:
            reason = "no_valid_allowed_profile_updates"
            await self.sn.add_work_note(incident_id, f"Microsoft Copilot Cowork skipped profile update. Reason: {reason}. Correlation ID: {correlation_id}")
            await self.repo.update_job_status(job_id, "escalated", failure_reason=reason)
            await self.audit.write_event(job_id, incident_id, "profile_update_service", "profile_update", "deny", reason, correlation_id)
            return {"status": "escalated", "reason": reason, "updated_fields": []}

        identity = self.identity.verify_requester_identity(authenticated_user_upn, caller)
        policy = self.policy.evaluate(incident, caller=caller, action="profile_update", authenticated_user_upn=authenticated_user_upn, strict_identity=True)
        if not identity.matched or not policy.allowed:
            reason = identity.reason if not identity.matched else policy.reason
            await self.sn.add_work_note(incident_id, f"Microsoft Copilot Cowork skipped profile update. Reason: {reason}. Correlation ID: {correlation_id}")
            await self.repo.update_job_status(job_id, "escalated", failure_reason=reason)
            await self.audit.write_event(job_id, incident_id, "profile_update_service", "profile_update", "deny", reason, correlation_id, requester_upn=authenticated_user_upn, target_upn=caller.get("email"), policy_result=policy.model_dump())
            return {"status": "escalated", "reason": reason, "updated_fields": []}

        target_upn = caller.get("email") or caller.get("userPrincipalName") or caller.get("user_name")
        try:
            await self.graph.update_user_profile(target_upn, safe_updates)
            await self.sn.add_work_note(incident_id, self._internal_note(safe_updates, target_upn, correlation_id))
            await self.sn.add_customer_comment(incident_id, self._customer_comment(caller.get("name") or caller.get("displayName") or "there", safe_updates.keys()))
            await self.sn.resolve_incident(
                incident_id,
                settings.SERVICENOW_RESOLUTION_CODE_AUTOMATION_PROFILE_UPDATE,
                "Allowed Microsoft Entra ID profile field(s) updated by Microsoft Copilot Cowork.",
            )
            await self.audit.write_event(job_id, incident_id, "profile_update_service", "profile_update", "approve", "completed", correlation_id, requester_upn=authenticated_user_upn, target_upn=target_upn, details={"updated_fields": list(safe_updates)})
            await self.repo.update_job_status(job_id, "completed")
            return {"status": "completed", "updated_fields": list(safe_updates), "final_state": settings.SERVICENOW_STATE_RESOLVED}
        except Exception as exc:
            safe_error = sanitize_error(exc)
            await self.sn.add_work_note(incident_id, f"Microsoft Copilot Cowork could not complete profile update. Correlation ID: {correlation_id}")
            await self.repo.update_job_status(job_id, "failed", failure_reason="profile_update_failed")
            await self.audit.write_event(job_id, incident_id, "profile_update_service", "profile_update", "error", "failed", correlation_id, details={"error": safe_error})
            return {"status": "failed", "reason": "profile_update_failed", "updated_fields": []}

    @staticmethod
    def _internal_note(updates: dict[str, Any], target_upn: str, correlation_id: str) -> str:
        return (
            "Microsoft Copilot Cowork completed automated profile update.\n"
            "Identity check: passed\nPolicy check: passed\n"
            f"Updated field(s): {', '.join(updates)}\n"
            "Blocked fields requested: none\n"
            f"Target user: {target_upn}\n"
            "Graph update result: success\n"
            f"Correlation ID: {correlation_id}"
        )

    @staticmethod
    def _customer_comment(caller_name: str, fields: Any) -> str:
        return (
            f"Hi {caller_name},\n\n"
            "Your profile update request has been completed.\n\n"
            f"Updated field(s): {', '.join(fields)}\n\n"
            "Some Microsoft 365 services may take time to reflect the change."
        )
