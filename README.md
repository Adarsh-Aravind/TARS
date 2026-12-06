# TARS

A voice-and-text AI desktop assistant that lives in a small glass bar floating over your screen. Press `Alt + Space` (or say "TARS"), ask for something, and it answers in a streamed reply or takes action on your computer: opening apps and websites, managing files, controlling media and volume, searching the web or driving a browser. It runs on Windows and macOS, with an Electron overlay and a local FastAPI backend.

The personality is modelled on TARS from *Interstellar*, complete with adjustable humour, honesty and verbosity settings ("TARS, humour 60 percent").

> TARS is a shared repo among friends, built to learn by building together.

## What it looks like

A compact **750 × 68 px** glass pill with no window chrome. When TARS replies, the window grows downward to show the response.

```
┌─────────────────────────────────────────────────────────────────────────────┐
│  ● SYS.READY  │  Awaiting automation query or terminal sequence...  │ 🎙️    │
└─────────────────────────────────────────────────────────────────────────────┘
```

- **Left:** status light and label
- **Centre:** the command input
- **Right:** microphone and backend connection indicator

## Features

- **Streaming replies:** tokens stream from the backend over Server-Sent Events and render as they arrive
- **Tool calling:** the model can use 21 local tools, including `launch_app`, `open_website`, `web_search`, `fetch_page`, `read_file` / `write_file` / `move_file` / `delete_file` / `find_files`, `set_volume`, `media_control`, `clipboard`, `notify`, `system_info`, `power_control`, `run_shell` and browser automation (`browser_open`, `browser_click`, `browser_type`, `browser_read`) through Playwright
- **Confirmation for risky actions:** anything destructive, such as deleting files, running shell commands or power actions, asks you to confirm before it runs
- **Choice of LLM:** Groq, Ollama (fully local), OpenAI or Gemini, set in `Backend/.env`
- **Local speech recognition:** faster-whisper runs on your machine for the mic button and the "TARS" wake word, so no audio leaves your computer
- **TARS voice:** spoken replies are synthesised with Kokoro and processed with audio effects to sound like the film's robot
- **Adjustable personality:** humour, honesty and verbosity are saved between sessions and can be changed by asking
- **Native glass look:** Windows 11 Acrylic and macOS vibrancy, with a system tray icon instead of a taskbar entry
- **Shared inference:** friends can point their own TARS at one person's Ollama over Tailscale (see below)

## Download (Windows)

**[Download the latest TARS installer](https://github.com/Adarsh-Aravind/TARS/releases/latest)**: get `TARS-Setup-<version>.exe` from the release. The other files there are used by the installer.

1. Run `TARS-Setup-<version>.exe`. It's not code-signed yet, so if Windows SmartScreen warns, click **More info → Run anyway**.
2. Pick where to install. The default is `%LOCALAPPDATA%\Programs\TARS`; no admin rights are needed.
3. The installer downloads TARS, then a setup window shows progress while it fetches Python, Ollama, the AI models (qwen3:8b and qwen3-vl:4b-instruct), TARS's voice, the "Hey TARS" wake word and Whisper. That's about **11 GB**, so leave it running; you can keep using your PC.
4. On first start, TARS asks for your home city, which it uses for weather and briefings.
5. Say **"Hey TARS"** or press **Alt + Space**.

Requirements: Windows 10/11 64-bit and about 16 GB of free disk. An NVIDIA GPU with 8 GB+ of VRAM is recommended; without one, replies are slower.

- **Interrupted setup?** Start TARS again; it carries on from where it stopped.
- **Voice ID:** say "learn my voice" so TARS only answers you.
- **Email and calendar:** add your address and app password to `data\Backend\.env` in the install folder, then restart TARS.
- **Uninstall:** use *Settings → Apps*. It asks whether to also delete the downloaded models and your data.

## Download (Mac)

For Macs with Apple Silicon (M1 or newer) on macOS 13 or later. **[Download the latest release](https://github.com/Adarsh-Aravind/TARS/releases/latest)** and get `TARS-<version>-arm64.dmg`.

1. Open the `.dmg` and drag **TARS** into **Applications**.
2. Open TARS. It isn't signed with an Apple Developer ID yet, so macOS stops it the first time: click **Done**, then go to **System Settings → Privacy & Security**, scroll down, click **Open Anyway** next to TARS and confirm. You only do this once.
3. A setup window shows progress while TARS downloads Python, Ollama, the AI models, its voice, the wake word and Whisper (about **11 GB**, into `~/Library/Application Support/TARS`).
4. Enter your home city, and allow the microphone when macOS asks.
5. Say **"Hey TARS"** or press **Option + Space**.

macOS asks once for each permission when TARS first needs it:

- **Accessibility**, to switch, minimize or close windows and to type or press shortcuts for you.
- **Screen Recording**, to answer questions about what's on your screen.
- **Automation**, to control an app, such as music or the browser.
- **Turning the browser down while TARS talks:** a Mac has no per-app volume, so TARS lowers the videos inside Safari or Chrome-family browsers instead. Turn on *Allow JavaScript from Apple Events*: in Chrome, Brave or Edge under **View → Developer**; in Safari under the **Develop** menu (enable it in Settings → Advanced → *Show features for web developers*).
- **Email and calendar:** add your address and app password to `~/Library/Application Support/TARS/data/Backend/.env`, then restart TARS.
- **Uninstall:** quit TARS, drag it from Applications to the Trash, and delete `~/Library/Application Support/TARS` to remove the models and your data.

## Quick start (from source)

Requirements: Python 3.10+, Node.js 18+, about 4 GB of free RAM and 2 GB of disk, plus either a [Groq API key](https://console.groq.com/keys) or a local [Ollama](https://ollama.com) install.

**Windows:** double-click `tars.bat`.

**macOS / Linux:**

```bash
chmod +x tars.command   # first time only
./tars.command
```

The launcher creates a virtual environment, installs the Python and npm dependencies, downloads Chromium for browser automation, builds the overlay, starts the backend and opens TARS. The first run takes a few minutes; after that it starts in seconds. Then set your LLM provider in `Backend/.env`, which is created on the first run.

See [SETUP.md](SETUP.md) for launcher flags, LLM configuration, macOS permissions, packaging and troubleshooting.

### Running the parts manually

```bash
# Backend (http://127.0.0.1:8000, loopback only because it can run local commands)
cd Backend
python -m venv ../.venv
../.venv/bin/pip install -r requirements.txt   # Windows: ..\.venv\Scripts\pip
./start_server.sh                               # Windows: start_server.bat

# Overlay
cd frontend
npm install
npm run electron
```

Production builds: `npm run dist:win` or `npm run dist:mac` in `frontend/`.

**Backend auth:** every request except `/health` must carry an `X-TARS-Token` header. On each start the backend writes a fresh token to `~/.tars/token`, and the Electron overlay attaches it to its requests automatically. This stops web pages open in your browser from driving TARS over `127.0.0.1`. One consequence: the UI opened in a plain browser (`npm run dev` without Electron) can't reach the backend. To call the API yourself, send the token:

```bash
curl -H "X-TARS-Token: $(cat ~/.tars/token)" -X POST http://127.0.0.1:8000/api/v1/reset
```

## Architecture

```
TARS/
├── tars.bat / tars.command   Platform entry points, both run scripts/launch.py
├── frontend/
│   ├── electron/
│   │   ├── main.cjs          Window, global shortcut, tray, backend auto-start
│   │   └── preload.cjs       Context bridge for safe IPC
│   └── src/
│       ├── App.jsx           Overlay UI, talks to the backend over fetch and SSE
│       └── components/       Command panel, voice island, audio visualiser
└── Backend/
    ├── Main.py               FastAPI entry point
    ├── api/                  Chat streaming, audio and v1 REST / WebSocket routes
    ├── middleware/           Error handling and rate limiting
    ├── db/                   Conversation storage
    └── services/
        ├── llm.py            Multi-provider LLM client and tool-calling loop
        ├── personality.py    Humour, honesty and verbosity settings
        ├── confirm.py        Confirmation flow for risky tool calls
        ├── voice.py          Wake-word listener
        ├── transcription.py  faster-whisper speech-to-text
        ├── tars_voice.py     Kokoro TTS with the TARS voice effect
        └── tools/            Tool registry, risk policy and tool implementations
```

## Shared Ollama (host PC ↔ friend's Mac)

Everyone runs their **own** full TARS stack locally, so TARS controls *their*
machine (apps, volume, voice on their mic). Only the **LLM inference** is shared
— one person hosts Ollama, everyone else points their backend at it. This works
identically whether you're on the same Wi-Fi or in different cities, thanks to
[Tailscale](https://tailscale.com) (a zero-config private mesh VPN — each device
gets a stable `100.x.y.z` IP, encrypted, no port-forwarding).

**On the host (the PC running Ollama):**

1. Install Tailscale on both machines and log into the same tailnet.
2. Start Ollama bound to all interfaces so the tailnet can reach it (by default
   it only listens on `127.0.0.1`):
   ```powershell
   # Windows (PowerShell) — set the service env var, then restart Ollama
   setx OLLAMA_HOST "0.0.0.0:11434"
   # then quit Ollama from the tray and relaunch it
   ```
   ```bash
   # macOS / Linux
   launchctl setenv OLLAMA_HOST "0.0.0.0:11434"   # macOS; or export before `ollama serve`
   ```
3. Find the host's Tailscale IP: `tailscale ip -4` (e.g. `100.101.102.103`).

> ⚠️ Ollama has **no authentication**. Only expose it over Tailscale (or your
> LAN) — never a public tunnel/port-forward, or anyone can drive your GPU.

**On the friend's Mac** — copy `Backend/.env.example` to `Backend/.env` and set:

```env
OLLAMA_BASE_URL=http://100.101.102.103:11434   # the host's Tailscale IP
```

That's it — the Mac's backend now runs inference on the host's Ollama while
everything else stays local. On the same LAN you can substitute the host's local
IP (e.g. `192.168.1.20`) instead of the Tailscale one.

---

## IPC Event Reference

| Channel | Direction | Payload | Description |
|---|---|---|---|
| `tars:dispatch` | renderer → main | `string` | User-submitted command query |
| `tars:hide` | renderer → main | — | Request to hide the overlay window |
| `tars:resize-window` | renderer → main | `integer` | Resizes the transparent shell |
| `tars:show` | main → renderer | — | Overlay shown — re-focus input |
| `tars:status` | main → renderer | `string` (key) | Status key: `IDLE` `RUNNING` `DONE` `ERROR` |
| `tars:reply-chunk` | main → renderer | `string` | A live text token from the LLM |
| `tars:reply-end` | main → renderer | — | Marks the end of a response stream |

---

## Keyboard Shortcuts

| Key | Action |
|---|---|
| `Alt+Space` | Global toggle: Show/Hide TARS from anywhere |
| `Enter` | Dispatch command to backend |
| `Escape` | Clear input, hide reply box, and hide overlay |
| `↑` / `↓` | Cycle command history (last 50) |
| `Ctrl+L` / `Cmd+L` | Clear input field and dismiss reply box |

---

## Contributing

This is a shared learning repo. PRs, experiments, and half-baked ideas are all welcome.  
Open an issue or push a branch — we figure it out together.
