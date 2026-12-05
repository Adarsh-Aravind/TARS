"""Voice recognition (is this the user speaking?) and the "Hey TARS" spotter.

Both run on sherpa-onnx, on the CPU, in a few tens of milliseconds per clip:

  Speaker check   A voice fingerprint (a WeSpeaker ResNet34 embedding) of
                  each clip, compared with the user's saved voiceprint. Off
                  until the user says "learn my voice"; then audio that isn't
                  them (the TV, other people, TARS's own voice leaking into
                  the mic) is ignored.
  Wake spotter    A small keyword-spotting model listening for "hey TARS" by
                  sound rather than by spelling, so an accent Whisper writes
                  as "hit us" still counts. Whisper stays as the fallback.

Models live in models/speaker and models/kws. The voiceprint (a list of
numbers, not a recording) is kept in Backend/voiceprint.json, git-ignored.
"""
import json
import logging
import os
import threading
import time
from typing import Dict, Optional

import numpy as np

logger = logging.getLogger(__name__)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SPEAKER_MODEL = os.path.join(ROOT, "models", "speaker", "wespeaker_en_voxceleb_resnet34_LM.onnx")
KWS_DIR = os.path.join(ROOT, "models", "kws", "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01")
KEYWORDS_FILE = os.path.join(ROOT, "models", "kws", "tars_keywords.txt")
VOICEPRINT = os.path.join(os.path.dirname(__file__), "..", "voiceprint.json")
RATE = 16000

# The wake phrase and the near-misses people actually say, as the spotter's
# word pieces. ":2.0" boosts the phrase, "#0.2" is its trigger threshold.
_KEYWORDS = [
    "▁HE Y ▁T AR S :2.0 #0.20 @HEY_TARS",
    "▁HI ▁T AR S :2.0 #0.22 @HI_TARS",
    "▁O K ▁T AR S :2.0 #0.22 @OK_TARS",
    "▁HE Y ▁TH AR S :1.5 #0.25 @HEY_THARS",
]

# Cosine similarity a clip needs to count as the user. Short clips (a bare
# "hey TARS") carry less voice, so they get a lower bar.
MATCH = float(os.environ.get("VOICE_MATCH_THRESHOLD", "0.45"))
MATCH_SHORT = float(os.environ.get("VOICE_MATCH_THRESHOLD_SHORT", "0.35"))
ENROLL_SAMPLES = 3
MIN_ENROLL_SECONDS = 1.5

_lock = threading.Lock()
_extractor = None
_spotter = None
_voiceprint: Optional[np.ndarray] = None
_enroll: Dict = {"active": False, "samples": [], "since": 0.0}
ENROLL_TIMEOUT = 120  # seconds: an abandoned "learn my voice" doesn't eat later commands


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
def _get_extractor():
    global _extractor
    if _extractor is None and os.path.exists(SPEAKER_MODEL):
        import sherpa_onnx

        cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=SPEAKER_MODEL, num_threads=2)
        _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
    return _extractor


def _get_spotter():
    global _spotter
    if _spotter is None and os.path.isdir(KWS_DIR):
        import sherpa_onnx

        with open(KEYWORDS_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(_KEYWORDS) + "\n")
        name = "epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        _spotter = sherpa_onnx.KeywordSpotter(
            tokens=os.path.join(KWS_DIR, "tokens.txt"),
            encoder=os.path.join(KWS_DIR, "encoder-" + name),
            decoder=os.path.join(KWS_DIR, "decoder-" + name),
            joiner=os.path.join(KWS_DIR, "joiner-" + name),
            keywords_file=KEYWORDS_FILE,
            num_threads=1,
            max_active_paths=4,
            keywords_score=1.5,
            keywords_threshold=0.25,
            provider="cpu",
        )
    return _spotter


def warm_up() -> None:
    """Load both models (a second or two) before the first clip needs them."""
    try:
        _get_extractor()
        _get_spotter()
    except Exception as e:
        logger.warning("Voice models unavailable: %s", e)


# ---------------------------------------------------------------------------
# Wake word
# ---------------------------------------------------------------------------
def spot_wake(samples: np.ndarray) -> Optional[str]:
    """The wake phrase heard in this clip ('HEY_TARS'), or None."""
    spotter = _get_spotter()
    if spotter is None or samples is None or not len(samples):
        return None
    with _lock:
        stream = spotter.create_stream()
        stream.accept_waveform(RATE, samples)
        stream.accept_waveform(RATE, np.zeros(int(RATE * 0.5), dtype=np.float32))  # flush the tail
        stream.input_finished()
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            hit = spotter.get_result(stream)
            if hit:
                return hit
    return None


# ---------------------------------------------------------------------------
# Speaker
# ---------------------------------------------------------------------------
def _embed(samples: np.ndarray) -> Optional[np.ndarray]:
    extractor = _get_extractor()
    if extractor is None or samples is None or len(samples) < RATE * 0.5:
        return None
    with _lock:
        stream = extractor.create_stream()
        stream.accept_waveform(RATE, samples)
        stream.input_finished()
        if not extractor.is_ready(stream):
            return None
        vec = np.array(extractor.compute(stream), dtype=np.float32)
    norm = np.linalg.norm(vec)
    return vec / norm if norm else None


def _load_voiceprint() -> None:
    global _voiceprint
    try:
        with open(VOICEPRINT, encoding="utf-8") as f:
            _voiceprint = np.array(json.load(f)["embedding"], dtype=np.float32)
    except (OSError, ValueError, KeyError):
        _voiceprint = None


def enrolled() -> bool:
    return _voiceprint is not None


def check_speaker(samples: np.ndarray) -> Dict:
    """{'verdict': 'match'|'other'|'unknown', 'score': float}. 'unknown' when
    no voiceprint is saved or the clip is too short to judge."""
    if _voiceprint is None:
        return {"verdict": "unknown", "score": None}
    vec = _embed(samples)
    if vec is None:
        return {"verdict": "unknown", "score": None}
    score = float(np.dot(vec, _voiceprint))
    bar = MATCH_SHORT if len(samples) < RATE * 1.2 else MATCH
    return {"verdict": "match" if score >= bar else "other", "score": round(score, 3)}


def start_enrollment() -> Dict:
    if _get_extractor() is None:
        return {"status": "error", "message": "The voice model isn't installed."}
    _enroll.update(active=True, samples=[], since=time.monotonic())
    return {"status": "success",
            "message": f"Learning your voice. Say {ENROLL_SAMPLES} sentences, a couple of seconds each, anything at all."}


def enrolling() -> bool:
    if _enroll["active"] and time.monotonic() - _enroll["since"] > ENROLL_TIMEOUT:
        _enroll.update(active=False, samples=[])
    return bool(_enroll["active"])


def add_enrollment_sample(samples: np.ndarray) -> Dict:
    """One clip toward the voiceprint: {'got': n, 'need': N, 'short': bool, 'done': bool}."""
    global _voiceprint
    if len(samples) < RATE * MIN_ENROLL_SECONDS:
        return {"got": len(_enroll["samples"]), "need": ENROLL_SAMPLES, "short": True, "done": False}
    vec = _embed(samples)
    if vec is not None:
        _enroll["samples"].append(vec)
    got = len(_enroll["samples"])
    if got < ENROLL_SAMPLES:
        return {"got": got, "need": ENROLL_SAMPLES, "short": False, "done": False}
    mean = np.mean(_enroll["samples"], axis=0)
    mean /= np.linalg.norm(mean) or 1.0
    with open(VOICEPRINT, "w", encoding="utf-8") as f:
        json.dump({"embedding": [round(float(x), 6) for x in mean], "samples": got}, f)
    _voiceprint = mean.astype(np.float32)
    _enroll.update(active=False, samples=[])
    logger.info("Voiceprint saved")
    return {"got": got, "need": ENROLL_SAMPLES, "short": False, "done": True}


def forget_voice() -> Dict:
    global _voiceprint
    _voiceprint = None
    _enroll.update(active=False, samples=[])
    try:
        os.remove(VOICEPRINT)
    except OSError:
        pass
    return {"status": "success", "message": "Voiceprint deleted. I'll answer anyone again."}


_load_voiceprint()
