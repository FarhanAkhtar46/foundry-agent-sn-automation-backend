from app.config import settings
from app.services.policy_engine import PolicyResult


class DLPolicyValidator:
    """
    Standalone policy checks for DL (Distribution List) catalog task automation.

    Kept separate from PolicyEngine.evaluate because that method is incident-shaped
    (state/category/assignment_group/priority). Reuses the existing PolicyResult model.

    Deliberately no strict-identity check: a manager or service-desk agent may
    legitimately submit a DL request on behalf of someone else.
    """

    DL_NAME_MIN_LENGTH = 3
    DL_NAME_MAX_LENGTH = 64
    ACTIONS = {"dl_creation", "dl_request_more_info", "human_handoff"}

    def precheck_webhook_payload(self, dl_request: dict) -> PolicyResult:
        return self.evaluate(dl_request, action="dl_creation")

    def evaluate(
        self,
        dl_request: dict,
        *,
        action: str | None = None,
        approval_confirmed: bool = False,
        existing_dl_name_conflict: bool | None = None,
        privileged_result: dict | None = None,
    ) -> PolicyResult:
        failures: list[str] = []
        risk = "low"

        name = str(dl_request.get("display_name") or dl_request.get("distribution_list_display_name") or "").strip()

        if not name:
            failures.append("dl_name_missing")
        elif len(name) < self.DL_NAME_MIN_LENGTH or len(name) > self.DL_NAME_MAX_LENGTH:
            failures.append("dl_name_length_invalid")

        lowered_name = name.lower()
        blocked_keywords = {k.lower() for k in settings.DL_NAME_BLOCKED_KEYWORDS}
        if any(keyword in lowered_name for keyword in blocked_keywords):
            failures.append("dl_name_blocked_keyword")
            risk = "high"

        members = dl_request.get("members") or []
        if isinstance(members, list) and len(members) > settings.DL_MAX_MEMBERS_FOR_AUTOMATION:
            failures.append("member_count_exceeds_automation_limit")
            risk = "high"

        if existing_dl_name_conflict:
            failures.append("dl_name_already_exists")

        if privileged_result and privileged_result.get("is_privileged"):
            failures.append("privileged_requester_blocked")
            risk = "high"

        if action and action not in self.ACTIONS:
            failures.append("action_out_of_scope")

        if action == "dl_creation" and not approval_confirmed:
            # Round 1 ("propose") is always structurally valid to draft a work note,
            # it just cannot proceed to Exchange Online execution yet.
            if failures:
                return PolicyResult(
                    allowed=False,
                    reason=",".join(failures),
                    recommended_group="human_support",
                    failed_rules=failures,
                    risk_level=risk,
                )
            return PolicyResult(
                allowed=True,
                reason="propose_only_awaiting_approval",
                failed_rules=[],
                risk_level=risk,
            )

        if failures:
            return PolicyResult(
                allowed=False,
                reason=",".join(failures),
                recommended_group="human_support",
                failed_rules=failures,
                risk_level=risk,
            )

        return PolicyResult(allowed=True, reason="allowed", failed_rules=[], risk_level=risk)
