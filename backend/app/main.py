import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from backend.app import data_folder
from backend.app.config import settings, BASE_DIR
from backend.app.database import init_db
from backend.app.services.storage_reconciler import StorageReconciler
from backend.app.services.batch_manager import BatchManager
from backend.app.services.document_indexer import start_background_reindex
from backend.app.routers import health
from backend.app.services.auth.accounts import retire_individual_admins
from backend.app.services.auth.middleware import HostGuardMiddleware, SecurityHeadersMiddleware

# Without this the root logger stays at WARNING and every logger.info
# (indexing, retrieval, grading and persistence timings) is dropped.
logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Two copies on one data folder would grade the same batches and damage the indexes
    if not data_folder.lock(settings.DATA_DIR):
        raise RuntimeError(f"Another copy of Satyank is using {settings.DATA_DIR}. Close it first.")
    # Initialize SQLite database on startup
    init_db()
    # Individual mode has no admins: accounts from earlier versions become teachers
    retire_individual_admins()
    # Reconcile persistent storage across SQLite, ChromaDB, BM25, and Uploads
    StorageReconciler.reconcile()
    # Continue ZIP batches that a restart interrupted
    BatchManager.resume_unfinished_batches()
    # Re-index documents an older text extraction indexed (waits for running batches)
    start_background_reindex()
    # The code judge: keep calibrations, re-queue jobs a restart interrupted, resume the queue
    _start_code_judge()
    # Timed tests: finish attempts whose time ran out and submit what they left behind
    from backend.app.services.attempts import sweeper
    sweeper.start()
    yield
    from backend.app.services.classroom import host as classroom_host
    classroom_host.stop()
    sweeper.stop()
    from backend.app.services.coding.queue import service as judge_service
    judge_service.stop()


def _start_code_judge():
    from backend.app.services.coding import calibration_store, submissions, validation  # noqa: F401 - registers job handlers
    from backend.app.services.coding.queue import service as judge_service

    calibration_store.install()
    judge_service.recover()
    judge_service.start_if_needed()

app = FastAPI(
    title="Satyank: An Explainable RAG-based Grading System",
    description="Local, single-user educational grading system following the Satyank Explainable RAG Architecture",
    version="1.0.0",
    lifespan=lifespan
)

# Refuse oversized uploads from their declared size, before the body is read. Endpoints
# also enforce their own (smaller) limits while streaming, which covers chunked uploads.
_MAX_REQUEST_BYTES = int(max(
    settings.MAX_DOCUMENT_UPLOAD_MB, settings.MAX_SUBMISSION_UPLOAD_MB, settings.MAX_BATCH_ZIP_MB
) * 1024 * 1024) + 1024 * 1024  # + 1 MB for form fields


@app.middleware("http")
async def limit_request_size(request: Request, call_next):
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > _MAX_REQUEST_BYTES:
        return JSONResponse(
            status_code=413,
            content={"detail": f"Upload is larger than the {_MAX_REQUEST_BYTES // (1024 * 1024)} MB limit."}
        )
    return await call_next(request)


# Enable CORS for local Vite frontend (added after the size check, so it wraps it)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://localhost:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_DIST = BASE_DIR / "frontend" / "dist"

# Added after CORS, so they wrap it: every response, refusals included, gets the headers,
# and a request for an unknown Host never reaches a route (DNS rebinding).
app.add_middleware(SecurityHeadersMiddleware, index_html=FRONTEND_DIST / "index.html",
                   https=bool(settings.TLS_CERT_FILE) or settings.BEHIND_PROXY)
app.add_middleware(HostGuardMiddleware)

from backend.app.routers import health, documents, assessments, grading, connections, auth, admin
from backend.app.routers import assignments, classes, coding, coding_assessments, coding_similarity, join, student
# Every router is served under /api (what the frontend calls) and, for existing scripts
# and tests, also without the prefix. The school sign-in callback is reached without
# the prefix: http://127.0.0.1:<port>/connections/<provider>/callback
# Each router guards its own routes (see services/auth/deps.py); health, auth and the
# school sign-in callback are the only ones open without signing in.
for _router in (health.router, auth.router, admin.classroom_router, admin.router, documents.router, assessments.router, grading.router,
                classes.router, join.router, assignments.router, student.router, coding_similarity.router, coding.router,
                coding_assessments.router,
                connections.callback_router, connections.router):
    app.include_router(_router)
    app.include_router(_router, prefix="/api")

if settings.SERVE_FRONTEND:
    # Mounted last, so every API route above still wins. Same origin as /api, so no CORS.
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
else:
    @app.get("/")
    def root():
        return {
            "name": "Satyank: An Explainable RAG-based Grading System API",
            "status": "online",
            "docs_url": "/docs",
            "health_url": "/health"
        }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host=settings.HOST, port=settings.PORT, reload=settings.DEBUG)
