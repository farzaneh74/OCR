from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestIDMiddleware
from app.db.session import _ensure_engine, _ensure_session_factory, check_db_connection
from app.models import Document, IngestBatch, Revision, User  # noqa: F401 — register with Base

settings = get_settings()
configure_logging()
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Naghshekhani assistant API %s starting (env=%s)", settings.app_version, settings.app_env)

    _ensure_engine()
    _ensure_session_factory()

    # Schema is owned by Alembic. `alembic upgrade head` runs in the container
    # entrypoint; creating tables here as well would let the two disagree.
    if not check_db_connection():
        log.error("PostgreSQL is unreachable — start it, then restart the API")

    try:
        from app.services.storage import ensure_bucket
        ensure_bucket()
        log.info("MinIO bucket %r ready", settings.minio_bucket)
    except Exception as exc:
        log.warning("MinIO not ready: %s", exc)

    if settings.graph_enabled:
        try:
            from app.services.graph import ensure_schema
            ensure_schema()
        except Exception as exc:
            log.warning("Neo4j not ready: %s", exc)

    _seed_superadmin()

    # The status page's checks: every service, once a minute, from here. See
    # app/services/health.py for why not a scheduler container of its own.
    checks = None
    if settings.service_checks_enabled:
        import asyncio
        from app.services.health import run_forever
        checks = asyncio.create_task(run_forever())
    yield
    if checks is not None:
        checks.cancel()
    log.info("Shutting down")


def _seed_superadmin() -> None:
    """Create the first superadmin, once, from an explicitly supplied password.

    This used to seed `admin` / `admin123` whenever the users table was empty.
    Two things were wrong with that. The credentials were well known to anyone
    who had seen this repository, and the trigger was `count() == 0` on every
    startup — so an operator who deleted all users to "start clean" silently
    got the default account back on the next restart.

    Now an empty users table with no BOOTSTRAP_ADMIN_PASSWORD set is a hard
    failure. Refusing to start is louder than a warning nobody reads, and the
    alternative is an archive protected by a password that is in a git history.
    """
    from app.core.security import hash_password

    db = _ensure_session_factory()()
    try:
        if db.query(User).count() > 0:
            return

        password = settings.bootstrap_admin_password
        if not password:
            raise RuntimeError(
                "The users table is empty and BOOTSTRAP_ADMIN_PASSWORD is not set, "
                "so there is no way to create the first account. Set it in .env "
                "(or run `python manage.py createsuperuser` against the database) "
                "and start the API again."
            )

        db.add(User(
            username=settings.bootstrap_admin_username,
            hashed_password=hash_password(password),
            full_name="مدیر سامانه",
            role="superadmin",
            is_active=True,
        ))
        db.commit()
        log.info("Seeded superadmin %r from BOOTSTRAP_ADMIN_PASSWORD",
                 settings.bootstrap_admin_username)
    finally:
        db.close()


def create_app() -> FastAPI:
    app = FastAPI(
        title="دستیار هوشمند نقشه‌خوانی — API",
        description=(
            "سامانه هوشمند پردازش و مدیریت نقشه‌های صنعتی\n\n"
            "Authentication is Bearer JWT — obtain a token from "
            "`POST /api/v1/auth/login`."
        ),
        version=settings.app_version,
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    # "*" together with allow_credentials=True is invalid per the CORS spec.
    # Starlette "helpfully" works around it by echoing whatever Origin the
    # request carried, which turns a wildcard into a credentialed allow for
    # every site the browser visits. Pick one: an explicit origin list keeps
    # credentials, a wildcard drops them.
    origins = [o.strip() for o in settings.cors_allowed_origins.split(",") if o.strip()]
    wildcard = origins == ["*"] or not origins
    if wildcard and settings.app_env != "development":
        log.warning(
            "CORS_ALLOWED_ORIGINS is '*' with APP_ENV=%s. Credentials are "
            "disabled for safety; set the panel's origin explicitly.",
            settings.app_env,
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if wildcard else origins,
        allow_credentials=not wildcard,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIDMiddleware)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "-")
        log.exception("Unhandled error [request_id=%s]: %s", request_id, exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error", "request_id": request_id},
        )

    app.include_router(api_router)

    @app.get("/health", tags=["system"])
    def health() -> JSONResponse:
        # 503, not 200-with-a-sad-body. The compose healthcheck is `curl -fsS`,
        # which only fails on a non-2xx status, so returning 200 here marked the
        # container healthy while every request 500'd on an unreachable database.
        ok = check_db_connection()
        return JSONResponse(
            status_code=status.HTTP_200_OK if ok else status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "ok" if ok else "degraded",
                     "db": "ok" if ok else "unreachable",
                     "version": settings.app_version},
        )

    return app


app = create_app()
