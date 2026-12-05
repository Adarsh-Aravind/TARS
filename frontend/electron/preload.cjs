const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  // Static platform info (so the renderer can style the notch-blended voice
  // island on macOS vs a floating glass pill elsewhere).
  platform: process.platform,

  // Listeners
  onConnectionState: (callback) => ipcRenderer.on('connection-state', (_event, connected) => callback(connected)),
  onNetworkUpdate: (callback) => ipcRenderer.on('network-update', (_event, addr) => callback(addr)),
  onStatusUpdate: (callback) => ipcRenderer.on('status-update', (_event, key) => callback(key)),
  onReplyChunk: (callback) => ipcRenderer.on('reply-chunk', (_event, chunk) => callback(chunk)),
  onReplyEnd: (callback) => ipcRenderer.on('reply-end', () => callback()),
  onError: (callback) => ipcRenderer.on('error', (_event, msg) => callback(msg)),
  onOverlayShow: (callback) => ipcRenderer.on('overlay-show', () => callback()),
  onSummonText: (callback) => ipcRenderer.on('summon-text', () => callback()),
  onSummonVoice: (callback) => ipcRenderer.on('summon-voice', () => callback()),
  // The window was hidden by the main process (blur, toggle, close).
  onOverlayHidden: (callback) => ipcRenderer.on('overlay-hidden', () => callback()),
  // Liquid glass: a screenshot of the display taken just before the overlay
  // appears (data URL), and where the window sits on it ({x, y, scale}).
  onGlassBackdrop: (callback) => ipcRenderer.on('glass-backdrop', (_event, dataUrl) => callback(dataUrl)),
  onGlassPlacement: (callback) => ipcRenderer.on('glass-placement', (_event, placement) => callback(placement)),

  // Senders
  hideOverlay: () => ipcRenderer.send('hide-overlay'),
  requestShow: () => ipcRenderer.send('request-show'),
  // Enter/leave the top-center "listening" mode (repositions the window to the
  // top of the screen / notch and pins it open while active).
  setVoiceMode: (active) => ipcRenderer.send('set-voice-mode', !!active),
  // Whether the mouse is over the island or the panel (else clicks pass through).
  setMouseOverUi: (over) => ipcRenderer.send('mouse-over-ui', !!over)
});
