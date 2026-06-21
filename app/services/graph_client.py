from typing import Any

import httpx
import msal

from app.config import settings
from app.services.exceptions import ExternalServiceDisabledError, ExternalServiceError, ResourceNotFoundError
from app.utils.sanitization import remove_password_fields, sanitize_error


class GraphClient:
    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.enabled = settings.GRAPH_ENABLED
        self.base_url = "https://graph.microsoft.com/v1.0"
        self._client = client
        self._token: str | None = None

    def _acquire_token(self) -> str:
        if not self.enabled:
            raise ExternalServiceDisabledError("Microsoft Graph is disabled")
        if self._token:
            return self._token
        if not settings.GRAPH_TENANT_ID or not settings.GRAPH_CLIENT_ID or not settings.GRAPH_CLIENT_SECRET:
            raise ExternalServiceDisabledError("Microsoft Graph credentials are incomplete")
        app = msal.ConfidentialClientApplication(
            settings.GRAPH_CLIENT_ID,
            authority=f"https://login.microsoftonline.com/{settings.GRAPH_TENANT_ID}",
            client_credential=settings.GRAPH_CLIENT_SECRET,
        )
        result = app.acquire_token_for_client(scopes=[settings.GRAPH_SCOPE])
        token = result.get("access_token")
        if not token:
            raise ExternalServiceError("Unable to acquire Microsoft Graph access token")
        self._token = token
        return token

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        token = self._acquire_token()
        headers = kwargs.pop("headers", {})
        headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"})
        kwargs.setdefault("timeout", settings.GRAPH_TIMEOUT_SECONDS)
        async def send(client: httpx.AsyncClient) -> dict[str, Any]:
            response = await client.request(method, f"{self.base_url}{path}", headers=headers, **kwargs)
            if response.status_code == 404:
                raise ResourceNotFoundError(f"Graph resource not found: {path}")
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise ExternalServiceError(sanitize_error(exc)) from exc
            return response.json() if response.content else {"status": "success"}
        if self._client:
            return await send(self._client)
        async with httpx.AsyncClient() as client:
            return await send(client)

    async def get_user_by_upn(self, upn: str) -> dict[str, Any]:
        return await self._request("GET", f"/users/{upn}")

    async def reset_password(self, user_id_or_upn: str, temporary_password: str, force_change_next_sign_in: bool = True) -> dict[str, Any]:
        payload = {
            "passwordProfile": {
                "forceChangePasswordNextSignIn": force_change_next_sign_in,
                "password": temporary_password,
            }
        }
        return await self._request("PATCH", f"/users/{user_id_or_upn}", json=payload)

    async def update_user_profile(self, user_id_or_upn: str, updates: dict[str, Any]) -> dict[str, Any]:
        return await self._request("PATCH", f"/users/{user_id_or_upn}", json=remove_password_fields(updates))

    async def check_privileged_account(self, user_upn: str) -> dict[str, Any]:
        if not self.enabled:
            return {"is_privileged": False, "matched_roles": [], "matched_groups": []}
        user = await self.get_user_by_upn(user_upn)
        # Production improvement: query directory roles/group membership. Default deny is handled by policy where needed.
        privileged_hint = bool(user.get("assignedLicenses") and user_upn.lower().startswith(("admin", "svc")))
        return {"is_privileged": privileged_hint, "matched_roles": [], "matched_groups": []}
