import asyncio
import logging

from fastapi import APIRouter, UploadFile, File, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from services import voiceid
from services.transcription import TranscriptionService, _decode_wav
from services.tts import TTSService

logger = logging.getLogger(__name__)
router = APIRouter()

class SynthesizeRequest(BaseModel):
    text: str
    voice: str = "en-US-AriaNeural"

@router.post("/transcribe")
async def transcribe_audio(file: UploadFile = File(...), purpose: str = Query("command")):
    """Audio clip -> transcript, after two quick checks on the raw sound.

    purpose=wake     a clip the wake listener caught: the keyword spotter
                     listens for "hey TARS" by sound first.
    purpose=command  something said to TARS; while the user is teaching TARS
                     their voice, the clip goes to that instead.

    With a voiceprint saved, a clip that is clearly someone else (the TV,
    another person, TARS itself through the speakers) comes back empty.
    """
    try:
        content = await file.read()
        samples = _decode_wav(content)
        extra = {}
        if samples is not None:
            if purpose == "command" and voiceid.enrolling():
                step = await asyncio.to_thread(voiceid.add_enrollment_sample, samples)
                return {"transcript": "", "enroll": step}
            if purpose == "wake":
                hit = await asyncio.to_thread(voiceid.spot_wake, samples)
                if hit:
                    extra["wake"] = True
            who = await asyncio.to_thread(voiceid.check_speaker, samples)
            if who["verdict"] == "other":
                logger.info("Ignored a voice that isn't the user's (score %s)", who["score"])
                return {"transcript": "", "speaker": "other"}
            if extra.get("wake") and len(samples) < voiceid.RATE * 2.2:
                # Just "hey TARS": no words after it worth running Whisper for.
                logger.info("Heard the wake phrase (spotter)")
                return {"transcript": "", **extra}
        transcript = await TranscriptionService.transcribe_audio(content, file.filename or "")
        # Printed to the launcher's terminal only, so a missed "Hey TARS" can
        # be traced to what Whisper actually heard.
        logger.info("Heard: %r%s", transcript, " (spotter: wake)" if extra.get("wake") else "")
        return {"transcript": transcript, **extra}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/synthesize")
async def synthesize_audio(req: SynthesizeRequest):
    """
    Accepts text and returns a streaming audio response.
    """
    try:
        audio_stream = TTSService.synthesize(req.text, req.voice)
        return StreamingResponse(audio_stream, media_type="audio/mpeg")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
