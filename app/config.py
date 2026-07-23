from functools import lru_cache
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _split_csv(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value).split(",") if v.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    APP_NAME: str = "ServiceNow Cowork Automation API"
    ENVIRONMENT: str = "local"
    LOG_LEVEL: str = "INFO"
    DATABASE_URL: str = "sqlite+aiosqlite:///./cowork.db"

    COWORK_API_KEY: str = "local-test-key"

    SERVICENOW_INSTANCE_URL: str = "https://example.service-now.com"
    SERVICENOW_AUTH_MODE: str = "basic"
    SERVICENOW_USERNAME: str | None = None
    SERVICENOW_PASSWORD: str | None = None
    SERVICENOW_API_TOKEN: str | None = None
    SERVICENOW_TIMEOUT_SECONDS: float = 30.0

    SERVICE_BUS_ENABLED: bool = False
    SERVICE_BUS_CONNECTION_STRING: str | None = None
    SERVICE_BUS_QUEUE_NAME: str = "incident-automation-jobs"
    SERVICE_BUS_CATALOG_QUEUE_NAME: str = "dl-creation-jobs"

    # ===============================
    # Azure Automation Runbook (Exchange Online DL creation)
    # ===============================
    AUTOMATION_RUNBOOK_ENABLED: bool = False
    AUTOMATION_RUNBOOK_WEBHOOK_URL: str | None = None
    AUTOMATION_RUNBOOK_TIMEOUT_SECONDS: float = 30.0
    AUTOMATION_RUNBOOK_CALLBACK_API_KEY: str = "local-test-runbook-key"

    SERVICENOW_CATALOG_TASK_STATE_CLOSED_COMPLETE: str = "Closed Complete"

    DL_NAME_BLOCKED_KEYWORDS: list[str] | str = Field(
        default_factory=lambda: ["all-staff", "all staff", "everyone", "executives", "leadership", "all-employees"]
    )
    DL_MAX_MEMBERS_FOR_AUTOMATION: int = 50
    DL_APPROVAL_KEYWORDS_APPROVE: list[str] | str = Field(
        default_factory=lambda: ["approve", "approved", "go ahead", "proceed", "yes"]
    )
    DL_APPROVAL_KEYWORDS_REJECT: list[str] | str = Field(
        default_factory=lambda: ["reject", "rejected", "deny", "denied", "cancel"]
    )

    GRAPH_ENABLED: bool = False
    GRAPH_TENANT_ID: str | None = None
    GRAPH_CLIENT_ID: str | None = None
    GRAPH_CLIENT_SECRET: str | None = None
    GRAPH_SCOPE: str = "https://graph.microsoft.com/.default"
    GRAPH_TIMEOUT_SECONDS: float = 30.0

    MCP_ENABLED: bool = True

    # ===============================
    # Azure AI Foundry Hosted Agent
    # ===============================
    FOUNDRY_AGENT_ENABLED: bool = False
    FOUNDRY_AGENT_INVOCATIONS_URL: str | None = None

    # none   = local testing with http://localhost:8088/invocations
    # aad    = production with managed identity / DefaultAzureCredential
    # bearer = temporary testing with a manually provided token
    FOUNDRY_AGENT_AUTH_MODE: str = "aad"

    FOUNDRY_AGENT_BEARER_TOKEN: str | None = None
    FOUNDRY_AGENT_TOKEN_SCOPE: str = "https://ai.azure.com/.default"
    FOUNDRY_AGENT_TIMEOUT_SECONDS: float = 120.0
    FOUNDRY_AGENT_MIN_CONFIDENCE: float = 0.85
    FOUNDRY_AGENT_INCLUDE_KB_CONTEXT: bool = True
    FOUNDRY_AGENT_KB_CANDIDATE_LIMIT: int = 3

    AUTOMATION_ALLOWED_CATEGORIES: list[str] | str = Field(
        default_factory=lambda: ["access", "network", "software", "hardware"]
    )
    AUTOMATION_ALLOWED_ASSIGNMENT_GROUPS: list[str] | str = Field(
        default_factory=lambda: ["service-desk", "service desk", "it-support", "it support", ""]
    )
    AUTOMATION_BLOCKED_PRIORITIES: list[str] | str = Field(
        default_factory=lambda: ["1", "2"]
    )
    AUTOMATION_KB_CUSTOMER_SAFE_THRESHOLD: float = 0.85
    AUTOMATION_KB_INTERNAL_NOTE_THRESHOLD: float = 0.65

    SERVICENOW_STATE_NEW_VALUES: list[str] | str = Field(
        default_factory=lambda: ["New", "1", "new"]
    )
    SERVICENOW_STATE_AWAITING_USER: str = "Awaiting User"
    SERVICENOW_STATE_RESOLVED: str = "Resolved"
    SERVICENOW_RESOLUTION_CODE_AUTOMATION_PASSWORD_RESET: str = (
        "Solved by Automation - Password Reset"
    )
    SERVICENOW_RESOLUTION_CODE_AUTOMATION_PROFILE_UPDATE: str = (
        "Solved by Automation - Profile Updated"
    )
    SERVICENOW_RESOLUTION_CODE_KB_SELF_SERVICE: str = "Self-Service KB Provided"

    @field_validator(
        "AUTOMATION_ALLOWED_CATEGORIES",
        "AUTOMATION_ALLOWED_ASSIGNMENT_GROUPS",
        "AUTOMATION_BLOCKED_PRIORITIES",
        "SERVICENOW_STATE_NEW_VALUES",
        "DL_NAME_BLOCKED_KEYWORDS",
        "DL_APPROVAL_KEYWORDS_APPROVE",
        "DL_APPROVAL_KEYWORDS_REJECT",
        mode="before",
    )
    @classmethod
    def parse_csv(cls, value: Any) -> list[str]:
        return _split_csv(value)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()