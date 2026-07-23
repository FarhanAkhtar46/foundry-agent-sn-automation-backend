import json
from typing import Any

from app.config import settings
from app.services.exceptions import ExternalServiceDisabledError, ExternalServiceError


class ServiceBusClient:
    async def send_incident_job(self, job_id: str, incident_sys_id: str, correlation_id: str) -> dict[str, Any]:
        if not settings.SERVICE_BUS_ENABLED:
            return {"status": "disabled", "message": "Service Bus disabled for local/dev"}
        if not settings.SERVICE_BUS_CONNECTION_STRING:
            raise ExternalServiceDisabledError("Service Bus connection string is missing")
        try:
            from azure.servicebus.aio import ServiceBusClient as AzureServiceBusClient
            from azure.servicebus import ServiceBusMessage
        except Exception as exc:  # pragma: no cover - dependency issue only
            raise ExternalServiceError("azure-servicebus package is not available") from exc
        body = json.dumps({"job_id": job_id, "incident_sys_id": incident_sys_id, "correlation_id": correlation_id})
        message = ServiceBusMessage(body, message_id=f"{incident_sys_id}:automation", correlation_id=correlation_id)
        async with AzureServiceBusClient.from_connection_string(settings.SERVICE_BUS_CONNECTION_STRING) as client:
            sender = client.get_queue_sender(settings.SERVICE_BUS_QUEUE_NAME)
            async with sender:
                await sender.send_messages(message)
        return {"status": "sent", "message_id": f"{incident_sys_id}:automation"}

    async def send_catalog_task_job(
        self,
        job_id: str,
        task_sys_id: str,
        ritm_sys_id: str | None,
        correlation_id: str,
        dl_request: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not settings.SERVICE_BUS_ENABLED:
            return {"status": "disabled", "message": "Service Bus disabled for local/dev"}
        if not settings.SERVICE_BUS_CONNECTION_STRING:
            raise ExternalServiceDisabledError("Service Bus connection string is missing")
        try:
            from azure.servicebus.aio import ServiceBusClient as AzureServiceBusClient
            from azure.servicebus import ServiceBusMessage
        except Exception as exc:  # pragma: no cover - dependency issue only
            raise ExternalServiceError("azure-servicebus package is not available") from exc
        body = json.dumps({
            "job_type": "dl_creation",
            "job_id": job_id,
            "task_sys_id": task_sys_id,
            "ritm_sys_id": ritm_sys_id,
            "correlation_id": correlation_id,
            "dl_request": dl_request or {},
        })
        message = ServiceBusMessage(body, message_id=f"{task_sys_id}:dl_creation", correlation_id=correlation_id)
        async with AzureServiceBusClient.from_connection_string(settings.SERVICE_BUS_CONNECTION_STRING) as client:
            sender = client.get_queue_sender(settings.SERVICE_BUS_CATALOG_QUEUE_NAME)
            async with sender:
                await sender.send_messages(message)
        return {"status": "sent", "message_id": f"{task_sys_id}:dl_creation"}
