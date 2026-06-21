from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from azure.identity import DefaultAzureCredential

from app.config import settings
from app.schemas.foundry_agent import AgentDecision, FoundryAgentInvocationResponse
from app.services.exceptions import ExternalServiceDisabledError, ExternalServiceError
from app.utils.sanitization import sanitize_error

logger = logging.getLogger(__name__)


class FoundryAgentClient:
    """
    Calls Azure AI Foundry Hosted Agent /invocations endpoint.

    Auth modes:
    - none   : local testing, for http://localhost:8088/invocations
    - aad    : production, using DefaultAzureCredential / managed identity
    - bearer : temporary testing with a manually provided token
    """

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.enabled = settings.FOUNDRY_AGENT_ENABLED
        self.endpoint = (settings.FOUNDRY_AGENT_INVOCATIONS_URL or "").strip()
        self.auth_mode = settings.FOUNDRY_AGENT_AUTH_MODE.lower().strip()
        self.timeout = settings.FOUNDRY_AGENT_TIMEOUT_SECONDS
        self.token_scope = settings.FOUNDRY_AGENT_TOKEN_SCOPE
        self.static_bearer_token = settings.FOUNDRY_AGENT_BEARER_TOKEN
        self._client = client
        self._credential: DefaultAzureCredential | None = None

    async def invoke(
        self,
        incident_context: dict[str, Any],
    ) -> FoundryAgentInvocationResponse:
        if not self.enabled:
            raise ExternalServiceDisabledError("Foundry agent integration is disabled")

        if not self.endpoint:
            raise ExternalServiceDisabledError(
                "FOUNDRY_AGENT_INVOCATIONS_URL is missing"
            )

        headers = await self._headers()

        async def send(client: httpx.AsyncClient) -> FoundryAgentInvocationResponse:
            response = await client.post(
                self.endpoint,
                headers=headers,
                # Backend-controlled /jobs/process needs decision-only mode.
                # The hosted agent can also run end-to-end when Azure Function calls it
                # directly with incident_sys_id; do not trigger that mode from here.
                json={"incidentContext": incident_context, "decision_only": True},
                timeout=self.timeout,
            )

            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                logger.exception("Foundry agent invocation failed")
                raise ExternalServiceError(sanitize_error(exc)) from exc

            data = response.json() if response.content else {}

            if not isinstance(data, dict):
                raise ExternalServiceError(
                    "Foundry agent returned a non-object JSON response"
                )

            if data.get("success") is False:
                return FoundryAgentInvocationResponse(
                    success=False,
                    error=str(data.get("error") or "foundry_agent_failed"),
                    details=data.get("details"),
                )

            decision_payload = data.get("decision") or data

            try:
                decision = AgentDecision.model_validate(decision_payload)
            except Exception as exc:
                raise ExternalServiceError(
                    f"Foundry agent returned invalid decision schema: {sanitize_error(exc)}"
                ) from exc

            return FoundryAgentInvocationResponse(
                success=True,
                decision=decision,
            )

        if self._client:
            return await send(self._client)

        async with httpx.AsyncClient() as client:
            return await send(client)

    async def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        if self.auth_mode == "none":
            return headers

        if self.auth_mode == "bearer":
            if not self.static_bearer_token:
                raise ExternalServiceDisabledError(
                    "FOUNDRY_AGENT_BEARER_TOKEN is required when FOUNDRY_AGENT_AUTH_MODE=bearer"
                )

            headers["Authorization"] = f"Bearer {self.static_bearer_token}"
            return headers

        if self.auth_mode == "aad":
            token = await self._aad_token()
            headers["Authorization"] = f"Bearer {token}"
            return headers

        raise ExternalServiceDisabledError(
            "Invalid FOUNDRY_AGENT_AUTH_MODE. Use none, aad, or bearer."
        )

    async def _aad_token(self) -> str:
        if self._credential is None:
            self._credential = DefaultAzureCredential()

        token = await asyncio.to_thread(
            self._credential.get_token,
            self.token_scope,
        )

        return token.token