import { makeAnalyser, readSpectrum } from './spectrum';

/**
 * Single owner of the microphone.
 *
 * Everything that needs mic audio (the level meter, the "Hey TARS" listener,
 * command capture) shares this one stream instead of each opening its own,
 * which on Windows can fail or fight over the device.
 *
 * Raw PCM is delivered to subscribers through a ScriptProcessorNode. It is
 * deprecated in favour of AudioWorklet, but a worklet must be loaded from a
 * separate module URL, and the page's CSP (script-src 'self') blocks the
 * blob: URL that would avoid shipping one. ScriptProcessor still works in
 * Chromium and needs no extra file.
 */
export class AudioCapture {
  constructor() {
    this.stream = null;
    this.ctx = null;
    this.analyser = null;
    this.processor = null;
    this.listeners = new Set();
    this._starting = null;
  }

  get active() {
    return Boolean(this.stream);
  }

  get sampleRate() {
    return this.ctx ? this.ctx.sampleRate : 48000;
  }

  /** Open the mic. Safe to call repeatedly; concurrent calls share one start. */
  async start() {
    if (this.stream) return;
    if (this._starting) return this._starting;

    this._starting = (async () => {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          // Echo cancellation keeps TARS's own voice out of what it hears.
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      const ctx = new AudioContext();
      const source = ctx.createMediaStreamSource(stream);

      const analyser = makeAnalyser(ctx);
      source.connect(analyser);

      const processor = ctx.createScriptProcessor(2048, 1, 1);
      processor.onaudioprocess = (e) => {
        if (this.listeners.size === 0) return;
        // Copy: the browser reuses the underlying buffer.
        const frame = new Float32Array(e.inputBuffer.getChannelData(0));
        for (const fn of this.listeners) {
          try { fn(frame, ctx.sampleRate); } catch (err) { console.error('[TARS] mic listener', err); }
        }
      };
      // A ScriptProcessor only runs while connected to the destination. Route
      // it through a muted gain so the mic is never played back.
      const mute = ctx.createGain();
      mute.gain.value = 0;
      source.connect(processor);
      processor.connect(mute);
      mute.connect(ctx.destination);

      this.stream = stream;
      this.ctx = ctx;
      this.analyser = analyser;
      this.processor = processor;
    })();

    try {
      await this._starting;
    } finally {
      this._starting = null;
    }
  }

  /** Release the mic so the OS recording indicator goes off. */
  stop() {
    if (this.processor) this.processor.onaudioprocess = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.ctx?.close().catch(() => {});
    this.stream = null;
    this.ctx = null;
    this.analyser = null;
    this.processor = null;
  }

  /** Subscribe to raw PCM frames: fn(Float32Array, sampleRate). Returns unsubscribe. */
  onFrame(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  spectrum() {
    return readSpectrum(this.analyser, this.sampleRate);
  }
}
