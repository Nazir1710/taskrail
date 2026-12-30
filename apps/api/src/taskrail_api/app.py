"""Application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version

from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware

from taskrail_api.access import AuthenticationMiddleware, Authenticator
from taskrail_api.change_feed import ChangeFeed
from taskrail_api.credential_routes import credentials_router, session_router
from taskrail_api.dashboard_routes import dashboard_router
from taskrail_api.errors import install_error_handlers
from taskrail_api.limits import Admission, RateLimiter
from taskrail_api.metrics import ApiMetrics
from taskrail_api.middleware import (
    BodyLimitMiddleware,
    CrossSiteMiddleware,
    RequestContextMiddleware,
)
from taskrail_api.routes import (
    Readiness,
    dead_letters_router,
    health_router,
    jobs_router,
    workers_router,
)
from taskrail_api.schedule_routes import schedules_router
from taskrail_api.settings import ApiSettings
from taskrail_api.workflow_routes import workflow_definitions_router, workflow_runs_router
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.manifest import MANIFEST
from taskrail_core.persistence.engine import create_engine, create_session_factory
from taskrail_core.telemetry.pool import PoolCollector
from taskrail_core.telemetry.server import new_registry, operations_server


def create_app(settings: ApiSettings, manifest: TaskManifest = MANIFEST) -> FastAPI:
    # Connections open lazily, so the process can start and report "live" without a database.
    engine = create_engine(settings, application_name="taskrail-api")
    sessions = create_session_factory(engine)
    feed = ChangeFeed(
        sessions, poll_seconds=settings.sse_poll_seconds, max_listeners=settings.sse_max_streams
    )
    registry = new_registry()
    registry.register(PoolCollector(engine))
    metrics = ApiMetrics(registry, open_streams=lambda: feed.listeners)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # /health/live and /health/ready say how the API is; this listener only has metrics.
        with operations_server(settings, registry, healthy=lambda: True):
            yield
        await engine.dispose()

    app = FastAPI(
        title="TaskRail API",
        version=version("taskrail-api"),
        lifespan=lifespan,
        # Without a configured path these would be public pages. See ApiSettings.api_docs.
        docs_url="/docs" if settings.api_docs else None,
        openapi_url="/openapi.json" if settings.api_docs else None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        # A client that followed one would repeat its request, and its credential, elsewhere.
        redirect_slashes=False,
        # FastAPI's own instrumentation joins the trace that a caller names and records query
        # strings and exception messages. RequestContextMiddleware does what is needed.
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
    )
    app.state.settings = settings
    app.state.manifest = manifest
    app.state.sessions = sessions
    app.state.readiness = Readiness(sessions)
    app.state.feed = feed
    app.state.metrics = metrics
    app.state.authenticator = Authenticator(sessions, settings)
    app.state.admission = Admission(settings.max_waiting_jobs)
    app.state.sign_in_limiter = RateLimiter(
        per_second=settings.sign_in_attempts_per_minute / 60,
        burst=max(1, settings.sign_in_attempts_per_minute),
    )

    install_error_handlers(app)
    # The last middleware added runs first, so every rejection already has a request id, and
    # nothing reads a body before the caller is known.
    app.add_middleware(BodyLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(
        AuthenticationMiddleware,
        limiter=RateLimiter(
            per_second=settings.rate_limit_per_second,
            burst=max(1, round(2 * settings.rate_limit_per_second)),
        ),
        metrics=metrics,
    )
    app.add_middleware(CrossSiteMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.api_allowed_hosts))
    app.add_middleware(RequestContextMiddleware, metrics=metrics)
    app.include_router(health_router)
    app.include_router(session_router)
    app.include_router(credentials_router)
    app.include_router(jobs_router)
    app.include_router(dead_letters_router)
    app.include_router(schedules_router)
    app.include_router(workflow_definitions_router)
    app.include_router(workflow_runs_router)
    app.include_router(workers_router)
    app.include_router(dashboard_router)
    return app
