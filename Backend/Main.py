from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
import asyncio
import logging
import os
import uvicorn

from config import settings
from db.database import init_db
from middleware.auth import TokenAuthMiddleware, init_token
from middleware.error_handler import global_exception_handler
from middleware.rate_limiter import rate_limiter_middleware

# Routers
from api.chat import router as chat_router
from api.router import api_router

logging.basicConfig(level=logging.INFO)


class _QuietPolls(logging.Filter):
    """Keep the overlay's every-few-seconds polls out of the terminal."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not ('"GET /health ' in msg or '"GET /api/v1/reminders/due ' in msg)


logging.getLogger("uvicorn.access").addFilter(_QuietPolls())


async def _warm_up() -> None:
    """Load the TTS voice and (for local models) the LLM before they're needed."""
    try:
        from services.tars_voice import generate_tars_speech

        await asyncio.to_thread(generate_tars_speech, "Online.")
        logging.info("Voice warmed up")
    except Exception as e:  # no voice files: TTS falls back in the overlay
        logging.warning("Voice warm-up skipped: %s", e)
    from services import voiceid

    await asyncio.to_thread(voiceid.warm_up)
    if settings.LLM_PROVIDER == "ollama":
        try:
            from services.llm import LLMEngine

            engine = LLMEngine._get_instance()
            await engine.client.chat.completions.create(
                model=engine.model,
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=1,
                **engine.extra_args,
            )
            logging.info("Model %s loaded", engine.model)
        except Exception as e:
            logging.warning("Model warm-up skipped: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: issue this run's auth token (see middleware/auth.py), then
    # initialize the SQLite database.
    init_token()
    await init_db()
    from services import ducking

    await ducking.restore_leftover()  # browser left turned down by a killed run
    # Load the voice and the model now, in the background, rather than on the
    # first reply: a cold voice adds ~10 s and a cold model several more to
    # whatever the user asks first.
    app.state.warm_up = asyncio.create_task(_warm_up())  # keep a reference
    yield
    # Shutdown: release tool-owned resources (the Playwright browser holds a
    # real Chromium process that would otherwise outlive the server).
    try:
        from services import ducking

        await ducking.set_ducked(False)  # never leave the user's music turned down
    except Exception as e:
        logging.warning("Volume restore failed: %s", e)
    try:
        from services.tools import shutdown as shutdown_tools

        await shutdown_tools()
    except Exception as e:
        logging.warning("Tool shutdown failed: %s", e)


app = FastAPI(
    title="TARS Backend",
    description="Backend for the TARS cross-platform desktop AI assistant",
    version="1.0.0",
    lifespan=lifespan,
)

# Token auth. Added BEFORE CORS so CORS wraps it: a 401 still carries CORS
# headers, so the overlay can read the error instead of seeing an opaque
# network failure. (Starlette runs the last-added middleware outermost.)
app.add_middleware(TokenAuthMiddleware)

# CORS Middleware (allow the local frontend to connect). Origins stay open on
# purpose: the token above is what keeps other web pages out, and the overlay's
# origin differs between dev (http://localhost:5173) and packaged builds
# (file://, which sends Origin: null).
# allow_credentials must be False when allow_origins is "*", otherwise the
# combination is rejected by browsers per the CORS spec. We don't use cookies,
# so credentials aren't needed anyway.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add global error handler
app.add_exception_handler(Exception, global_exception_handler)

# Add rate limiter middleware
app.middleware("http")(rate_limiter_middleware)

# Include API routers.
# chat_router  -> live SSE + audio endpoints the desktop app actually calls.
# api_router   -> versioned REST/WebSocket stack (chat, stream, audio) with DB
#                 persistence. Both mount under /api with distinct paths.
app.include_router(chat_router, prefix="/api/v1")
app.include_router(api_router, prefix="/api")


@app.get("/health")
async def health_check():
    return {
        "status": "ok",
        "provider": settings.LLM_PROVIDER,
        "model": settings.LLM_MODEL,
    }


if __name__ == "__main__":
    # Bind to loopback by default so the assistant (which can execute local
    # shell commands via tools) is never exposed to the LAN. Override with the
    # HOST env var only if you understand the risk.
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", 8000))

    # Reload is OFF by default, and this is load-bearing rather than a
    # preference. Pending tool confirmations live in memory in services.confirm:
    # the SSE stream parks a future there and the /confirm POST resolves it. A
    # reload mid-turn (or a second worker) puts those two halves in different
    # processes, and every confirmation fails with "unknown or expired".
    #
    # For the same reason: never run this with --workers greater than 1.
    reload = os.environ.get("TARS_RELOAD") == "1"
    if reload:
        logging.warning(
            "TARS_RELOAD=1: auto-reload is on. Tool confirmations will break if a "
            "reload lands mid-request."
        )

    uvicorn.run("Main:app", host=host, port=port, reload=reload, workers=1)
