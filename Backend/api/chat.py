import json
import asyncio
import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse, Response
from pydantic import BaseModel
from typing import List

from services.llm import LLMService
from db.database import save_message

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])

# Fixed session id for the desktop overlay's SSE stream. The rolling context
# window lives server-side in LLMService keyed by this id.
SSE_SESSION_ID = "default_sse_session"


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: List[ChatMessage]


@router.post("/chat/stream")
async def chat_stream(request: ChatRequest):
    """
    Accepts conversation history and streams text chunks back to the frontend using SSE.
    """
    if not request.messages:
        raise HTTPException(status_code=400, detail="Messages list cannot be empty.")

    # Extract the latest user message for the LLM engine.
    user_message = ""
    for msg in reversed(request.messages):
        if msg.role == "user":
            user_message = msg.content
            break

    if not user_message:
        raise HTTPException(status_code=400, detail="No user message found.")

    async def sse_generator():
        # Persist the user turn up front so history survives a crash mid-stream.
        try:
            await save_message(SSE_SESSION_ID, "user", user_message)
        except Exception as e:
            logger.error(f"Failed to persist user message: {e}")

        assistant_reply = ""
        cancelled = False
        try:
            async for chunk_str in LLMService.stream_response(SSE_SESSION_ID, user_message):
                chunk = json.loads(chunk_str)
                kind = chunk.get("type")

                if kind == "token":
                    assistant_reply += chunk["data"]
                    # Format as Server-Sent Events (SSE)
                    yield f"data: {json.dumps({'chunk': chunk['data']})}\n\n"
                elif kind == "error":
                    yield f"event: error\ndata: {json.dumps({'detail': chunk['data']})}\n\n"
                else:
                    # Agent telemetry: tool_start / tool_result / confirm. The
                    # overlay renders these as activity chips and, for `confirm`,
                    # an approve/deny prompt.
                    yield f"data: {json.dumps({'event': chunk})}\n\n"

            # Normal completion: persist the assistant turn.
            if assistant_reply:
                try:
                    await save_message(SSE_SESSION_ID, "assistant", assistant_reply)
                except Exception as e:
                    logger.error(f"Failed to persist assistant message: {e}")
        except asyncio.CancelledError:
            # Client disconnected abruptly. Silence the error and exit cleanly.
            cancelled = True
        except Exception as e:
            # Secure server-side logging
            logger.error(f"LLM Stream Error: {e}", exc_info=True)
            yield f"event: error\ndata: {json.dumps({'detail': 'An internal LLM connection error occurred.'})}\n\n"
        finally:
            if not cancelled:
                yield "event: done\ndata: {}\n\n"

    return StreamingResponse(sse_generator(), media_type="text/event-stream")





class ConfirmRequest(BaseModel):
    id: str
    approved: bool


@router.post("/confirm")
async def confirm_action(request: ConfirmRequest):
    """Answer a destructive-action confirmation raised mid-stream by the agent."""
    from services import confirm

    if not confirm.resolve(request.id, request.approved):
        raise HTTPException(
            status_code=404,
            detail="That confirmation is unknown or has already expired.",
        )
    return {"status": "ok", "approved": request.approved}


class DuckRequest(BaseModel):
    on: bool


@router.post("/duck")
async def duck_other_audio(request: DuckRequest):
    """Lower other apps' volume (YouTube in the browser, music) while TARS
    talks, or put it back. The overlay re-sends on=true every few seconds
    while it wants it; see services/ducking.py."""
    from services import ducking

    return await ducking.set_ducked(request.on)


@router.get("/spotify/callback")
async def spotify_callback(code: str = "", state: str = "", error: str = ""):
    """Where Spotify sends the browser after the user approves (or declines) TARS."""
    from fastapi.responses import HTMLResponse
    from services import spotify

    if error or not code:
        message, ok = f"Spotify login was cancelled ({error or 'no code'}).", False
    else:
        problem = await spotify.finish_login(code, state)
        message, ok = (problem, False) if problem else ("TARS is connected to Spotify.", True)
        if ok:
            asyncio.create_task(spotify.play_remembered())
    page = (
        "<!doctype html><meta charset=utf-8><title>TARS</title>"
        "<body style='background:#0b0b0d;color:#eee;font:16px system-ui;display:grid;"
        "place-items:center;height:90vh'><div style='text-align:center'>"
        f"<h2>{'Connected' if ok else 'Not connected'}</h2><p>{message}</p>"
        "<p style='color:#888'>You can close this tab.</p></div>"
    )
    return HTMLResponse(page, status_code=200 if ok else 400)


@router.get("/reminders/due")
async def reminders_due():
    """Polled by the overlay: reminders that just came due, each with the line
    TARS should say. A Windows notification goes up as well, in case nobody
    is near the speakers."""
    from services import reminders
    from services.tools.system import notify

    due = reminders.take_due()
    out = []
    for item in due:
        text = reminders.announcement(item)
        out.append({"id": item["id"], "kind": item["kind"], "text": text})
        try:
            await notify(title="TARS", message=text)
        except Exception as e:
            logger.debug("Reminder notification failed: %s", e)
    return {"due": out}


@router.post("/reset")
async def reset_conversation():
    """Clear the overlay session's rolling context."""
    LLMService.reset_session(SSE_SESSION_ID)
    return {"status": "ok"}


@router.get("/audio/tars-tts")
async def tars_tts(text: str):
    """
    Synthesize TARS voice with Kokoro and Pedalboard effects.
    """
    try:
        from services.tars_voice import generate_tars_speech
        # Synthesis is CPU-bound and takes hundreds of milliseconds. Called
        # directly it blocks the event loop, which stalls the reply's SSE
        # stream once per spoken sentence.
        wav_bytes = await asyncio.to_thread(generate_tars_speech, text)
        return Response(content=wav_bytes, media_type="audio/wav")
    except Exception as e:
        logger.error(f"Error generating TARS TTS: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
