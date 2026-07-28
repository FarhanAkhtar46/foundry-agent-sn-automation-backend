from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from app.config import settings
from app.services.exceptions import ExternalServiceError, ResourceNotFoundError
from app.utils.sanitization import sanitize_error

logger = logging.getLogger(__name__)


class ServiceNowClient:
    KB_FIELDS = (
        "sys_id,"
        "number,"
        "short_description,"
        "text,"
        "kb_category,"
        "valid_to,"
        "workflow_state,"
        "active,"
        "roles,"
        "topic,"
        "meta,"
        "sys_updated_on,"
        "u_cowork_visibility,"
        "u_cowork_automation_allowed,"
        "u_cowork_safe_for_customer,"
        "u_cowork_confidence_boost"
    )

    COWORK_TRACKING_FIELDS = (
        "sys_id,"
        "number,"
        "u_cowork_processed,"
        "u_cowork_job_id,"
        "u_cowork_correlation_id,"
        "u_cowork_decision,"
        "u_cowork_last_status,"
        "u_authenticated_user_upn"
    )

    CATALOG_TASK_TRACKING_FIELDS = (
        "sys_id,"
        "number,"
        "u_foundry_processed,"
        "u_foundry_job_id,"
        "u_foundry_correlation_id,"
        "u_foundry_decision,"
        "u_foundry_last_status,"
        "u_authenticated_user_upn"
    )

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.base_url = settings.SERVICENOW_INSTANCE_URL.rstrip("/")
        self._client = client

    def _auth(self) -> httpx.BasicAuth | None:
        if (
            settings.SERVICENOW_AUTH_MODE.lower() == "basic"
            and settings.SERVICENOW_USERNAME
            and settings.SERVICENOW_PASSWORD
        ):
            return httpx.BasicAuth(
                settings.SERVICENOW_USERNAME,
                settings.SERVICENOW_PASSWORD,
            )
        return None

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        mode = settings.SERVICENOW_AUTH_MODE.lower()

        if mode in {"bearer", "token"} and settings.SERVICENOW_API_TOKEN:
            headers["Authorization"] = f"Bearer {settings.SERVICENOW_API_TOKEN}"

        return headers

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> dict[str, Any] | list[dict[str, Any]]:
        async def send(client: httpx.AsyncClient) -> dict[str, Any] | list[dict[str, Any]]:
            response = await client.request(
                method,
                f"{self.base_url}{path}",
                **kwargs,
            )

            if response.status_code == 404:
                raise ResourceNotFoundError(f"ServiceNow resource not found: {path}")

            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ExternalServiceError(sanitize_error(exc)) from exc

            data = response.json() if response.content else {}

            if isinstance(data, dict):
                return data.get("result", data)

            return {"result": data}

        kwargs.setdefault("headers", self._headers())
        kwargs.setdefault("auth", self._auth())
        kwargs.setdefault("timeout", settings.SERVICENOW_TIMEOUT_SECONDS)

        if self._client:
            return await send(self._client)

        async with httpx.AsyncClient() as client:
            return await send(client)

    async def get_incident(self, sys_id: str) -> dict[str, Any]:
        result = await self._request("GET", f"/api/now/table/incident/{sys_id}")
        return result if isinstance(result, dict) else {}


    async def get_incident_by_number(self, incident_number: str) -> dict[str, Any]:
        result = await self._request(
            "GET",
            "/api/now/table/incident",
            params={
                "sysparm_query": f"number={incident_number}",
                "sysparm_limit": "1",
                "sysparm_fields": (
                    "sys_id,"
                    "number,"
                    "state,"
                    "priority,"
                    "category,"
                    "subcategory,"
                    "short_description,"
                    "description,"
                    "assignment_group,"
                    "caller_id,"
                    "opened_at,"
                    "sys_created_on,"
                    "u_authenticated_user_upn"
                ),
                "sysparm_display_value": "true",
            },
        )

        if isinstance(result, list) and result:
            return result[0]

        if isinstance(result, dict):
            items = result.get("result")
            if isinstance(items, list) and items:
                return items[0]

        raise ResourceNotFoundError(f"Incident not found for number: {incident_number}")

    async def get_user(self, user_sys_id: str) -> dict[str, Any]:
        result = await self._request("GET", f"/api/now/table/sys_user/{user_sys_id}")
        return result if isinstance(result, dict) else {}

    async def find_user_email_by_name(self, display_name: str) -> str | None:
        """
        Looks up a sys_user by their display name and returns their email.

        Used to resolve DL owner/member fields submitted as free-text display
        names (e.g. "Farhan Akhtar") into Exchange-Online-resolvable
        identities, since ServiceNow's DL catalog form captures these as
        plain text rather than sys_user reference fields.
        """
        safe_name = (display_name or "").strip().replace("^", " ").replace("=", " ")

        if not safe_name:
            return None

        result = await self._request(
            "GET",
            "/api/now/table/sys_user",
            params={
                "sysparm_query": f"nameLIKE{safe_name}^active=true",
                "sysparm_limit": "1",
                "sysparm_fields": "email,name,user_name",
            },
        )

        items = result if isinstance(result, list) else (result or {}).get("result")

        if not isinstance(items, list) or not items:
            return None

        email = str(items[0].get("email") or "").strip()
        return email or None

    def _extract_kb_search_terms(
        self,
        query: str,
        category: str | None = None,
    ) -> list[str]:
        raw_text = f"{query or ''} {category or ''}".lower()
        tokens = re.findall(r"[a-zA-Z0-9]+", raw_text)

        stop_words = {
            "a",
            "an",
            "and",
            "are",
            "as",
            "at",
            "be",
            "but",
            "by",
            "can",
            "cannot",
            "cant",
            "could",
            "for",
            "from",
            "have",
            "i",
            "in",
            "is",
            "it",
            "my",
            "not",
            "of",
            "on",
            "or",
            "please",
            "the",
            "this",
            "to",
            "with",
            "working",
            "issue",
            "problem",
            "help",
            "unable",
            "able",
        }

        important_terms: list[str] = []

        for token in tokens:
            if len(token) < 3:
                continue
            if token in stop_words:
                continue
            if token not in important_terms:
                important_terms.append(token)

        priority_terms = [
            "vpn",
            "network",
            "wifi",
            "internet",
            "dhcp",
            "ip",
            "password",
            "login",
            "signin",
            "email",
            "outlook",
            "teams",
            "printer",
            "laptop",
            "connect",
            "disconnect",
            "connection",
        ]

        ordered_terms: list[str] = []

        for term in priority_terms:
            if term in important_terms and term not in ordered_terms:
                ordered_terms.append(term)

        for term in important_terms:
            if term not in ordered_terms:
                ordered_terms.append(term)

        return ordered_terms[:6]

    def _normalize_article(self, article: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(article)

        kb_category = normalized.get("kb_category")

        if isinstance(kb_category, dict):
            normalized["kb_category_display"] = (
                kb_category.get("display_value")
                or kb_category.get("value")
                or ""
            )
        elif kb_category is not None:
            normalized["kb_category_display"] = str(kb_category)
        else:
            normalized["kb_category_display"] = ""

        return normalized

    async def _search_kb_once(
        self,
        encoded_query: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        params = {
            "sysparm_query": encoded_query,
            "sysparm_limit": str(limit),
            "sysparm_fields": self.KB_FIELDS,
            "sysparm_display_value": "true",
        }

        result = await self._request(
            "GET",
            "/api/now/table/kb_knowledge",
            params=params,
        )

        if isinstance(result, list):
            return [self._normalize_article(article) for article in result]

        if isinstance(result, dict) and isinstance(result.get("result"), list):
            return [self._normalize_article(article) for article in result["result"]]

        return []

    async def search_kb(
        self,
        query: str,
        category: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        terms = self._extract_kb_search_terms(query, category)

        articles_by_sys_id: dict[str, dict[str, Any]] = {}

        for term in terms:
            safe_term = term.replace("^", " ").strip()

            if not safe_term:
                continue

            field_queries = [
                f"workflow_state=published^active=true^short_descriptionLIKE{safe_term}",
                f"workflow_state=published^active=true^textLIKE{safe_term}",
                f"workflow_state=published^active=true^metaLIKE{safe_term}",
                f"workflow_state=published^active=true^topicLIKE{safe_term}",
            ]

            for encoded_query in field_queries:
                articles = await self._search_kb_once(encoded_query, limit)

                for article in articles:
                    key = str(article.get("sys_id") or article.get("number") or "")

                    if key and key not in articles_by_sys_id:
                        article["_matched_search_term"] = safe_term
                        article["_matched_query"] = encoded_query
                        articles_by_sys_id[key] = article

                if len(articles_by_sys_id) >= limit:
                    break

            if len(articles_by_sys_id) >= limit:
                break

        if not articles_by_sys_id:
            fallback_query = "workflow_state=published^active=true"
            articles = await self._search_kb_once(fallback_query, max(limit, 20))

            for article in articles:
                key = str(article.get("sys_id") or article.get("number") or "")

                if key and key not in articles_by_sys_id:
                    article["_matched_search_term"] = "fallback_published_active"
                    article["_matched_query"] = fallback_query
                    articles_by_sys_id[key] = article

        return list(articles_by_sys_id.values())[:limit]

    async def add_customer_comment(
        self,
        incident_sys_id: str,
        comment: str,
    ) -> dict[str, Any]:
        return await self.update_incident(incident_sys_id, {"comments": comment})

    async def add_work_note(
        self,
        incident_sys_id: str,
        note: str,
    ) -> dict[str, Any]:
        return await self.update_incident(incident_sys_id, {"work_notes": note})

    async def update_incident(
        self,
        incident_sys_id: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        result = await self._request(
            "PATCH",
            f"/api/now/table/incident/{incident_sys_id}",
            json=fields,
        )

        return result if isinstance(result, dict) else {}

    async def resolve_incident(
        self,
        incident_sys_id: str,
        resolution_code: str,
        close_notes: str,
    ) -> dict[str, Any]:
        return await self.update_incident(
            incident_sys_id,
            {
                "state": settings.SERVICENOW_STATE_RESOLVED,
                "close_code": resolution_code,
                "close_notes": close_notes,
            },
        )

    async def assign_to_group(
        self,
        incident_sys_id: str,
        group_sys_id: str,
    ) -> dict[str, Any]:
        return await self.update_incident(
            incident_sys_id,
            {"assignment_group": group_sys_id},
        )

    async def move_to_awaiting_user(
        self,
        incident_sys_id: str,
        reason: str,
    ) -> dict[str, Any]:
        return await self.update_incident(
            incident_sys_id,
            {
                "state": settings.SERVICENOW_STATE_AWAITING_USER,
                "work_notes": reason,
            },
        )

    async def get_cowork_tracking(
        self,
        incident_sys_id: str,
    ) -> dict[str, Any]:
        result = await self._request(
            "GET",
            f"/api/now/table/incident/{incident_sys_id}",
            params={
                "sysparm_fields": self.COWORK_TRACKING_FIELDS,
                "sysparm_display_value": "true",
            },
        )

        return result if isinstance(result, dict) else {}

    async def update_cowork_tracking(
        self,
        incident_sys_id: str,
        *,
        processed: bool | None = None,
        job_id: str | None = None,
        correlation_id: str | None = None,
        decision: str | None = None,
        last_status: str | None = None,
        authenticated_user_upn: str | None = None,
    ) -> dict[str, Any]:
        """
        Update custom ServiceNow Cowork tracking fields.

        This method intentionally verifies the update after PATCH because ServiceNow
        can return HTTP 200 even when custom field names are wrong, not writable,
        or not present on the incident table.
        """

        fields: dict[str, Any] = {}

        if processed is not None:
            # ServiceNow true/false fields are more reliable with string values.
            fields["u_cowork_processed"] = "true" if processed else "false"

        if job_id is not None:
            fields["u_cowork_job_id"] = str(job_id)

        if correlation_id is not None:
            fields["u_cowork_correlation_id"] = str(correlation_id)

        if decision is not None:
            fields["u_cowork_decision"] = str(decision)

        if last_status is not None:
            fields["u_cowork_last_status"] = str(last_status)

        if authenticated_user_upn is not None:
            fields["u_authenticated_user_upn"] = str(authenticated_user_upn)

        if not fields:
            return {}

        logger.info(
            "Updating ServiceNow Cowork tracking fields. incident_sys_id=%s fields=%s",
            incident_sys_id,
            list(fields.keys()),
        )

        patch_result = await self._request(
            "PATCH",
            f"/api/now/table/incident/{incident_sys_id}",
            json=fields,
            params={
                "sysparm_fields": self.COWORK_TRACKING_FIELDS,
                "sysparm_display_value": "true",
                "sysparm_input_display_value": "false",
            },
        )

        patch_result_dict = patch_result if isinstance(patch_result, dict) else {}

        logger.info(
            "ServiceNow Cowork tracking PATCH result. incident_sys_id=%s result=%s",
            incident_sys_id,
            patch_result_dict,
        )

        verify_result = await self.get_cowork_tracking(incident_sys_id)

        logger.info(
            "ServiceNow Cowork tracking VERIFY result. incident_sys_id=%s result=%s",
            incident_sys_id,
            verify_result,
        )

        missing_or_empty = []

        for field_name, sent_value in fields.items():
            saved_value = verify_result.get(field_name)

            if saved_value in {None, ""} and str(sent_value).strip() not in {"", "None"}:
                missing_or_empty.append(field_name)

        if missing_or_empty:
            logger.warning(
                "ServiceNow Cowork tracking fields were not saved or not returned. "
                "incident_sys_id=%s missing_or_empty=%s. "
                "Check actual ServiceNow column names, ACLs, and table placement.",
                incident_sys_id,
                missing_or_empty,
            )

        return verify_result or patch_result_dict

    # ===============================
    # Catalog task (sc_task) support — DL creation automation path
    # ===============================

    async def get_catalog_task(self, task_sys_id: str) -> dict[str, Any]:
        result = await self._request("GET", f"/api/now/table/sc_task/{task_sys_id}")
        return result if isinstance(result, dict) else {}

    async def get_catalog_task_by_number(self, task_number: str) -> dict[str, Any]:
        result = await self._request(
            "GET",
            "/api/now/table/sc_task",
            params={
                "sysparm_query": f"number={task_number}",
                "sysparm_limit": "1",
                "sysparm_display_value": "true",
            },
        )

        if isinstance(result, list) and result:
            return result[0]

        if isinstance(result, dict):
            items = result.get("result")
            if isinstance(items, list) and items:
                return items[0]

        raise ResourceNotFoundError(f"Catalog task not found for number: {task_number}")

    async def add_catalog_task_comment(self, task_sys_id: str, comment: str) -> dict[str, Any]:
        return await self.update_catalog_task(task_sys_id, {"comments": comment})

    async def add_catalog_task_work_note(self, task_sys_id: str, note: str) -> dict[str, Any]:
        return await self.update_catalog_task(task_sys_id, {"work_notes": note})

    async def update_catalog_task(
        self,
        task_sys_id: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        result = await self._request(
            "PATCH",
            f"/api/now/table/sc_task/{task_sys_id}",
            json=fields,
        )

        return result if isinstance(result, dict) else {}

    async def close_catalog_task(
        self,
        task_sys_id: str,
        state: str,
        close_notes: str,
    ) -> dict[str, Any]:
        return await self.update_catalog_task(
            task_sys_id,
            {
                "state": state,
                "close_notes": close_notes,
            },
        )

    async def get_catalog_task_tracking(self, task_sys_id: str) -> dict[str, Any]:
        result = await self._request(
            "GET",
            f"/api/now/table/sc_task/{task_sys_id}",
            params={
                "sysparm_fields": self.CATALOG_TASK_TRACKING_FIELDS,
                "sysparm_display_value": "true",
            },
        )

        return result if isinstance(result, dict) else {}

    async def update_catalog_task_tracking(
        self,
        task_sys_id: str,
        *,
        processed: bool | None = None,
        job_id: str | None = None,
        correlation_id: str | None = None,
        decision: str | None = None,
        last_status: str | None = None,
        authenticated_user_upn: str | None = None,
    ) -> dict[str, Any]:
        """
        Update custom ServiceNow Foundry tracking fields on sc_task.

        Mirrors update_cowork_tracking's verify-after-PATCH behavior. Callers must
        wrap this in a try/except — u_foundry_* fields are a ServiceNow-admin
        prerequisite on sc_task and may not exist yet in every environment.
        """

        fields: dict[str, Any] = {}

        if processed is not None:
            fields["u_foundry_processed"] = "true" if processed else "false"

        if job_id is not None:
            fields["u_foundry_job_id"] = str(job_id)

        if correlation_id is not None:
            fields["u_foundry_correlation_id"] = str(correlation_id)

        if decision is not None:
            fields["u_foundry_decision"] = str(decision)

        if last_status is not None:
            fields["u_foundry_last_status"] = str(last_status)

        if authenticated_user_upn is not None:
            fields["u_authenticated_user_upn"] = str(authenticated_user_upn)

        if not fields:
            return {}

        logger.info(
            "Updating ServiceNow Foundry tracking fields. task_sys_id=%s fields=%s",
            task_sys_id,
            list(fields.keys()),
        )

        patch_result = await self._request(
            "PATCH",
            f"/api/now/table/sc_task/{task_sys_id}",
            json=fields,
            params={
                "sysparm_fields": self.CATALOG_TASK_TRACKING_FIELDS,
                "sysparm_display_value": "true",
                "sysparm_input_display_value": "false",
            },
        )

        patch_result_dict = patch_result if isinstance(patch_result, dict) else {}

        verify_result = await self.get_catalog_task_tracking(task_sys_id)

        missing_or_empty = []

        for field_name, sent_value in fields.items():
            saved_value = verify_result.get(field_name)

            if saved_value in {None, ""} and str(sent_value).strip() not in {"", "None"}:
                missing_or_empty.append(field_name)

        if missing_or_empty:
            logger.warning(
                "ServiceNow Foundry tracking fields were not saved or not returned. "
                "task_sys_id=%s missing_or_empty=%s. "
                "Check that u_foundry_* fields exist on sc_task.",
                task_sys_id,
                missing_or_empty,
            )

        return verify_result or patch_result_dict