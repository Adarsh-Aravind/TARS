import { makeAnalyser, readSpectrum, BAR_COUNT } from './spectrum';

/**
 * Speech out: TARS's voice.
 *
 * Text arrives a sentence at a time while the reply is still streaming. Each
 * sentence is sent to the backend's Kokoro TTS (/api/v1/audio/tars-tts) as
 * soon as it arrives, so synthesis of sentence N+1 overlaps playback of
 * sentence N, and sentences always play in order.
 *
 * If the backend can't synthesize (model files missing, backend down), it
 * falls back to the OS voice through the Web Speech API so TARS still talks.
 */
export class AudioEngine {
  constructor(backendAddress) {
    this.backendAddress = backendAddress;
    this.ctx = null;
    this.analyser = null;
    this.queue = [];          // [{ audio: Promise<AudioBuffer|null>, text, done }]
    this.current = null;      // AudioBufferSourceNode playing now
    this.playing = false;
    this.generation = 0;      // bumped by stop(); stale work checks it and bails
    this.listeners = new Set();
    this.inDisplay = false;   // inside a <display>…</display> block (shown, not spoken)
  }

  // ------------------------------------------------------------------ state
  get isPlaying() {
    return this.playing;
  }

  /** fn(speaking: boolean) on every change. Returns unsubscribe. */
  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  _setPlaying(value) {
    if (this.playing === value) return;
    this.playing = value;
    for (const fn of this.listeners) fn(value);
  }

  spectrum() {
    if (!this.playing) return new Array(BAR_COUNT).fill(0);
    return readSpectrum(this.analyser, this.ctx?.sampleRate ?? 48000);
  }

  _ensureContext() {
    if (!this.ctx) {
      this.ctx = new AudioContext();
      this.analyser = makeAnalyser(this.ctx);
      this.analyser.connect(this.ctx.destination);
    }
    if (this.ctx.state === 'suspended') this.ctx.resume().catch(() => {});
    return this.ctx;
  }

  // ------------------------------------------------------------- text prep
  /**
   * Strip what shouldn't be read aloud: anything inside <display> blocks
   * (which can span several speak() calls, hence the instance flag), markdown
   * symbols, URLs and emoji.
   */
  _speakable(text) {
    let out = '';
    let rest = String(text || '');
    while (rest) {
      if (this.inDisplay) {
        const end = rest.indexOf('</display>');
        if (end === -1) return out.trim();
        this.inDisplay = false;
        rest = rest.slice(end + '</display>'.length);
      } else {
        const start = rest.indexOf('<display>');
        if (start === -1) { out += rest; break; }
        out += rest.slice(0, start);
        this.inDisplay = true;
        rest = rest.slice(start + '<display>'.length);
      }
    }
    return out
      .replace(/https?:\/\/\S+/g, 'a link')
      .replace(/[*_`#>|~]/g, '')
      .replace(/\p{Extended_Pictographic}/gu, '')
      .replace(/\s+/g, ' ')
      .trim();
  }

  // ------------------------------------------------------------- synthesis
  async _fetchAudio(text, generation) {
    try {
      const url = `http://${this.backendAddress}/api/v1/audio/tars-tts?text=${encodeURIComponent(text)}`;
      const res = await fetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const bytes = await res.arrayBuffer();
      if (generation !== this.generation) return null;
      return await this._ensureContext().decodeAudioData(bytes);
    } catch (e) {
      console.warn('[TARS] TTS unavailable, using system voice:', e.message);
      return null;
    }
  }

  // --------------------------------------------------------------- public
  /** Queue text to be spoken. Returns a promise that settles when it finishes (or is stopped). */
  /**
   * Queue a sentence. `onStart` runs when it actually starts playing (or at
   * once, if there is nothing speakable in it), so the caller can show the
   * text in step with the voice instead of ahead of it.
   */
  speak(text, { onStart } = {}) {
    const clean = this._speakable(text);
    if (!clean) { onStart?.(); return Promise.resolve(); }

    const generation = this.generation;
    let done;
    const finished = new Promise((r) => { done = r; });
    this.queue.push({ text: clean, audio: this._fetchAudio(clean, generation), done, generation, onStart });
    if (!this.draining) this._drain();
    return finished;
  }

  speakAndWait(text, opts) {
    return this.speak(text, opts);
  }

  /** Silence everything now, including queued sentences. */
  stop() {
    this.generation += 1;
    this.inDisplay = false;
    for (const item of this.queue) item.done();
    this.queue = [];
    try { this.current?.stop(); } catch { /* already stopped */ }
    this.current = null;
    if (window.speechSynthesis?.speaking) window.speechSynthesis.cancel();
    this._setPlaying(false);
  }

  // --------------------------------------------------------------- playback
  async _drain() {
    this.draining = true;
    try {
      while (this.queue.length) {
        const item = this.queue.shift();
        if (item.generation !== this.generation) { item.done(); continue; }

        const buffer = await item.audio;
        if (item.generation !== this.generation) { item.done(); continue; }

        this._setPlaying(true);
        item.onStart?.();
        if (buffer) await this._playBuffer(buffer, item.generation);
        else await this._speakFallback(item.text, item.generation);
        item.done();
      }
    } finally {
      this.draining = false;
      this._setPlaying(false);
    }
  }

  _playBuffer(buffer, generation) {
    return new Promise((resolve) => {
      if (generation !== this.generation) return resolve();
      const ctx = this._ensureContext();
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(this.analyser);
      source.onended = () => {
        if (this.current === source) this.current = null;
        resolve();
      };
      this.current = source;
      source.start();
    });
  }

  _speakFallback(text, generation) {
    return new Promise((resolve) => {
      const synth = window.speechSynthesis;
      if (!synth || generation !== this.generation) return resolve();
      const utterance = new SpeechSynthesisUtterance(text);
      // Prefer a male English voice; TARS is never a chirpy default.
      const voices = synth.getVoices();
      utterance.voice =
        voices.find((v) => /en/i.test(v.lang) && /david|guy|male|mark|george/i.test(v.name)) ||
        voices.find((v) => /en/i.test(v.lang)) ||
        null;
      utterance.rate = 0.95;
      utterance.pitch = 0.8;
      utterance.onend = resolve;
      utterance.onerror = resolve;
      synth.speak(utterance);
    });
  }
}
