from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.db.database import dispose_db, init_db
from app.mcp.server import router as mcp_router
from app.routes.agent_orchestration import router as agent_router
from app.routes.automation_callback import router as automation_callback_router
from app.routes.catalog_agent_orchestration import router as catalog_agent_router
from app.routes.catalog_webhook import router as catalog_webhook_router
from app.routes.cowork_tools import router as cowork_router
from app.routes.health import router as health_router
from app.routes.servicenow_webhook import router as servicenow_router
from app.utils.correlation import CorrelationIdMiddleware
from app.utils.logging import configure_logging, get_logger
from app.utils.sanitization import sanitize_error

logger = get_logger(__name__)


def create_app() -> FastAPI:
    configure_logging()

    app = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
    )

    app.add_middleware(CorrelationIdMiddleware)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        correlation_id = getattr(request.state, "correlation_id", None)

        logger.exception(
            "Unhandled API error",
            extra={"correlation_id": correlation_id},
        )

        return JSONResponse(
            status_code=500,
            content={
                "error": "internal_error",
                "message": sanitize_error(exc),
                "correlation_id": correlation_id,
            },
        )

    app.include_router(health_router)
    app.include_router(servicenow_router, prefix="/api/servicenow")
    app.include_router(catalog_webhook_router, prefix="/api/servicenow")
    app.include_router(cowork_router, prefix="/api/cowork")
    app.include_router(agent_router, prefix="/api")
    app.include_router(catalog_agent_router, prefix="/api")
    app.include_router(automation_callback_router, prefix="/api")
    app.include_router(mcp_router)

    @app.on_event("startup")
    async def startup() -> None:
        await init_db()

    @app.on_event("shutdown")
    async def shutdown() -> None:
        await dispose_db()

    return app


app = create_app()