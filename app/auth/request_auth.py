from fastapi import Header, HTTPException, status

from app.config import settings


def validate_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not x_api_key or x_api_key != settings.COWORK_API_KEY:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_api_key")


def validate_runbook_callback_key(x_api_key: str | None = Header(default=None)) -> None:
    if not x_api_key or x_api_key != settings.AUTOMATION_RUNBOOK_CALLBACK_API_KEY:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_api_key")
