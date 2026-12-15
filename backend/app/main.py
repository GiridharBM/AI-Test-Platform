import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse

from app.api.projects import router as projects_router
from app.core.logging import configure_logging
from app.models.readiness import ReadinessReport
from app.services.readiness import check_readiness

configure_logging()

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # M17-B: register the explicitly configured inference provider, if any.
    # No-op while ATP_LLM_ENABLED is false (default). Never breaks boot and
    # never wires pipeline stages: stage flags stay off until M17-C.
    try:
        from app.inference.registration import maybe_register_configured_provider

        maybe_register_configured_provider()
    except Exception:
        logger.exception("inference startup registration failed")
    yield


app = FastAPI(title="AI Test Platform", lifespan=_lifespan)

app.include_router(projects_router)

logger.info("app.started", extra={
    "fields": {"event": "app_started", "service": "ai-test-platform"},
})

_STATIC_DIR = Path(__file__).resolve().parent / "static"


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "ai-test-platform"}


@app.get("/ready")
def ready(response: Response) -> ReadinessReport:
    report = ReadinessReport(**check_readiness())
    if report.status != "ready":
        response.status_code = 503
    return report


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(_STATIC_DIR / "index.html")
