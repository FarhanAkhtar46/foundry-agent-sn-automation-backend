from pydantic import BaseModel, Field

from app.config import settings


class PolicyResult(BaseModel):
    allowed: bool
    reason: str
    recommended_group: str | None = None
    failed_rules: list[str] = Field(default_factory=list)
    policy_name: str = "automation_policy"
    risk_level: str = "low"


class PolicyEngine:
    SECURITY_KEYWORDS = [
        "compromised",
        "suspicious login",
        "phishing",
        "malware",
        "unauthorized access",
        "mfa abuse",
        "hacked",
        "breached",
        "data leak",
        "security incident",
        "account takeover",
    ]
    EXECUTIVE_TITLES = ("ceo", "cfo", "cto", "cio", "director", "vp", "vice president", "executive")
    MVP_ACTIONS = {"password_reset", "profile_update", "kb_self_service", "internal_kb_note", "human_handoff", "general_it_issue"}

    def precheck_webhook_payload(self, payload: dict) -> PolicyResult:
        return self.evaluate(payload, action="human_handoff", strict_identity=False)

    def evaluate(
        self,
        incident: dict,
        caller: dict | None = None,
        action: str | None = None,
        authenticated_user_upn: str | None = None,
        privileged_result: dict | None = None,
        strict_identity: bool = False,
    ) -> PolicyResult:
        caller = caller or {}
        failures: list[str] = []
        risk = "low"

        state = str(incident.get("state") or "").strip()
        new_values = {v.lower() for v in settings.SERVICENOW_STATE_NEW_VALUES}
        if state.lower() not in new_values:
            failures.append("state_not_new")

        category = str(incident.get("category") or "").strip().lower()
        if category and settings.AUTOMATION_ALLOWED_CATEGORIES and category not in {c.lower() for c in settings.AUTOMATION_ALLOWED_CATEGORIES}:
            failures.append("category_not_allowlisted")

        group = self._display_or_value(incident.get("assignment_group")).lower()
        allowed_groups = {g.lower() for g in settings.AUTOMATION_ALLOWED_ASSIGNMENT_GROUPS}
        if group and allowed_groups and group not in allowed_groups:
            failures.append("assignment_group_not_allowlisted")

        priority = str(incident.get("priority") or "").strip()
        if priority in {str(p) for p in settings.AUTOMATION_BLOCKED_PRIORITIES}:
            failures.append("priority_blocked")
            risk = "high"

        if self._truthy(incident.get("major_incident")) or self._truthy(incident.get("u_major_incident")):
            failures.append("major_incident_blocked")
            risk = "high"

        if self._truthy(caller.get("vip")) or self._truthy(caller.get("u_vip")):
            failures.append("vip_blocked")
            risk = "high"

        title = str(caller.get("title") or caller.get("jobTitle") or "").lower()
        if any(t in title for t in self.EXECUTIVE_TITLES):
            failures.append("executive_blocked")
            risk = "high"

        text = f"{incident.get('short_description') or ''} {incident.get('description') or ''}".lower()
        if any(keyword in text for keyword in self.SECURITY_KEYWORDS):
            failures.append("security_keyword")
            risk = "high"

        if action and action not in self.MVP_ACTIONS:
            failures.append("action_out_of_scope")

        if action in {"password_reset", "profile_update"} or strict_identity:
            caller_upn = self._caller_upn(caller)
            if not authenticated_user_upn:
                failures.append("authenticated_user_missing")
            elif not caller_upn:
                failures.append("caller_identity_missing")
            elif authenticated_user_upn.lower() != caller_upn.lower():
                failures.append("identity_mismatch")
                risk = "high"

        if privileged_result and privileged_result.get("is_privileged"):
            failures.append("privileged_account_blocked")
            risk = "high"

        if failures:
            return PolicyResult(
                allowed=False,
                reason=",".join(failures),
                recommended_group="human_support",
                failed_rules=failures,
                risk_level=risk,
            )
        return PolicyResult(allowed=True, reason="allowed", failed_rules=[], risk_level=risk)

    @staticmethod
    def _truthy(value: object) -> bool:
        return str(value).strip().lower() in {"true", "1", "yes", "y"}

    @staticmethod
    def _display_or_value(value: object) -> str:
        if isinstance(value, dict):
            return str(value.get("display_value") or value.get("value") or "")
        return str(value or "")

    @staticmethod
    def _caller_upn(caller: dict) -> str | None:
        for key in ("email", "user_name", "userPrincipalName", "u_upn", "upn"):
            if caller.get(key):
                return str(caller[key]).strip()
        return None
