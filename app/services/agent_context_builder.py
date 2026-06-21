from __future__ import annotations

import re
from typing import Any

from app.config import settings
from app.services.graph_client import GraphClient
from app.services.kb_classifier import KBClassifier
from app.services.kb_search_service import KBSearchService
from app.services.policy_engine import PolicyEngine
from app.services.servicenow_client import ServiceNowClient


class AgentContextBuilder:
    """
    Builds the complete JSON context sent to Azure AI Foundry Agent.

    The agent receives facts only.
    It does not directly call ServiceNow or Microsoft Graph.
    """

    def __init__(
        self,
        servicenow_client: ServiceNowClient,
        graph_client: GraphClient,
    ) -> None:
        self.sn = servicenow_client
        self.graph = graph_client
        self.policy = PolicyEngine()
        self.kb_search = KBSearchService(servicenow_client)
        self.kb_classifier = KBClassifier()

    async def build(
        self,
        *,
        incident_sys_id: str,
        job_id: str | None,
        correlation_id: str,
        authenticated_user_upn: str | None = None,
    ) -> dict[str, Any]:
        incident = await self.sn.get_incident(incident_sys_id)
        caller = await self._get_caller(incident)

        effective_authenticated_upn = (
            authenticated_user_upn
            or incident.get("u_authenticated_user_upn")
            or incident.get("authenticated_user_upn")
        )

        caller_upn = self._caller_upn(caller)

        caller_matches_authenticated_user = bool(
            effective_authenticated_upn
            and caller_upn
            and effective_authenticated_upn.lower() == caller_upn.lower()
        )

        privileged_result = await self._safe_privileged_check(caller_upn)
        is_security_related = self._is_security_related(incident)
        category_allowlisted = self._category_allowlisted(incident)
        assignment_group_allowlisted = self._assignment_group_allowlisted(incident)

        kb_query = ""
        kb_candidates: list[dict[str, Any]] = []

        if settings.FOUNDRY_AGENT_INCLUDE_KB_CONTEXT:
            kb_query = self.kb_search.build_query(incident)
            kb_candidates = await self._safe_kb_candidates(incident)

        excluded_reason = self._exclusion_reason(
            incident=incident,
            caller=caller,
            caller_matches_authenticated_user=caller_matches_authenticated_user,
            privileged_result=privileged_result,
            security_related=is_security_related,
            category_allowlisted=category_allowlisted,
            assignment_group_allowlisted=assignment_group_allowlisted,
        )

        return {
            "job": {
                "jobId": job_id,
                "correlationId": correlation_id,
            },
            "incident": self._normalize_incident(incident, incident_sys_id),
            "caller": self._safe_caller(caller),
            "identity": {
                "callerMatchesAuthenticatedUser": caller_matches_authenticated_user,
                "userPrincipalName": effective_authenticated_upn,
                "callerUserPrincipalName": caller_upn,
                "isVip": self._truthy(caller.get("vip") or caller.get("u_vip")),
                "isPrivilegedAccount": bool(privileged_result.get("is_privileged")),
                "isAdminAccount": self._is_admin_upn(caller_upn),
            },
            "policy": {
                "categoryAllowlisted": category_allowlisted,
                "assignmentGroupAllowlisted": assignment_group_allowlisted,
                "securityRelated": is_security_related,
                "excludedReason": excluded_reason,
                "automationScope": [
                    "password_reset",
                    "profile_update",
                    "kb_auto_response",
                    "internal_kb_handoff",
                    "human_handoff",
                ],
                "note": (
                    "Policy exclusions block sensitive automation. "
                    "Safe internal work notes and human handoff are still allowed."
                ),
            },
            "kb": {
                "query": kb_query,
                "candidates": kb_candidates,
            },
        }

    async def _safe_kb_candidates(
        self,
        incident: dict[str, Any],
    ) -> list[dict[str, Any]]:
        try:
            candidates = await self.kb_search.search(
                incident,
                limit=settings.FOUNDRY_AGENT_KB_CANDIDATE_LIMIT,
            )
        except Exception:
            return []

        results: list[dict[str, Any]] = []

        for article in candidates:
            score = float(article.get("score") or 0.0)
            classification = self.kb_classifier.classify(article, score=score)
            results.append(self.kb_classifier.to_agent_card(article, classification))

        return results

    async def _safe_privileged_check(self, caller_upn: str | None) -> dict[str, Any]:
        if not caller_upn:
            return {
                "is_privileged": True,
                "reason": "caller_upn_missing",
            }

        try:
            return await self.graph.check_privileged_account(caller_upn)
        except Exception:
            return {
                "is_privileged": True,
                "reason": "privileged_check_failed",
            }

    async def _get_caller(self, incident: dict[str, Any]) -> dict[str, Any]:
        if isinstance(incident.get("caller"), dict):
            return incident["caller"]

        caller = incident.get("caller_id")

        if isinstance(caller, dict):
            caller_id = caller.get("value")
        else:
            caller_id = caller

        if caller_id:
            try:
                return await self.sn.get_user(str(caller_id))
            except Exception:
                pass

        return {
            "email": incident.get("caller_email")
            or incident.get("u_authenticated_user_upn"),
            "user_name": incident.get("caller_email")
            or incident.get("u_authenticated_user_upn"),
            "name": incident.get("caller_display"),
        }

    def _normalize_incident(
        self,
        incident: dict[str, Any],
        incident_sys_id: str,
    ) -> dict[str, Any]:
        return {
            "sysId": incident.get("sys_id") or incident_sys_id,
            "number": incident.get("number"),
            "state": incident.get("state"),
            "priority": str(incident.get("priority") or ""),
            "category": incident.get("category"),
            "subcategory": incident.get("subcategory"),
            "shortDescription": incident.get("short_description"),
            "description": incident.get("description"),
            "assignmentGroup": self._display_or_value(
                incident.get("assignment_group")
            ),
            "callerEmail": incident.get("caller_email"),
            "openedAt": incident.get("opened_at") or incident.get("sys_created_on"),
            "isSecurityRelated": self._is_security_related(incident),
        }

    @staticmethod
    def _safe_caller(caller: dict[str, Any]) -> dict[str, Any]:
        return {
            "sysId": caller.get("sys_id"),
            "name": caller.get("name") or caller.get("displayName"),
            "email": caller.get("email")
            or caller.get("user_name")
            or caller.get("userPrincipalName"),
            "title": caller.get("title") or caller.get("jobTitle"),
            "vip": caller.get("vip") or caller.get("u_vip"),
        }

    def _category_allowlisted(self, incident: dict[str, Any]) -> bool:
        category = self._normalize_token(incident.get("category"))
        allowed = {
            self._normalize_token(value)
            for value in settings.AUTOMATION_ALLOWED_CATEGORIES
        }

        if not category:
            return True

        if not allowed:
            return True

        return category in allowed

    def _assignment_group_allowlisted(self, incident: dict[str, Any]) -> bool:
        group = self._normalize_token(
            self._display_or_value(incident.get("assignment_group"))
        )
        allowed = {
            self._normalize_token(value)
            for value in settings.AUTOMATION_ALLOWED_ASSIGNMENT_GROUPS
        }

        if not group:
            return True

        if not allowed:
            return True

        return group in allowed

    def _is_security_related(self, incident: dict[str, Any]) -> bool:
        text = (
            f"{incident.get('short_description') or ''} "
            f"{incident.get('description') or ''}"
        ).lower()

        return any(keyword in text for keyword in self.policy.SECURITY_KEYWORDS)

    def _exclusion_reason(
        self,
        *,
        incident: dict[str, Any],
        caller: dict[str, Any],
        caller_matches_authenticated_user: bool,
        privileged_result: dict[str, Any],
        security_related: bool,
        category_allowlisted: bool,
        assignment_group_allowlisted: bool,
    ) -> str | None:
        failures: list[str] = []

        state = str(incident.get("state") or "").lower()

        if state not in {value.lower() for value in settings.SERVICENOW_STATE_NEW_VALUES}:
            failures.append("state_not_new")

        if not category_allowlisted:
            failures.append("category_not_allowlisted")

        if not assignment_group_allowlisted:
            failures.append("assignment_group_not_allowlisted")

        if str(incident.get("priority") or "").strip() in {
            str(priority) for priority in settings.AUTOMATION_BLOCKED_PRIORITIES
        }:
            failures.append("priority_blocked")

        if self._truthy(caller.get("vip") or caller.get("u_vip")):
            failures.append("vip_blocked")

        if bool(privileged_result.get("is_privileged")):
            failures.append("privileged_account_blocked")

        if security_related:
            failures.append("security_related")

        if not caller_matches_authenticated_user:
            failures.append("identity_not_verified")

        return ",".join(failures) if failures else None

    @staticmethod
    def _caller_upn(caller: dict[str, Any]) -> str | None:
        for key in ("email", "user_name", "userPrincipalName", "u_upn", "upn"):
            if caller.get(key):
                return str(caller[key]).strip()
        return None

    @staticmethod
    def _display_or_value(value: object) -> str:
        if isinstance(value, dict):
            return str(value.get("display_value") or value.get("value") or "")
        return str(value or "")

    @staticmethod
    def _truthy(value: object) -> bool:
        return str(value).strip().lower() in {"true", "1", "yes", "y"}

    @staticmethod
    def _is_admin_upn(upn: str | None) -> bool:
        if not upn:
            return True

        normalized = upn.lower()
        return normalized.startswith(("admin", "svc", "service"))

    @staticmethod
    def _normalize_token(value: object) -> str:
        text = str(value or "").strip().lower()
        text = re.sub(r"[\s_]+", "-", text)
        return text