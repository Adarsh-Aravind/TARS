// TARS — Electron main process (the one app that actually ships).
//
// Frameless, transparent, always-on-top overlay summoned via Alt+Space.
// The renderer (App.jsx) talks to the FastAPI backend directly over
// fetch/SSE — this process only manages the window, global shortcuts, the
// system tray, and (best effort) spawning the local Python backend.

const { app, BrowserWindow, ipcMain, globalShortcut, Tray, Menu, nativeImage, screen, session, desktopCapturer, dialog, systemPreferences } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { spawn } = require('child_process');

// The backend writes a fresh random token here every time it starts (see
// Backend/middleware/auth.py) and rejects any request that doesn't carry it.
// That is what stops an arbitrary web page from driving TARS over loopback.
const BACKEND_HOST = '127.0.0.1:8000';
const TOKEN_PATH = path.join(os.homedir(), '.tars', 'token');

const WINDOW_WIDTH = 800;
const WINDOW_HEIGHT = 800; // roomy so the top-center voice animation has space
const IS_MAC = process.platform === 'darwin';

let win = null;
let tray = null;
let backendProcess = null;
let isQuitting = false;
let voiceMode = false; // top-center "listening" mode — pins the window open

// ---------------------------------------------------------------------------
// Where TARS lives
// ---------------------------------------------------------------------------
// From the repo (tars.bat, development): the repo root. Installed, a "data"
// folder holding TARS's code, its private Python, Ollama, the models and the
// user's settings: next to TARS.exe on Windows (the installer keeps it across
// updates; the app files beside it are replaced), and in
// ~/Library/Application Support/TARS on a Mac, where the app bundle itself is
// read-only and replaced whole by an update.
const IS_WIN = process.platform === 'win32';
const ROOT = !app.isPackaged
  ? path.join(__dirname, '..', '..')
  : IS_MAC
    ? path.join(app.getPath('userData'), 'data')
    : path.join(path.dirname(process.execPath), 'data');
const venvPython = () => path.join(ROOT, '.venv', IS_WIN ? 'Scripts/python.exe' : 'bin/python');

// ---------------------------------------------------------------------------
// First run (installed copy only)
// ---------------------------------------------------------------------------
// Setup (Python, Ollama, the models) runs in a window of its own, in front,
// with progress bars: from the installer ("TARS.exe --setup"), and again at
// launch if it didn't finish (closed, dropped connection) or after an update.
// installer/setup.ps1 does the work and reports "##TARS {json}" lines; it
// resumes where it stopped.
function setupNeeded() {
  if (!app.isPackaged) return false;
  try {
    return fs.readFileSync(path.join(ROOT, '.setup-done'), 'utf8').trim() !== app.getVersion();
  } catch {
    return true;
  }
}

// Each step's share of the overall bar, roughly by download size.
const STEP_WEIGHTS = [1, 2, 10, 2, 15, 60, 4, 1, 5];

// Ends a child and everything it started (Ollama, the backend, downloads). On
// a Mac the child leads its own process group (spawned with detached: true),
// so signalling the group reaches them all.
function killTree(child) {
  if (!child || child.exitCode !== null) return;
  try {
    if (IS_WIN) {
      require('child_process').execFileSync('taskkill', ['/pid', String(child.pid), '/T', '/F'],
        { stdio: 'ignore', windowsHide: true });
    } else {
      process.kill(-child.pid, 'SIGTERM');
      setTimeout(() => { try { process.kill(-child.pid, 'SIGKILL'); } catch { /* gone */ } }, 4000).unref();
    }
  } catch {
    // Already gone.
  }
}

function openSetupWindow() {
  const win = new BrowserWindow({
    width: 580, height: 540, resizable: false, maximizable: false, fullscreenable: false,
    title: 'TARS setup', autoHideMenuBar: true, backgroundColor: '#0d0e12', show: false,
    alwaysOnTop: true,
    webPreferences: { sandbox: true, contextIsolation: true },
  });
  win.loadFile(path.join(__dirname, 'setup.html'));
  win.once('ready-to-show', () => { win.show(); win.moveTop(); win.focus(); });

  const state = { n: 0, total: STEP_WEIGHTS.length, label: '', detail: '', pct: -1, overall: 0, error: '', done: false };
  let pushTimer = null;
  const push = () => {
    pushTimer = null;
    if (win.isDestroyed()) return;
    const before = STEP_WEIGHTS.slice(0, Math.max(0, state.n - 1)).reduce((a, b) => a + b, 0);
    const current = (STEP_WEIGHTS[state.n - 1] || 0) * Math.max(0, state.pct) / 100;
    const all = STEP_WEIGHTS.reduce((a, b) => a + b, 0);
    state.overall = state.done ? 100 : Math.min(99.9, (100 * (before + current)) / all);
    win.webContents.executeJavaScript(`window.tarsUpdate && window.tarsUpdate(${JSON.stringify(state)})`)
      .catch(() => {});
  };
  const update = (patch) => {
    Object.assign(state, patch);
    if (!pushTimer) pushTimer = setTimeout(push, 120);
  };
  win.webContents.on('did-finish-load', push);

  // "Try again" / "Close" are links to tars-setup://; catch them here.
  let choose = null;
  win.webContents.on('will-navigate', (event, url) => {
    event.preventDefault();
    if (choose) choose(url.includes('retry') ? 'retry' : 'quit');
  });
  const waitForChoice = () => new Promise((resolve) => { choose = (c) => { choose = null; resolve(c); }; });

  // Closing the window mid-download asks first; setup resumes next time.
  let running = null;
  let cancelled = false;
  win.on('close', (event) => {
    if (running && !cancelled) {
      const answer = dialog.showMessageBoxSync(win, {
        type: 'question', title: 'TARS setup', buttons: ['Keep going', 'Stop'], defaultId: 0, cancelId: 0,
        message: 'Stop setting up TARS?',
        detail: "Nothing downloaded so far is lost: setup carries on from here when you next start TARS.",
      });
      if (answer === 0) { event.preventDefault(); return; }
      cancelled = true;
      killTree(running);
    }
    if (choose) choose('quit');
  });

  const run = () => new Promise((resolve) => {
    update({ error: '', done: false });
    const source = path.join(process.resourcesPath, 'tars');
    const child = IS_WIN
      ? spawn('powershell.exe', [
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', path.join(process.resourcesPath, 'setup', 'setup.ps1'),
        '-Root', ROOT, '-Source', source, '-Version', app.getVersion(), '-Progress',
      ], { windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] })
      : spawn('/bin/bash', [
        path.join(process.resourcesPath, 'setup', 'setup.sh'),
        '--root', ROOT, '--source', source, '--version', app.getVersion(), '--progress',
      ], { detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
    running = child;
    let buffer = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      buffer += chunk;
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.startsWith('##TARS ')) continue;
        let e;
        try { e = JSON.parse(line.slice(7)); } catch { continue; }
        if (e.type === 'step') update({ n: e.n, total: e.total, label: e.label, detail: '', pct: -1 });
        else if (e.type === 'progress') update({ pct: e.pct, detail: e.detail || state.detail });
        else if (e.type === 'note') update({ detail: e.text });
        else if (e.type === 'error') update({ error: e.message });
        else if (e.type === 'done') update({ done: true });
      }
    });
    child.stderr.resume();
    child.on('error', (err) => { running = null; resolve({ ok: false, error: err.message }); });
    child.on('exit', (code) => {
      running = null;
      resolve({ ok: code === 0, cancelled, error: state.error || (code !== 0 ? 'it stopped unexpectedly.' : '') });
    });
  });

  return { win, run, update, waitForChoice, isCancelled: () => cancelled };
}

async function ensureSetup() {
  if (!setupNeeded()) return true;
  const ui = openSetupWindow();
  try {
    for (;;) {
      const result = await ui.run();
      if (result.cancelled || ui.win.isDestroyed()) return false;
      if (result.ok && !setupNeeded()) {
        ui.update({ done: true });
        await new Promise((r) => setTimeout(r, 1800));
        return true;
      }
      ui.update({ error: result.error || 'it stopped unexpectedly.' });
      if ((await ui.waitForChoice()) !== 'retry') return false;
    }
  } finally {
    if (!ui.win.isDestroyed()) ui.win.destroy();
  }
}

// The one thing TARS can't work out for itself: where the user lives, for
// weather and "near me". Asked once, on the first run of an installed copy.
function envFile() {
  return path.join(ROOT, 'Backend', '.env');
}

function readEnv(key) {
  try {
    const m = fs.readFileSync(envFile(), 'utf8').match(new RegExp(`^${key}=([^\\r\\n#]*)`, 'm'));
    return m ? m[1].trim() : '';
  } catch {
    return '';
  }
}

function writeEnv(key, value) {
  const file = envFile();
  let text = fs.readFileSync(file, 'utf8');
  const line = `${key}=${String(value).replace(/[\r\n#]/g, ' ').trim()}`;
  const rx = new RegExp(`^${key}=.*$`, 'm');
  text = rx.test(text) ? text.replace(rx, line) : `${text.trimEnd()}\n${line}\n`;
  fs.writeFileSync(file, text, 'utf8');
}

function askHomeCity() {
  const marker = path.join(ROOT, '.asked-home');
  if (!app.isPackaged || fs.existsSync(marker) || readEnv('HOME_LOCATION')) return Promise.resolve();
  return new Promise((resolve) => {
    const ask = new BrowserWindow({
      width: 440, height: 250, resizable: false, minimizable: false, maximizable: false,
      title: 'TARS', autoHideMenuBar: true, backgroundColor: '#101014',
      webPreferences: { sandbox: true, contextIsolation: true },
    });
    const page = `<!doctype html><meta charset="utf-8"><title>TARS</title>
<body style="margin:0;padding:26px 28px;font:14px 'Segoe UI',sans-serif;background:#101014;color:#e8e8ec">
<div style="font-size:18px;font-weight:600;margin-bottom:6px">Where do you live?</div>
<div style="color:#9a9aa6;margin-bottom:16px">Your city, for weather and local news. You can change it later in ${IS_WIN ? 'Backend\\.env' : 'Backend/.env'}.</div>
<form action="tars-setup://home" method="get" style="display:flex;gap:8px">
<input name="city" autofocus placeholder="e.g. Kochi, India" style="flex:1;padding:9px 11px;border-radius:8px;border:1px solid #3a3a44;background:#1a1a20;color:#fff;font:inherit">
<button style="padding:9px 16px;border-radius:8px;border:0;background:#4b7bec;color:#fff;font:inherit">Save</button>
</form>
<a href="tars-setup://skip" style="display:inline-block;margin-top:14px;color:#9a9aa6">Skip; TARS will ask when it needs to</a>
</body>`;
    let done = false;
    const finish = (city) => {
      if (done) return;
      done = true;
      try {
        if (city) writeEnv('HOME_LOCATION', city);
        fs.writeFileSync(marker, new Date().toISOString());
      } catch (err) {
        console.error(`[TARS] Could not save the home city: ${err.message}`);
      }
      if (!ask.isDestroyed()) ask.close();
      resolve();
    };
    // The form "navigates" to tars-setup://; catch that instead of loading it.
    ask.webContents.on('will-navigate', (event, url) => {
      event.preventDefault();
      try {
        const u = new URL(url);
        finish(u.host === 'home' ? (u.searchParams.get('city') || '').trim().slice(0, 80) : '');
      } catch {
        finish('');
      }
    });
    ask.on('closed', () => finish(''));
    ask.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(page)}`);
  });
}

// ---------------------------------------------------------------------------
// Backend (and Ollama)
// ---------------------------------------------------------------------------
// If nothing is answering on :8000, start TARS's services ourselves through
// scripts/launch.py --backend, which brings up Ollama and then the backend.
// tars.bat starts them before the overlay, so this is skipped there.
function backendIsReachable() {
  return new Promise((resolve) => {
    const req = require('http').get(
      { host: '127.0.0.1', port: 8000, path: '/health', timeout: 1500 },
      (res) => { res.resume(); resolve(res.statusCode === 200); }
    );
    req.on('error', () => resolve(false));
    req.on('timeout', () => { req.destroy(); resolve(false); });
  });
}

async function spawnBackend() {
  if (await backendIsReachable()) {
    console.log('[TARS] Backend already running — not spawning another.');
    return;
  }
  const python = venvPython();
  const launcher = path.join(ROOT, 'scripts', 'launch.py');
  if (!fs.existsSync(python) || !fs.existsSync(launcher)) {
    console.error(`[TARS] No Python environment in ${ROOT}; running the UI only.`);
    return;
  }
  // No console window for an installed copy; its output goes to a log.
  let stdio = 'inherit';
  if (app.isPackaged) {
    const log = fs.openSync(path.join(ROOT, 'tars.log'), 'w');
    stdio = ['ignore', log, log];
  }
  try {
    backendProcess = spawn(python, [launcher, '--backend'], {
      cwd: ROOT,
      env: { ...process.env, PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' },
      stdio,
      windowsHide: true,
      detached: !IS_WIN, // its own process group, so stopBackend can end Ollama too
    });
    backendProcess.on('error', (err) => {
      console.error(`[TARS] Failed to start the backend: ${err.message}`);
      backendProcess = null;
    });
    backendProcess.on('close', (code) => {
      console.log(`[TARS] Backend exited with code ${code}`);
      backendProcess = null;
    });
  } catch (err) {
    console.error(`[TARS] Could not launch the backend: ${err.message}`);
  }
}

// Ollama and the backend are children of the launcher; end the whole tree,
// or Ollama would keep holding the GPU after TARS quits.
function stopBackend() {
  if (!backendProcess) return;
  killTree(backendProcess);
  backendProcess = null;
}

// ---------------------------------------------------------------------------
// Backend auth
// ---------------------------------------------------------------------------
// Attach the token to every request bound for the backend (fetch, SSE, <audio>
// sources, WebSockets) at the network layer, so renderer code never handles it
// and needs no changes. The file is re-read per request because the backend
// rotates the token on every restart, and it may start after this app does.
function readBackendToken() {
  try {
    return fs.readFileSync(TOKEN_PATH, 'utf8').trim() || null;
  } catch {
    return null;
  }
}

function installBackendAuth() {
  session.defaultSession.webRequest.onBeforeSendHeaders((details, callback) => {
    let host = '';
    try { host = new URL(details.url).host; } catch { /* not a URL we care about */ }
    if (host === BACKEND_HOST) {
      const token = readBackendToken();
      if (token) details.requestHeaders['X-TARS-Token'] = token;
    }
    callback({ requestHeaders: details.requestHeaders });
  });
}

// ---------------------------------------------------------------------------
// Glass backdrop
// ---------------------------------------------------------------------------
// The liquid-glass renderer can only bend an image it has, and a transparent
// window can't see the desktop behind it. So just before the overlay appears
// (while it's still hidden, so TARS isn't in its own picture) we screenshot
// the display it's about to appear on and hand that to the renderer, plus
// where on that display the window sits. The glass then bends what is
// actually behind it. The screenshot stays in this app's memory only; it is
// never sent to the backend.
//
// It's a still image: something moving behind the glass (a video) won't move
// inside it. If capture fails, the renderer keeps its aurora fallback.
let backdrop = null; // { bounds, scale } of the last captured display

function withTimeout(promise, ms) {
  return Promise.race([promise, new Promise((resolve) => setTimeout(() => resolve(null), ms))]);
}

// TARS always lives on the main screen, wherever the mouse is, so it never
// jumps between monitors.
const overlayDisplay = () => screen.getPrimaryDisplay();

async function captureBackdrop() {
  if (!win) return;
  const display = overlayDisplay();
  const sf = display.scaleFactor || 1;
  try {
    const sources = await withTimeout(
      desktopCapturer.getSources({
        types: ['screen'],
        thumbnailSize: {
          width: Math.round(display.bounds.width * sf),
          height: Math.round(display.bounds.height * sf),
        },
      }),
      800,
    );
    if (!sources) return; // too slow: keep the previous backdrop rather than delay the overlay
    const source =
      sources.find((s) => String(s.display_id) === String(display.id)) ||
      (sources.length === 1 ? sources[0] : null);
    if (!source || source.thumbnail.isEmpty()) return;

    const size = source.thumbnail.getSize();
    backdrop = { bounds: display.bounds, scale: size.width / display.bounds.width };
    win.webContents.send(
      'glass-backdrop',
      'data:image/jpeg;base64,' + source.thumbnail.toJPEG(88).toString('base64'),
    );
    sendPlacement();
  } catch (err) {
    console.warn(`[TARS] Backdrop capture failed: ${err.message}`);
  }
}

// Where the window sits on the captured display, in CSS px.
function sendPlacement() {
  if (!win || !backdrop) return;
  const [x, y] = win.getPosition();
  win.webContents.send('glass-placement', {
    x: x - backdrop.bounds.x,
    y: y - backdrop.bounds.y,
    scale: backdrop.scale,
  });
}

// ---------------------------------------------------------------------------
// Window
// ---------------------------------------------------------------------------
function positionWindow() {
  if (!win) return;
  const display = overlayDisplay();
  const x = Math.round(display.workArea.x + (display.workAreaSize.width - WINDOW_WIDTH) / 2);
  const y = Math.round(display.workArea.y + display.workAreaSize.height * 0.12);
  win.setPosition(x, y);
  sendPlacement();
}

// Voice "listening" mode: slide the (transparent) window to the top-center of
// the screen so the glass listening island renders right at the top edge — and
// on macOS flush to y=0 so it hugs / blends into the MacBook notch. Also pins
// the window open (blur won't hide it) for the few seconds we're capturing.
async function setVoiceMode(active) {
  voiceMode = active;
  if (!win) return;
  const display = overlayDisplay();
  const x = Math.round(display.bounds.x + (display.bounds.width - WINDOW_WIDTH) / 2);
  if (active) {
    // macOS: bounds.y is the physical screen top (the notch sits just above the
    // menu bar), so y=0 lets the island tuck under/around it. Windows/Linux:
    // use workArea so we clear the top of the screen cleanly.
    const y = IS_MAC ? display.bounds.y : Math.round(display.workArea.y);
    if (!win.isVisible()) await captureBackdrop();
    win.setPosition(x, y);
    sendPlacement();
    // Like Siri: appear on top without taking focus from whatever you're
    // typing in. The island stays up until the conversation ends.
    if (!win.isVisible()) win.showInactive();
  } else {
    positionWindow();
  }
}

function createWindow() {
  win = new BrowserWindow({
    width: WINDOW_WIDTH,
    height: WINDOW_HEIGHT,
    show: false,               // start hidden — this is the "pop up" behavior
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    resizable: false,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,         // live in the tray, not the taskbar
    alwaysOnTop: true,
    hasShadow: false,          // avoids shadow artifacts on transparent windows
    // NOTE: do NOT set `backgroundMaterial: 'acrylic'` here. On Windows 11 it
    // conflicts with `transparent: true` and DWM paints an opaque gray fill
    // across the whole window instead of blurring the desktop. We keep the
    // window fully transparent and get the frosted-glass look on the pill
    // itself from the CSS `.glassmorphic-panel` (gradient + backdrop-filter).
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,  // required for contextBridge
      nodeIntegration: false,  // security best practice
      backgroundThrottling: false,
    },
  });

  win.setAlwaysOnTop(true, 'floating');
  // Click-through by default: the window is a big transparent square, and
  // only the island and panel inside it should catch the mouse. `forward`
  // keeps mouse-move events coming so the page can say when the pointer is
  // over them (see 'mouse-over-ui').
  win.setIgnoreMouseEvents(true, { forward: true });
  // Dragging the bar moves the window; keep the glass lined up with the desktop.
  win.on('move', sendPlacement);
  // The window hides itself on blur, on a second Alt+Space and on close. Tell
  // the page every time, so it goes back to idle and re-arms "Hey TARS";
  // otherwise it stays in typing mode with the wake listener off.
  win.on('hide', () => {
    voiceMode = false;
    win.webContents.send('overlay-hidden');
  });
  // Renderer warnings and errors (mic failures, wake-word problems) go to the
  // launcher's terminal, where they can actually be seen.
  win.webContents.on('console-message', (event) => {
    const level = event.level ?? 'info';
    if (level === 'warning' || level === 'error' || /^\[TARS\]/.test(event.message || '')) {
      console.log(`[overlay ${level}] ${event.message}`);
    }
  });
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });

  const isDev = process.env.NODE_ENV !== 'production' && !app.isPackaged;
  if (isDev) {
    win.loadURL('http://localhost:5173').catch(() => {
      win.loadFile(path.join(__dirname, '../dist/index.html'));
    });
  } else {
    win.loadFile(path.join(__dirname, '../dist/index.html'));
  }

  // Hide when focus is lost (unless DevTools has focus), so it behaves like
  // Siri instead of a sticky window.
  win.on('blur', () => {
    // Don't vanish mid-listen: while the voice island is up we're capturing
    // from the mic and the window is intentionally unfocused-friendly.
    if (win && !voiceMode && !win.webContents.isDevToolsFocused()) win.hide();
  });

  // Closing just hides — the tray keeps the app alive.
  win.on('close', (event) => {
    if (!isQuitting) {
      event.preventDefault();
      win.hide();
    }
  });
}

async function showOverlay() {
  if (!win) return;
  // Capture before showing, or TARS would appear in its own backdrop.
  if (!win.isVisible()) await captureBackdrop();
  positionWindow();
  win.show();
  win.focus();
}

function hideOverlay() {
  voiceMode = false;
  if (win && win.isVisible()) win.hide();
}

async function summon(channel) {
  await showOverlay();
  win.webContents.send(channel);
}

function toggleOverlay() {
  if (!win) return;
  if (win.isVisible()) {
    hideOverlay();
  } else {
    summon('summon-text');
  }
}

// ---------------------------------------------------------------------------
// Tray
// ---------------------------------------------------------------------------
// A 16x16 template icon drawn inline, so the tray entry is actually visible
// without shipping a binary asset. macOS treats `template` images as masks and
// recolours them for light/dark menu bars automatically.
function trayIcon() {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">
    <rect x="3" y="1.5" width="4" height="13" rx="1" fill="black"/>
    <rect x="9" y="1.5" width="4" height="13" rx="1" fill="black"/>
  </svg>`;
  const img = nativeImage.createFromDataURL(
    'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64')
  );
  if (IS_MAC) img.setTemplateImage(true);
  return img;
}

function createTray() {
  tray = new Tray(trayIcon());
  tray.setToolTip('TARS');
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Show TARS', accelerator: 'Alt+Space', click: () => summon('summon-text') },
    { label: 'Voice input', accelerator: 'Shift+Alt+Space', click: () => summon('summon-voice') },
    { type: 'separator' },
    {
      label: 'Start at login',
      type: 'checkbox',
      checked: app.getLoginItemSettings().openAtLogin,
      click: (item) => {
        app.setLoginItemSettings({
          openAtLogin: item.checked,
          openAsHidden: true,      // honoured on macOS; TARS starts in the tray
          args: ['--hidden'],
        });
      },
    },
    { type: 'separator' },
    {
      label: 'Quit',
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ]));
  tray.on('click', toggleOverlay);
}

// ---------------------------------------------------------------------------
// IPC (matches the API surface in preload.cjs / App.jsx)
// ---------------------------------------------------------------------------
function registerIpcHandlers() {
  ipcMain.on('hide-overlay', () => hideOverlay());
  ipcMain.on('request-show', () => showOverlay());
  ipcMain.on('set-voice-mode', (_event, active) => setVoiceMode(active));
  ipcMain.on('mouse-over-ui', (_event, over) => {
    if (win) win.setIgnoreMouseEvents(!over, { forward: true });
  });
}

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------
// A second launch (double-clicking the app while it's already in the tray)
// should summon the existing instance, not start a rival one that fails to
// grab the global shortcuts and spawns a second backend.
const gotTheLock = app.requestSingleInstanceLock();
if (!gotTheLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (win) summon('summon-text');
    else BrowserWindow.getAllWindows()[0]?.focus(); // still in setup: bring it forward
  });

  app.whenReady().then(async () => {
    // From the installer: just the setup window, then exit with its result.
    if (process.argv.includes('--setup')) {
      const ok = await ensureSetup();
      app.exit(ok ? 0 : 1);
      return;
    }

    // An installed copy: finish setup and ask the one first-run question
    // before anything else starts.
    if (!(await ensureSetup())) {
      app.quit();
      return;
    }
    await askHomeCity();
    // A Mac shows setup and the city question with a Dock icon (so they can be
    // found and focused); the overlay itself lives in the menu bar.
    if (IS_MAC && app.dock) app.dock.hide();
    // Ask for the microphone up front, while the user is looking, rather than
    // on the first "Hey TARS".
    if (IS_MAC) systemPreferences.askForMediaAccess('microphone').catch(() => {});

    // Grant microphone access (voice input) but deny everything else.
    session.defaultSession.setPermissionRequestHandler((_wc, permission, callback) => {
      callback(permission === 'media');
    });

    // Before the window exists, so its very first request is authenticated.
    installBackendAuth();
    spawnBackend();
    createWindow();
    createTray();
    registerIpcHandlers();

    // Registration fails silently if another app owns the combo, which would
    // otherwise look like "TARS is broken" with no explanation anywhere.
    const shortcuts = [
      ['Alt+Space', toggleOverlay],
      ['Shift+Alt+Space', () => summon('summon-voice')],
    ];
    for (const [accelerator, handler] of shortcuts) {
      if (!globalShortcut.register(accelerator, handler)) {
        console.warn(`[TARS] Could not register ${accelerator} — another app has it.`);
      }
    }

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
  });
}

app.on('window-all-closed', () => {
  // Stay alive in the tray; only quit explicitly.
});

app.on('before-quit', () => {
  isQuitting = true;
});

app.on('will-quit', () => {
  globalShortcut.unregisterAll();
  stopBackend();
});
