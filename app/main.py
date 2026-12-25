"""
Wave - FastAPI Application Entry Point
Main application setup with CORS, static files, lifespan, and route registration.
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from bson.errors import InvalidId
from app.config import settings
from app.database import database
from app.tasks import shutdown_background_tasks, run_background, warm_home_feed_cache
from app.services.http_client import close_http_clients
from app.services.telemetry_service import classify_platform, telemetry
from app.utils.cache import health_cache
from app.utils.security import extract_telemetry_identity, get_client_ip
import logging
import mimetypes
import os
import time

# Ensure modern image MIME types are registered across macOS/Linux containers
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/avif", ".avif")

# Configure logging
log_level = logging.DEBUG if settings.debug else logging.INFO
logging.basicConfig(
    level=log_level,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
    force=True,
)

# Silence noisy third-party loggers (PyMongo heartbeat floods, passlib, httpx connection traces)
NOISY_LOGGERS = [
    "pymongo",
    "pymongo.topology",
    "pymongo.serverSelection",
    "pymongo.connection",
    "pymongo.command",
    "passlib",
    "urllib3",
    "asyncio",
    "httpcore",
    "httpx",
    "watchfiles",
    "botocore",
    "boto3",
    "s3transfer",
    "pytubefix",
]
for logger_name in NOISY_LOGGERS:
    logging.getLogger(logger_name).setLevel(logging.WARNING)

logger = logging.getLogger("wave")
logging.getLogger("app").setLevel(log_level)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: startup and shutdown events."""
    # === STARTUP ===
    logger.info("🎵 Starting Wave Music App...")
    logger.info(f"   Version: {settings.app_version}")
    logger.info(f"   Debug: {settings.debug}")
    if settings.jwt_secret_is_ephemeral:
        logger.warning("⚠️ SECURITY WARNING: JWT_SECRET_KEY is unset or placeholder; using an ephemeral runtime secret. Set a strong random JWT_SECRET_KEY in .env for persistent sessions.")

    # Connect to MongoDB
    try:
        await database.connect()
        # Pre-warm home feed and Backblaze B2 L1 index in background (non-blocking)
        await run_background(warm_home_feed_cache, database.db)
        from app.services.b2_cache_service import warm_b2_l1_index
        await run_background(warm_b2_l1_index, database.db)
    except Exception as e:
        logger.warning(
            f"⚠️ MongoDB connection failed on startup: {e}\n"
            f"   Please ensure 0.0.0.0/0 is added to MongoDB Atlas Network Access."
        )

    await telemetry.start()

    logger.info(
        f"🚀 Wave is ready at "
        f"http://{settings.host}:{settings.port}"
    )

    yield  # Application is running

    # === SHUTDOWN ===
    logger.info("🛑 Shutting down Wave...")
    try:
        await telemetry.stop()
    except Exception as e:
        logger.debug(f"Telemetry shutdown: {e}")
    try:
        await shutdown_background_tasks(timeout=2.0)
    except Exception as e:
        logger.debug(f"Background task shutdown: {e}")

    await database.disconnect()
    try:
        from app.services.storage_service import close_storage_client
        close_storage_client()
    except Exception:
        pass
    try:
        await close_http_clients()
    except Exception as e:
        logger.debug(f"HTTP clients shutdown: {e}")
    logger.info("👋 Wave stopped gracefully")


# Create FastAPI application
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="🎵 Wave — Your Personal Music Streaming App",
    lifespan=lifespan,
    docs_url="/docs" if settings.debug else None,
    redoc_url="/redoc" if settings.debug else None,
)

# CORS Middleware — allow frontend to communicate with backend
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Range", "Accept-Ranges", "Content-Length", "Content-Type", "Accept-Encoding"],
)

# --- API Routes ---
from app.routes import auth, search, stream, playlist, history, lyrics, recommendations, artists, songs, extract, cast, providers, siug, pair, ops, storage
app.include_router(auth.router)
app.include_router(search.router)
app.include_router(stream.router)
app.include_router(playlist.router)
app.include_router(history.router)
app.include_router(lyrics.router)
app.include_router(recommendations.router)
app.include_router(artists.router)
app.include_router(songs.router)
app.include_router(extract.router)
app.include_router(cast.router)
app.include_router(providers.router)
app.include_router(siug.router)
app.include_router(pair.router)
app.include_router(ops.router)
app.include_router(ops.telemetry_router)
app.include_router(storage.router)

# Health check endpoint (supports both GET and HEAD for Render / UptimeRobot / cron monitors)
@app.api_route("/api/health", methods=["GET", "HEAD"], tags=["System"])
async def health_check():
    """Health check endpoint to verify the server and database are running."""
    cached = health_cache.get("health")
    if cached is not None:
        return cached

    db_status = "disconnected"
    if database.client is not None:
        try:
            await database.client.admin.command("ping")
            db_status = "connected"
        except Exception:
            db_status = "disconnected"

    result = {
        "status": "healthy",
        "app": settings.app_name,
        "version": settings.app_version,
        "database": db_status,
    }
    health_cache.set("health", result, ttl=5.0)
    return result


# Global exception handler for invalid MongoDB ObjectIds
@app.exception_handler(InvalidId)
async def invalid_id_handler(request: Request, exc: InvalidId):
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"detail": "Invalid resource ID format"},
    )


# No-cache middleware for static frontend assets, SPA HTML, and private user API endpoints
_NO_STORE_API_PREFIXES = ("/api/auth/", "/api/pair/", "/api/playlists", "/api/history", "/api/extract/history", "/api/ops/", "/api/storage/")


@app.middleware("http")
async def no_cache_static_middleware(request: Request, call_next):
    path = request.url.path
    t0 = time.perf_counter()
    status_code = 500
    error_detail = None
    bytes_out = 0
    response = None

    telemetry.begin_request()
    try:
        response = await call_next(request)
        status_code = response.status_code
        cl = response.headers.get("content-length")
        if cl and cl.isdigit():
            bytes_out = int(cl)
        elif status_code >= 400:
            raw_body = getattr(response, "body", None)
            if isinstance(raw_body, (bytes, bytearray)) and raw_body:
                error_detail = raw_body[:240].decode("utf-8", errors="ignore")
    except Exception as exc:
        error_detail = f"{type(exc).__name__}: {str(exc)[:180]}"
        raise
    finally:
        duration_ms = (time.perf_counter() - t0) * 1000.0
        telemetry.end_request()
        uid, uname = extract_telemetry_identity(request)
        ua = request.headers.get("user-agent", "")
        telemetry.record_http_request(
            method=request.method,
            path=path,
            status_code=status_code,
            duration_ms=duration_ms,
            bytes_out=bytes_out,
            user_id=uid,
            username=uname,
            client_ip=get_client_ip(request),
            user_agent=ua,
            platform=classify_platform(ua, path, request.headers),
            error_detail=error_detail,
            query_preview=request.url.query,
        )

    is_private_provider_api = path == "/api/providers" or (
        path.startswith("/api/providers/") and not path.startswith("/api/providers/cover/")
    )
    is_versioned_static = path.startswith("/static/") and bool(request.query_params.get("v"))
    is_static_media = path.startswith(("/static/assets/", "/static/icons/"))
    is_static_or_spa = path.startswith("/static/") or path in (
        "/",
        "/tv",
        "/monitor",
        "/index.html",
        "/frontend/index.html",
        "/sw.js",
        "/manifest.json",
    )
    if is_versioned_static:
        response.headers["Cache-Control"] = "public, max-age=3600, stale-while-revalidate=86400"
    elif is_static_media:
        response.headers["Cache-Control"] = "public, max-age=86400, stale-while-revalidate=604800"
    elif is_static_or_spa:
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    elif path.startswith(_NO_STORE_API_PREFIXES) or is_private_provider_api:
        response.headers.setdefault("Cache-Control", "no-cache, no-store, must-revalidate, max-age=0")
        response.headers.setdefault("Pragma", "no-cache")
        response.headers.setdefault("Expires", "0")
    if path == "/monitor" or path.startswith("/api/ops/"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        response.headers["X-Frame-Options"] = "DENY"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


# --- Static Files & Frontend Serving ---
# Serve the frontend directory as static files
frontend_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "frontend")

if os.path.exists(frontend_dir):
    # Serve static assets (CSS, JS, images)
    app.mount(
        "/static",
        StaticFiles(directory=frontend_dir),
        name="static",
    )

    # Serve index.html for the root path (SPA) and fallback paths
    @app.get("/", include_in_schema=False)
    @app.get("/frontend/index.html", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    async def serve_frontend():
        """Serve the frontend SPA."""
        index_path = os.path.join(frontend_dir, "index.html")
        if os.path.exists(index_path):
            return FileResponse(
                index_path,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )
        return {"message": "🎵 Wave API is running. Frontend not found."}

    @app.get("/tv", include_in_schema=False)
    async def serve_tv_receiver():
        """Serve the Wave TV / External App Receiver UI."""
        tv_path = os.path.join(frontend_dir, "tv.html")
        if os.path.exists(tv_path):
            return FileResponse(
                tv_path,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )
        return JSONResponse({"detail": "TV Receiver not found"}, status_code=status.HTTP_404_NOT_FOUND)

    @app.get("/manifest.json", include_in_schema=False)
    async def serve_manifest():
        """Serve web manifest."""
        manifest_path = os.path.join(frontend_dir, "manifest.json")
        if os.path.exists(manifest_path):
            return FileResponse(manifest_path, media_type="application/manifest+json")
        return JSONResponse({"detail": "Manifest not found"}, status_code=status.HTTP_404_NOT_FOUND)

    @app.get("/sw.js", include_in_schema=False)
    async def serve_service_worker():
        """Serve service worker."""
        sw_path = os.path.join(frontend_dir, "sw.js")
        if os.path.exists(sw_path):
            return FileResponse(sw_path, media_type="application/javascript")
        return JSONResponse({"detail": "Service worker not found"}, status_code=status.HTTP_404_NOT_FOUND)
else:
    @app.get("/", include_in_schema=False)
    async def root():
        """Root endpoint when frontend is not yet built."""
        return {
            "message": "🎵 Wave API is running",
            "docs": "/docs",
            "health": "/api/health",
        }
