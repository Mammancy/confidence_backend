from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config.settings import (
    get_settings,
    validate_production_cors_origins,
    validate_production_database_url,
    validate_production_debug,
    validate_production_jwt_secret,
)
from app.ai.startup_validation import validate_openai_startup_configuration
from app.database.session import close_db, init_db
from app.middleware.admin_authorization import AdminAuthorizationMiddleware
from app.middleware.request_observability import RequestObservabilityMiddleware
from app.routes.admin_dashboard import router as admin_dashboard_router
from app.routes.openai_diagnostic import router as openai_diagnostic_router
from app.routes.practice_room_ws import router as practice_room_ws_router
from app.routes.pronunciation import legacy_audio_router
from app.routes.voice_room_ws import router as voice_room_ws_router
from app.routes.router import api_router
from app.services.startup_validation import validate_smtp_startup_configuration
from app.utils.logging import configure_logging


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        validate_production_debug()
        validate_production_jwt_secret()
        validate_production_database_url()
        validate_production_cors_origins()
        validate_smtp_startup_configuration()
        await validate_openai_startup_configuration()
        await init_db()
        yield
    finally:
        await close_db()


def create_application() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.debug,
        lifespan=lifespan,
        docs_url="/docs" if settings.debug else None,
        redoc_url="/redoc" if settings.debug else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials="*" not in settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(AdminAuthorizationMiddleware)
    app.add_middleware(RequestObservabilityMiddleware)

    app.mount(
        "/static/admin",
        StaticFiles(directory=str(Path(__file__).resolve().parent / "static" / "admin")),
        name="static",
    )
    app.include_router(api_router, prefix=settings.api_v1_prefix)
    app.include_router(legacy_audio_router)
    app.include_router(practice_room_ws_router)
    app.include_router(voice_room_ws_router)
    app.include_router(admin_dashboard_router)
    app.include_router(openai_diagnostic_router)
    return app


app = create_application()
