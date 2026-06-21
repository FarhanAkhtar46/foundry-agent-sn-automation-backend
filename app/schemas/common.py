from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    error: str
    message: str
    correlation_id: str | None = None


class StatusResponse(BaseModel):
    status: str
    correlation_id: str | None = None
