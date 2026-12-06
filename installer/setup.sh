#!/bin/bash
# TARS setup for macOS (Apple Silicon): the counterpart of setup.ps1.
#
# Run by TARS.app on first launch (and after an update) inside its setup
# window. Every step skips work that's already done, so re-running it after a
# dropped connection resumes rather than starting over.
#
# Everything goes inside --root (~/Library/Application Support/TARS/data):
#   Backend/, scripts/      TARS's own code, copied from the app's resources
#   .venv/, tools/python/   a private Python (via uv), not the system one
#   ollama/                 Ollama and its models (qwen3:8b, qwen3-vl:4b-instruct)
#   models/                 speech recognition, voice ID, wake word, browser
#   voices.bin, Backend/kokoro-v0_19.onnx   TARS's voice
# Nothing is installed system-wide.
#
# Usage: setup.sh --root DIR [--source DIR] [--version X] [--progress]
#   --progress  report progress as "##TARS {json}" lines for the setup window

set -uo pipefail

ROOT="" SOURCE="" VERSION="dev" PROGRESS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT="$2"; shift 2 ;;
    --source) SOURCE="$2"; shift 2 ;;
    --version) VERSION="$2"; shift 2 ;;
    --progress) PROGRESS=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
[ -n "$ROOT" ] || { echo "usage: setup.sh --root DIR [--source DIR] [--version X] [--progress]" >&2; exit 2; }

PYTHON_VERSION="3.14"
CHAT_MODEL="qwen3:8b"
VISION_MODEL="qwen3-vl:4b-instruct"
SETUP_PORT=11439   # a private port, so an Ollama the user already runs isn't used

URL_UV="https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-apple-darwin.tar.gz"
URL_OLLAMA="https://github.com/ollama/ollama/releases/latest/download/ollama-darwin.tgz"
URL_KOKORO="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files/kokoro-v0_19.onnx"
URL_VOICES="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files/voices.bin"
URL_SPEAKER="https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
URL_KWS="https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2"

mkdir -p "$ROOT"
ROOT="$(cd "$ROOT" && pwd)"
TOOLS="$ROOT/tools"
DOWNLOADS="$TOOLS/downloads"
VENV="$ROOT/.venv"
PY="$VENV/bin/python"
MODELS="$ROOT/models"
OLLAMA_DIR="$ROOT/ollama"
STEPS=9
STEP_NO=0
LOG="$ROOT/setup.log"

mkdir -p "$TOOLS" "$DOWNLOADS" "$MODELS"
echo "==== TARS setup $VERSION, $(date) ====" >> "$LOG"

# --- Output -------------------------------------------------------------------
json_str() {  # a JSON string literal
  local s="${1//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\n'/ }"
  s="${s//$'\r'/ }"
  s="${s//$'\t'/ }"
  printf '"%s"' "$s"
}

emit() {  # one progress event for the setup window (only with --progress)
  [ "$PROGRESS" = 1 ] && printf '##TARS {%s}\n' "$1"
  return 0
}

step() {
  STEP_NO=$((STEP_NO + 1))
  emit "\"type\":\"step\",\"n\":$STEP_NO,\"total\":$STEPS,\"label\":$(json_str "$1")"
  printf '\n[%s/%s] %s\n' "$STEP_NO" "$STEPS" "$1" | tee -a "$LOG"
}

say() {
  emit "\"type\":\"note\",\"text\":$(json_str "$1")"
  echo "      $1" | tee -a "$LOG"
}

report() {  # pct 0-100, or -1 while there's no way to measure
  emit "\"type\":\"progress\",\"pct\":$1,\"detail\":$(json_str "${2:-}")"
}

fail() {
  emit "\"type\":\"error\",\"message\":$(json_str "$1")"
  printf '\n  Setup stopped: %s\n  Nothing is lost. Start TARS again and setup carries on from here.\n  Details are in %s\n' "$1" "$LOG" | tee -a "$LOG"
  exit 1
}

fmt_size() {  # bytes -> "1.2 GB" / "340 MB"
  awk -v b="$1" 'BEGIN { if (b >= 1073741824) printf "%.1f GB", b/1073741824; else printf "%d MB", b/1048576 }'
}

file_size() { stat -f%z "$1" 2>/dev/null || echo 0; }

# Download with resume and retries.
get_file() {  # url dest label
  local url="$1" dest="$2" label="$3" part="$2.part" size have code pid
  if [ -f "$dest" ]; then say "$label already downloaded."; return 0; fi
  mkdir -p "$(dirname "$dest")"
  say "Downloading $label..."
  if [ "$PROGRESS" != 1 ]; then
    curl -L --fail --retry 5 --retry-delay 3 --retry-all-errors -C - -# -o "$part" "$url"
    code=$?
  else
    # Size from the final response's headers, then watch the file grow.
    size=$(curl -sIL "$url" | tr -d '\r' | awk 'tolower($1)=="content-length:" { n=$2 } END { print n+0 }')
    curl -L --fail --retry 5 --retry-delay 3 --retry-all-errors -C - -s -o "$part" "$url" &
    pid=$!
    while kill -0 "$pid" 2>/dev/null; do
      sleep 0.5
      have=$(file_size "$part")
      if [ "${size:-0}" -gt 0 ]; then
        report "$(awk -v h="$have" -v s="$size" 'BEGIN { printf "%.1f", 100*h/s }')" "$label - $(fmt_size "$have") of $(fmt_size "$size")"
      else
        report -1 "$label - $(fmt_size "$have")"
      fi
    done
    wait "$pid"
    code=$?
  fi
  [ "$code" -eq 0 ] || fail "couldn't download $label (curl exit $code). Check the internet connection."
  mv -f "$part" "$dest"
}

expand_into() {  # archive dest [tar options]
  local arc="$1" dest="$2"; shift 2
  mkdir -p "$dest"
  tar -xf "$arc" -C "$dest" "$@" || fail "couldn't unpack $(basename "$arc")."
}

set_env_line() {  # file key value: replace "KEY=..." (the line must exist)
  local tmp="$1.tmp"
  awk -v k="$2" -v v="$3" 'BEGIN { p = "^" k "=" } $0 ~ p { print k "=" v; next } { print }' "$1" > "$tmp" && mv -f "$tmp" "$1"
}

# --- Start --------------------------------------------------------------------
cat <<EOF

  ====================================================
   TARS setup  -  version $VERSION
   Downloads about 11 GB: TARS's AI models, voice and
   speech recognition.
  ====================================================
EOF

[ "$(uname -s)" = "Darwin" ] || fail "this setup is for macOS."
[ "$(uname -m)" = "arm64" ] || fail "TARS needs a Mac with Apple Silicon (M1 or newer)."

free_kb=$(df -k "$ROOT" | awk 'NR==2 { print $4 }')
if [ ! -f "$ROOT/.setup-done" ] && [ "${TARS_SKIP_MODELS:-}" != "1" ] && [ "${free_kb:-0}" -lt $((16 * 1024 * 1024)) ]; then
  fail "only $(fmt_size $((free_kb * 1024))) free. TARS needs about 16 GB. Free some space and start TARS again."
fi

# ------------------------------------------------------------------------------
step "Copying TARS"
# ------------------------------------------------------------------------------
if [ -n "$SOURCE" ] && [ -d "$SOURCE" ]; then
  for dir in Backend scripts; do
    # Code is updated; the user's data beside it is kept. Personal files are
    # never copied, even if present in the source.
    rsync -a --exclude __pycache__ --exclude .env --exclude '*.db' --exclude memory.json \
      --exclude reminders.json --exclude personality.json --exclude spotify_token.json \
      --exclude voiceprint.json --exclude kokoro-v0_19.onnx \
      "$SOURCE/$dir/" "$ROOT/$dir/" || fail "couldn't copy TARS's files."
  done
fi
ENV_FILE="$ROOT/Backend/.env"
if [ ! -f "$ENV_FILE" ]; then
  cp "$ROOT/Backend/.env.example" "$ENV_FILE" || fail "couldn't create the settings file."
  set_env_line "$ENV_FILE" LLM_PROVIDER ollama
  set_env_line "$ENV_FILE" LLM_MODEL "$CHAT_MODEL"
  set_env_line "$ENV_FILE" OLLAMA_BASE_URL "http://127.0.0.1:11434"
  set_env_line "$ENV_FILE" BROWSER_EXECUTABLE ""
  set_env_line "$ENV_FILE" GROQ_API_KEY ""
  set_env_line "$ENV_FILE" OPENAI_API_KEY ""
  set_env_line "$ENV_FILE" GEMINI_API_KEY ""
  say "Settings created (Backend/.env)."
fi

# ------------------------------------------------------------------------------
step "Python"
# ------------------------------------------------------------------------------
UV="$TOOLS/uv/uv"
if [ ! -x "$UV" ]; then
  get_file "$URL_UV" "$DOWNLOADS/uv.tar.gz" "uv (Python installer, 18 MB)"
  expand_into "$DOWNLOADS/uv.tar.gz" "$TOOLS/uv" --strip-components 1
  rm -f "$DOWNLOADS/uv.tar.gz"
fi
export UV_PYTHON_INSTALL_DIR="$TOOLS/python"
export UV_CACHE_DIR="$TOOLS/uv-cache"
export UV_PYTHON_PREFERENCE="only-managed"   # never the system Python
# A Python environment breaks if its folder is moved; rebuild it if it won't run.
if ! "$PY" -c "import sys" >/dev/null 2>&1; then
  say "Installing a private Python $PYTHON_VERSION..."
  report -1 "Installing Python $PYTHON_VERSION"
  "$UV" venv "$VENV" --python "$PYTHON_VERSION" --clear --quiet >> "$LOG" 2>&1 || fail "couldn't set up Python."
  rm -f "$VENV/.tars-deps-installed"
fi

# ------------------------------------------------------------------------------
step "Python packages (about 1 GB)"
# ------------------------------------------------------------------------------
STAMP="$VENV/.tars-deps-installed"
REQS="$ROOT/Backend/requirements.txt"
REQ_HASH=$(shasum -a 256 "$REQS" | awk '{ print toupper($1) }')
if [ ! -f "$STAMP" ] || [ "$(tr -d '[:space:]' < "$STAMP")" != "$REQ_HASH" ]; then
  report -1 "Downloading and installing packages"
  "$UV" pip install --python "$PY" -r "$REQS" >> "$LOG" 2>&1 || fail "couldn't install Python packages."
  printf '%s' "$REQ_HASH" > "$STAMP"
  rm -rf "$UV_CACHE_DIR"
else
  say "Already installed."
fi

# ------------------------------------------------------------------------------
step "Browser for web automation (optional, 150 MB)"
# ------------------------------------------------------------------------------
export PLAYWRIGHT_BROWSERS_PATH="$MODELS/ms-playwright"
if ! ls -d "$PLAYWRIGHT_BROWSERS_PATH"/chromium-* >/dev/null 2>&1; then
  report -1 "Downloading Chromium"
  "$PY" -m playwright install chromium >> "$LOG" 2>&1 || say "Skipped: the browser tools won't work, everything else will."
else
  say "Already installed."
fi

# ------------------------------------------------------------------------------
step "Ollama (runs the AI models, 190 MB)"
# ------------------------------------------------------------------------------
OLLAMA="$OLLAMA_DIR/ollama"
if [ ! -x "$OLLAMA" ]; then
  get_file "$URL_OLLAMA" "$DOWNLOADS/ollama-darwin.tgz" "Ollama"
  say "Unpacking..."
  report -1 "Unpacking Ollama"
  expand_into "$DOWNLOADS/ollama-darwin.tgz" "$OLLAMA_DIR"
  rm -f "$DOWNLOADS/ollama-darwin.tgz"
else
  say "Already installed."
fi

# ------------------------------------------------------------------------------
step "AI models: $CHAT_MODEL (5.2 GB) and $VISION_MODEL (3.3 GB)"
# ------------------------------------------------------------------------------
if [ "${TARS_SKIP_MODELS:-}" = "1" ]; then
  say "Skipped (TARS_SKIP_MODELS=1)."   # for the build machine's smoke test only
else
  mkdir -p "$OLLAMA_DIR/models"
  OLLAMA_MODELS="$OLLAMA_DIR/models" OLLAMA_HOST="127.0.0.1:$SETUP_PORT" \
    "$OLLAMA" serve >> "$TOOLS/ollama-setup.log" 2>&1 &
  OLLAMA_PID=$!
  trap 'kill "$OLLAMA_PID" 2>/dev/null' EXIT
  up=0
  for _ in $(seq 1 60); do
    sleep 0.5
    if curl -s -m 2 "http://127.0.0.1:$SETUP_PORT/api/version" >/dev/null; then up=1; break; fi
  done
  [ "$up" = 1 ] || fail "Ollama didn't start. See $TOOLS/ollama-setup.log"
  # Ollama's pull API reports bytes per layer; the helper sums them into one
  # percentage (shares of the step's bar by size: 5.2 GB then 3.3 GB).
  pull() {  # model from span
    "$PY" - "$1" "$2" "$3" "$SETUP_PORT" "$PROGRESS" <<'PYEOF'
import json, sys, time, urllib.request
name, start, span, port, progress = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), sys.argv[4], sys.argv[5] == "1"
def size(b): return f"{b/1073741824:.1f} GB" if b >= 1073741824 else f"{b/1048576:.0f} MB"
def emit(e):
    if progress: print("##TARS " + json.dumps(e), flush=True)
req = urllib.request.Request(f"http://127.0.0.1:{port}/api/pull", method="POST",
                             data=json.dumps({"model": name, "stream": True}).encode(),
                             headers={"Content-Type": "application/json"})
totals, dones, last = {}, {}, 0.0
with urllib.request.urlopen(req, timeout=600) as r:
    for raw in r:
        if not raw.strip(): continue
        j = json.loads(raw)
        if j.get("error"):
            emit({"type": "error", "message": f"couldn't download {name}: {j['error']}"})
            print(f"couldn't download {name}: {j['error']}", file=sys.stderr)
            sys.exit(1)
        if j.get("status") == "success": break
        if j.get("digest") and j.get("total"):
            totals[j["digest"]] = j["total"]; dones[j["digest"]] = j.get("completed", 0)
        if totals and time.time() - last >= 0.4:
            last = time.time()
            t, d = sum(totals.values()), sum(dones.values())
            emit({"type": "progress", "pct": round(start + span * d / t, 1), "detail": f"{name} - {size(d)} of {size(t)}"})
            if not progress: print(f"\r      {name}: {size(d)} of {size(t)}   ", end="", flush=True)
if not progress: print()
PYEOF
  }
  say "Getting $CHAT_MODEL..."
  pull "$CHAT_MODEL" 0 61 || fail "couldn't download $CHAT_MODEL."
  say "Getting $VISION_MODEL..."
  pull "$VISION_MODEL" 61 39 || fail "couldn't download $VISION_MODEL."
  kill "$OLLAMA_PID" 2>/dev/null
  wait "$OLLAMA_PID" 2>/dev/null
  trap - EXIT
fi

# ------------------------------------------------------------------------------
step "TARS's voice (330 MB)"
# ------------------------------------------------------------------------------
get_file "$URL_KOKORO" "$ROOT/Backend/kokoro-v0_19.onnx" "voice model"
get_file "$URL_VOICES" "$ROOT/voices.bin" "voice pack"

# ------------------------------------------------------------------------------
step "Voice recognition and the 'Hey TARS' wake word (45 MB)"
# ------------------------------------------------------------------------------
get_file "$URL_SPEAKER" "$MODELS/speaker/wespeaker_en_voxceleb_resnet34_LM.onnx" "voice recognition model"
KWS_DIR="$MODELS/kws/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
if [ ! -d "$KWS_DIR" ]; then
  get_file "$URL_KWS" "$DOWNLOADS/kws.tar.bz2" "wake word model"
  expand_into "$DOWNLOADS/kws.tar.bz2" "$MODELS/kws"
  rm -f "$DOWNLOADS/kws.tar.bz2"
else
  say "Wake word model already installed."
fi

# ------------------------------------------------------------------------------
step "Speech recognition (Whisper, 480 MB)"
# ------------------------------------------------------------------------------
WHISPER=$(awk -F= '/^WHISPER_MODEL=/ { sub(/[ \t#].*/, "", $2); print $2; exit }' "$ENV_FILE")
WHISPER="${WHISPER:-small.en}"
export HF_HOME="$MODELS/hf"
report -1 "Downloading the $WHISPER model"
"$PY" -c "import sys; from faster_whisper.utils import download_model; download_model(sys.argv[1], cache_dir=sys.argv[2])" \
  "$WHISPER" "$MODELS/whisper" >> "$LOG" 2>&1 || fail "couldn't download the speech recognition model."

rm -rf "$DOWNLOADS"
printf '%s' "$VERSION" > "$ROOT/.setup-done"
emit '"type":"done"'
echo
echo "  TARS is ready. Say 'Hey TARS', or press Option+Space." | tee -a "$LOG"
exit 0
