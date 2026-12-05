import io
import os
import time
import asyncio
import tempfile
import logging

import numpy as np

from config import settings

logger = logging.getLogger(__name__)

# Load the model once at import and keep it in memory. Shared by the HTTP
# transcription endpoint, the /audio/listen command capture, and the wake-word
# VoiceEngine — all local, nothing leaves the machine.
#
# Import is guarded: faster-whisper pulls in native libs (PyAV/ffmpeg) that can
# be missing or architecture-mismatched on some machines. A broken STT install
# must not take down the whole backend — it just disables voice features.
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

# The model downloads into the project's models/whisper folder rather than the
# Hugging Face cache under the user profile, so it stays with the project.
WHISPER_DIR = os.path.join(ROOT, "models", "whisper")
# Hugging Face also writes housekeeping files (download caches, telemetry
# state) under ~/.cache/huggingface on every start; keep those here too. Must
# be set before faster_whisper imports huggingface_hub.
os.environ.setdefault("HF_HOME", os.path.join(ROOT, "models", "hf"))
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# GPU: faster-whisper needs the CUDA 12 runtime and cuBLAS. The portable Ollama
# in this project already ships exactly those, so borrow them rather than
# installing the CUDA toolkit. The GPU compiles its kernels on first use and
# caches them; keep that cache in the project too, not under AppData.
_OLLAMA_CUDA = os.path.join(ROOT, "ollama", "lib", "ollama", "cuda_v12")
if os.name == "nt" and os.path.isdir(_OLLAMA_CUDA):
    os.add_dll_directory(_OLLAMA_CUDA)
    os.environ["PATH"] = _OLLAMA_CUDA + os.pathsep + os.environ.get("PATH", "")
os.environ.setdefault("CUDA_CACHE_PATH", os.path.join(ROOT, "models", "cuda-cache"))
os.environ.setdefault("CUDA_CACHE_MAXSIZE", str(1 << 30))

WHISPER_RATE = 16000

# Biases decoding toward spelling the wake word "TARS" instead of "Tarz",
# "tars" or nothing at all. Cheap, and it matters most with accents.
HOTWORDS = "TARS"


def _load_model():
    """Whisper on the GPU if possible, else the CPU. Warmed up before use."""
    from faster_whisper import WhisperModel

    attempts = []
    if settings.WHISPER_DEVICE in ("auto", "cuda"):
        attempts.append(("cuda", "int8_float16"))
    if settings.WHISPER_DEVICE in ("auto", "cpu"):
        attempts.append(("cpu", "int8"))

    for device, compute_type in attempts:
        try:
            t = time.time()
            model = WhisperModel(
                settings.WHISPER_MODEL,
                device=device,
                compute_type=compute_type,
                download_root=WHISPER_DIR,
            )
            # The first transcription compiles GPU kernels (up to ~20 s the
            # very first time, then cached). Pay that now, not on the user's
            # first "Hey TARS".
            segments, _ = model.transcribe(np.zeros(WHISPER_RATE, dtype=np.float32), beam_size=1)
            list(segments)
            logger.info(
                "Whisper %s ready on %s in %.1fs", settings.WHISPER_MODEL, device, time.time() - t
            )
            return model
        except Exception as e:
            logger.warning("Whisper on %s unavailable (%s)", device, e)
    return None


whisper_model = None
try:
    whisper_model = _load_model()
except Exception as e:
    logger.error(f"Whisper/faster-whisper unavailable, voice features disabled: {e}")
if whisper_model is None:
    logger.error("No Whisper model could be loaded; voice features disabled.")


def _run(source) -> str:
    segments, _info = whisper_model.transcribe(
        source,
        beam_size=5,
        hotwords=HOTWORDS,
        # Carrying text across windows is what makes Whisper loop the same
        # sentence over and over on noisy audio. Clips here are short anyway.
        condition_on_previous_text=False,
    )
    return " ".join(segment.text for segment in segments).strip()


def transcribe_sync(audio_bytes: bytes, suffix: str = ".wav") -> str:
    """
    Transcribe audio bytes locally with faster-whisper.
    Synchronous — safe to call from worker threads (the VoiceEngine loop).

    `suffix` must match the actual container. The overlay records webm/opus
    (MediaRecorder's only reliable format in Chromium), and writing that to a
    file named .wav makes ffmpeg pick the wrong demuxer and return nothing.
    """
    if not whisper_model:
        return ""

    # WAV (what the overlay and the wake-word loop send) is decoded here
    # directly. faster-whisper's own decoder goes through PyAV, and PyAV 19
    # removed an argument faster-whisper 1.2 still passes, which made every
    # transcription fail. Other formats still take the PyAV path below.
    samples = _decode_wav(audio_bytes)
    if samples is not None:
        try:
            return _run(samples)
        except Exception as e:
            logger.error(f"Transcription error: {e}")
            return ""

    tmp_path = None
    try:
        # faster-whisper expects a path or file-like object.
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name
        return _run(tmp_path)
    except Exception as e:
        logger.error(f"Transcription error: {e}")
        return ""
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _decode_wav(audio_bytes: bytes):
    """WAV bytes -> mono float32 at 16 kHz, or None if this isn't a WAV."""
    if audio_bytes[:4] != b"RIFF" or audio_bytes[8:12] != b"WAVE":
        return None
    try:
        import soundfile as sf

        data, rate = sf.read(io.BytesIO(audio_bytes), dtype="float32", always_2d=True)
    except Exception as e:
        logger.warning(f"Could not decode WAV directly ({e}); falling back to PyAV")
        return None
    mono = data.mean(axis=1)
    if rate != WHISPER_RATE and len(mono):
        # Linear resampling is plenty for speech recognition.
        n = int(len(mono) * WHISPER_RATE / rate)
        mono = np.interp(
            np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono
        ).astype(np.float32)
    return mono


def _save_debug_clip(audio_bytes: bytes, transcript: str) -> None:
    """With TARS_DEBUG_AUDIO_DIR set, keep each clip to tune wake-word matching."""
    folder = os.environ.get("TARS_DEBUG_AUDIO_DIR")
    if not folder:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        with open(os.path.join(folder, f"{stamp}.wav"), "wb") as f:
            f.write(audio_bytes)
        with open(os.path.join(folder, "transcripts.tsv"), "a", encoding="utf-8") as f:
            f.write(f"{stamp}.wav\t{transcript}\n")
    except OSError as e:
        logger.warning("Could not save debug clip: %s", e)


class TranscriptionService:
    @staticmethod
    async def transcribe_audio(audio_bytes: bytes, filename: str = "") -> str:
        # Offload the blocking model call to a thread so we don't stall the loop.
        suffix = os.path.splitext(filename)[1] or ".wav"
        text = await asyncio.to_thread(transcribe_sync, audio_bytes, suffix)
        _save_debug_clip(audio_bytes, text)
        return text
