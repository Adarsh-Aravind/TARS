/**
 * Speech in: "Hey TARS" wake detection and spoken-command capture.
 *
 * Both run on the shared AudioCapture stream and send audio to the backend's
 * local Whisper (/api/v1/audio/transcribe). Nothing leaves the machine.
 *
 * Rather than transcribing fixed time slices around the clock, a small voice
 * activity detector (VAD) cuts the stream into utterances: it waits for sound
 * above the room's noise floor, records until a pause, and only then sends
 * that one clip. Silence costs nothing, and a phrase is never sliced in half.
 */

const TARGET_RATE = 16000; // what Whisper wants; smaller uploads too

// "TARS" as tiny.en actually transcribes it. Matched per word, so "stars" and
// "guitars" don't wake it. Mirrors WAKE_WORDS in Backend/services/voice.py.
const WAKE_WORD_LIST = new Set([
  'tars', 'tar', 'tarz', 'taz', 'tarss', 'tares', 'tarce', 'tarts',
  'taurus', 'tarzan', 'tarsh', 'thars', 'taas', 'tass',
]);
// Sound-alikes, for accents: t/th/d + an "ah" vowel + an s/z ending
// ("taas", "thars", "dars", "taaz"). Deliberately no "ts" ending, so "that's"
// never wakes it, and no other vowels, so "does" and "tours" don't either.
const WAKE_SOUND = /^(t|th|d|dh)(a|aa|ah|ar|aar|au|aur)r?(s|z|ss|zz|sh|se|ce|rs|rz)$/;
const FILLER = new Set(['hey', 'hi', 'ok', 'okay', 'yo', 'hello']);

const normalize = (word) => word.toLowerCase().replace(/[^a-z]/g, '');
const WAKE_WORDS = { has: (w) => WAKE_WORD_LIST.has(w) || WAKE_SOUND.test(w) };

// The whole opening phrase, run together, by sound: "Hey TARS" often comes
// back with the t stuck to the greeting ("Hit us", "Hey t'us"), so no single
// word looks like TARS. A greeting vowel, then t/d, one vowel, maybe an r,
// then s/z. Only checked at the very start of what was said.
const WAKE_PHRASE = /^(?:h|)(?:e|a|i|ey|ay|ei|ai|ee|ii)+y?(?:t|tt|th|d)(?:a|aa|u|e|o|ah)r?(?:s|z|ss|zz|sh)$/;

/** If `text` contains the wake word, return what was said after it (maybe ''); else null. */
export function matchWake(text) {
  const words = String(text || '').trim().split(/\s+/);
  for (let k = 1; k <= Math.min(3, words.length); k++) {
    if (WAKE_PHRASE.test(words.slice(0, k).map(normalize).join(''))) {
      return words.slice(k).join(' ').replace(/^[\s,.!?;:-]+/, '').trim();
    }
  }
  const idx = words.findIndex((w) => WAKE_WORDS.has(normalize(w)));
  if (idx === -1) return null;
  return words
    .slice(idx + 1)
    .join(' ')
    .replace(/^[\s,.!?;:-]+/, '')
    .trim();
}

/** Drop a leading "hey TARS" from a command, if the user repeated it. */
function stripWakePrefix(text) {
  const words = String(text || '').trim().split(/\s+/);
  let i = 0;
  while (i < words.length && (FILLER.has(normalize(words[i])) || WAKE_WORDS.has(normalize(words[i])))) i++;
  return words.slice(i).join(' ').replace(/^[\s,.!?;:-]+/, '').trim();
}

// ---------------------------------------------------------------------------
// WAV encoding
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// Ending a conversation
// ---------------------------------------------------------------------------
const plain = (text) =>
  String(text || '').toLowerCase().replace(/[^a-z' ]/g, ' ').replace(/\s+/g, ' ').trim();

// The whole utterance has to be a sign-off: "thank you", "bye TARS", "okay
// thanks, that's all". "Thanks, now open Spotify" is a request, not a goodbye.
const GOODBYE = new RegExp(
  '^(?:(?:ok|okay|alright|cool|great|nice|perfect|got it|hey|yo|bro|dude|just|please)\\s+)*' +
  "(?:thanks?(?: you)?(?: (?:so|very) much| a lot)?|thank u|thankyou|bye(?: bye)?|goodbye|good night|" +
  "see you(?: later)?|later|that'?s (?:all|it)|that is all|never ?mind|nothing|stop|cancel|" +
  "go to sleep|dismissed|you can go|i'?m done|we'?re done|go away|leave me alone|" +
  "shut up|be quiet|(?:fuck|piss|buzz) off)" +
  "(?:\\s+(?:thanks?|thank you|bye|that'?s all|that'?s it|tars|buddy|man|bro|dude|now|already))*$"
);

/** True when the user is closing the conversation ("thank you", "bye"). */
export function isGoodbye(text) {
  const words = plain(text).split(' ').filter((w) => !WAKE_WORDS.has(w.replace(/'/g, '')));
  return words.length > 0 && words.length <= 7 && GOODBYE.test(words.join(' '));
}

// Throat-clearing and filler Whisper turns into text. Not worth a model call.
const NOISE = /^(?:(?:uh|um|umm|hmm|hm|mm|mhm|huh|ah|oh|eh|er)\s*)+$/;

/** True when an utterance carries nothing to act on. */
export function isNoise(text) {
  const p = plain(text);
  return !p || NOISE.test(p);
}

function downsample(samples, fromRate) {
  if (fromRate === TARGET_RATE) return samples;
  const ratio = fromRate / TARGET_RATE;
  const out = new Float32Array(Math.floor(samples.length / ratio));
  for (let i = 0; i < out.length; i++) {
    // Average the source samples this output sample covers: a cheap low-pass
    // that avoids the worst aliasing.
    const start = Math.floor(i * ratio);
    const end = Math.min(samples.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += samples[j];
    out[i] = sum / Math.max(1, end - start);
  }
  return out;
}

export function encodeWav(frames, sampleRate) {
  const total = frames.reduce((n, f) => n + f.length, 0);
  const joined = new Float32Array(total);
  let offset = 0;
  for (const f of frames) { joined.set(f, offset); offset += f.length; }

  const pcm = downsample(joined, sampleRate);
  const buffer = new ArrayBuffer(44 + pcm.length * 2);
  const view = new DataView(buffer);
  const writeStr = (pos, s) => { for (let i = 0; i < s.length; i++) view.setUint8(pos + i, s.charCodeAt(i)); };

  writeStr(0, 'RIFF');
  view.setUint32(4, 36 + pcm.length * 2, true);
  writeStr(8, 'WAVE');
  writeStr(12, 'fmt ');
  view.setUint32(16, 16, true);          // fmt chunk size
  view.setUint16(20, 1, true);           // PCM
  view.setUint16(22, 1, true);           // mono
  view.setUint32(24, TARGET_RATE, true);
  view.setUint32(28, TARGET_RATE * 2, true);
  view.setUint16(32, 2, true);           // block align
  view.setUint16(34, 16, true);          // bits per sample
  writeStr(36, 'data');
  view.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) {
    const s = Math.max(-1, Math.min(1, pcm[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

/**
 * Send a clip to the backend. Returns {transcript, wake?, enroll?, speaker?}:
 * wake is set when the keyword spotter heard "hey TARS" (purpose 'wake'),
 * enroll is a step of learning the user's voice, and speaker 'other' means the
 * clip was someone else's voice and was dropped.
 */
export async function transcribe(blob, backendAddress, signal, purpose = 'command') {
  const form = new FormData();
  form.append('file', blob, 'speech.wav');
  const res = await fetch(`http://${backendAddress}/api/v1/audio/transcribe?purpose=${purpose}`, {
    method: 'POST',
    body: form,
    signal,
  });
  if (!res.ok) throw new Error(`transcribe failed: HTTP ${res.status}`);
  const data = await res.json();
  return { ...data, transcript: String(data.transcript || '').trim() };
}

// A captured command that was a voice-learning sample rather than words.
const ENROLL_PREFIX = '\u0001enroll:';
export function parseEnroll(command) {
  if (!String(command || '').startsWith(ENROLL_PREFIX)) return null;
  try { return JSON.parse(command.slice(ENROLL_PREFIX.length)); } catch { return null; }
}

// ---------------------------------------------------------------------------
// Voice activity detection
// ---------------------------------------------------------------------------
function rms(frame) {
  let sum = 0;
  for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
  return Math.sqrt(sum / frame.length);
}

/**
 * Cuts the mic stream into utterances.
 *
 * The threshold adapts to the room: it tracks the noise floor while nobody is
 * talking and requires speech to rise well above it, so a fan or a quiet
 * hum doesn't count as talking.
 */
class Segmenter {
  constructor({
    capture, onUtterance, silenceMs, maxMs, minSpeechMs = 250, preRollMs = 400, minLevel = 0,
    startFrames = 2,
  }) {
    // Loud frames in a row (~43 ms each) before an utterance opens.
    this.startFrames = startFrames;
    this.capture = capture;
    // Sound quieter than this never counts as speech: in a conversation it is
    // set from the user's own voice, so people talking across the room don't.
    this.minLevel = minLevel;
    this.levelSum = 0;
    this.levelCount = 0;
    this.onUtterance = onUtterance;
    this.silenceMs = silenceMs;
    this.maxMs = maxMs;
    this.minSpeechMs = minSpeechMs;
    this.preRollMs = preRollMs;

    this.noiseFloor = 0.005;
    this.preRoll = [];       // recent quiet frames, so the first syllable isn't clipped
    this.frames = null;      // non-null while inside an utterance
    this.speechMs = 0;
    this.silentMs = 0;
    this.totalMs = 0;
    this.loudStreak = 0;
    this.unsubscribe = null;
  }

  start() {
    if (!this.unsubscribe) this.unsubscribe = this.capture.onFrame((f, rate) => this._onFrame(f, rate));
  }

  stop() {
    this.unsubscribe?.();
    this.unsubscribe = null;
    this.frames = null;
    this.preRoll = [];
  }

  _onFrame(frame, rate) {
    const ms = (frame.length / rate) * 1000;
    const level = rms(frame);
    const threshold = Math.max(0.012, this.noiseFloor * 3, this.minLevel);
    const loud = level > threshold;

    if (!this.frames) {
      if (!loud) {
        // Only learn the floor from quiet frames, slowly.
        this.noiseFloor = this.noiseFloor * 0.95 + level * 0.05;
        this.loudStreak = 0;
      } else {
        this.loudStreak += 1;
      }
      this.preRoll.push(frame);
      const maxPre = Math.ceil(this.preRollMs / ms);
      if (this.preRoll.length > maxPre) this.preRoll.shift();

      // Two loud frames in a row (~85 ms) by default: a click or a cough on
      // one frame shouldn't open an utterance.
      if (this.loudStreak >= this.startFrames) {
        this.frames = [...this.preRoll];
        this.preRoll = [];
        this.speechMs = this.loudStreak * ms;
        this.silentMs = 0;
        this.totalMs = this.frames.length * ms;
        this.levelSum = 0;
        this.levelCount = 0;
        this.onSpeechStart?.();
      }
      return;
    }

    this.frames.push(frame);
    this.totalMs += ms;
    if (loud) {
      this.speechMs += ms;
      this.silentMs = 0;
      this.levelSum += level;
      this.levelCount += 1;
    } else {
      this.silentMs += ms;
    }

    if (this.silentMs >= this.silenceMs || this.totalMs >= this.maxMs) {
      const frames = this.frames;
      const enough = this.speechMs >= this.minSpeechMs;
      this.frames = null;
      this.loudStreak = 0;
      // How loud the speaker was: the average of the frames that were speech.
      const speechLevel = this.levelCount ? this.levelSum / this.levelCount : 0;
      if (enough) this.onUtterance(frames, rate, speechLevel);
    }
  }
}

// ---------------------------------------------------------------------------
// "Hey TARS"
// ---------------------------------------------------------------------------
export class WakeListener {
  constructor({ capture, backendAddress, onWake, onError }) {
    this.capture = capture;
    this.backendAddress = backendAddress;
    this.onWake = onWake;
    this.onError = onError;
    this.running = false;
    this.busy = false;
    this.backoffUntil = 0;
    this.segmenter = new Segmenter({
      capture,
      silenceMs: 600,
      maxMs: 7000,
      onUtterance: (frames, rate, level) => this._check(frames, rate, level),
    });
  }

  async start() {
    if (this.running) return;
    this.running = true;
    try {
      await this.capture.start();
    } catch (e) {
      this.running = false;
      this.onError?.(`Microphone unavailable: ${e.message}`);
      return;
    }
    // stop() may have been called while the mic was opening.
    if (this.running) this.segmenter.start();
  }

  stop() {
    this.running = false;
    this.segmenter.stop();
  }

  async _check(frames, rate, level) {
    // One clip in flight at a time; a phrase spoken while the last one is
    // still being transcribed is dropped rather than queued up stale.
    if (this.busy || !this.running || Date.now() < this.backoffUntil) return;
    this.busy = true;
    try {
      const data = await transcribe(encodeWav(frames, rate), this.backendAddress, undefined, 'wake');
      if (!this.running) return;
      const text = data.transcript;
      // The spotter heard "hey TARS" by sound; Whisper's spelling is the fallback.
      const trailing = data.wake ? (matchWake(text) ?? stripWakePrefix(text)) : (text ? matchWake(text) : null);
      if (trailing !== null) {
        this.stop();
        this.onWake?.(trailing, level);
      }
    } catch (e) {
      // Backend down or restarting: report once, then back off instead of
      // hammering it on every sound.
      this.backoffUntil = Date.now() + 5000;
      this.onError?.(e.message);
    } finally {
      this.busy = false;
    }
  }
}

// ---------------------------------------------------------------------------
// One spoken command
// ---------------------------------------------------------------------------
/**
 * Record one command and return its text ('' if nothing was said).
 *
 * Waits up to `waitMs` for speech to begin, then records until a pause of
 * `silenceMs` (longer than the wake listener's, because people pause
 * mid-sentence while thinking) or `maxMs` in total. `onSpeechStart` fires the
 * moment speech begins, before it is transcribed (used to stop TARS talking
 * when the user talks over him).
 */
export function captureCommand({
  capture, backendAddress, waitMs = 6000, silenceMs = 1100, maxMs = 15000, signal, minLevel = 0, onLevel,
  startFrames = 2, onSpeechStart,
}) {
  return new Promise((resolve) => {
    let settled = false;
    let started = false;

    const finish = async (frames, rate, level) => {
      if (settled) return;
      settled = true;
      clearTimeout(noSpeech);
      segmenter.stop();
      if (!frames || signal?.aborted) return resolve('');
      onLevel?.(level);
      try {
        const data = await transcribe(encodeWav(frames, rate), backendAddress);
        if (data.enroll) return resolve(ENROLL_PREFIX + JSON.stringify(data.enroll));
        resolve(stripWakePrefix(data.transcript));
      } catch (e) {
        console.warn('[TARS] command transcription failed', e);
        resolve('');
      }
    };

    const segmenter = new Segmenter({
      capture,
      silenceMs,
      maxMs,
      minSpeechMs: 200,
      minLevel,
      startFrames,
      onUtterance: (frames, rate, level) => finish(frames, rate, level),
    });
    segmenter.onSpeechStart = () => {
      started = true;
      onSpeechStart?.();
    };

    const noSpeech = setTimeout(() => { if (!started) finish(null); }, waitMs);
    // Backstop: a blip too short to count as speech resets the segmenter
    // without producing an utterance, which would otherwise leave this
    // promise waiting forever.
    setTimeout(() => finish(null), waitMs + maxMs + 1000);
    // The conversation ended (bye, Escape, Alt+Space) while we were waiting.
    if (signal?.aborted) return finish(null);
    signal?.addEventListener('abort', () => finish(null), { once: true });
    segmenter.start();
  });
}
