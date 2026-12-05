import React, { useState, useEffect, useRef, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';

import VoiceIsland from './components/VoiceIsland';
import CommandPanel from './components/CommandPanel';
import { toolLabel } from './lib/toolLabels';
import { AudioEngine } from './lib/audioEngine';
import { AudioCapture } from './lib/audioCapture';
import { WakeListener, captureCommand, isGoodbye, isNoise, parseEnroll } from './lib/speech';
import './lib/liquidGlass'; // defines window.LiquidGlass

const BACKEND = '127.0.0.1:8000';

/**
 * UI modes.
 *
 *   HIDDEN    nothing on screen; wake listener armed
 *   TEXT      compact command bar (Alt+Space)
 *   CHAT      the bar, grown to hold a reply
 *   VOICE     top-center island: listening / thinking / speaking
 */
const MODE = { HIDDEN: 'HIDDEN', TEXT: 'TEXT', CHAT: 'CHAT', VOICE: 'VOICE' };

// Short and in character: TARS acknowledges, he doesn't chirp.
function greeting() {
  const h = new Date().getHours();
  const part = h < 5 ? 'Late night' : h < 12 ? 'Morning' : h < 17 ? 'Afternoon' : 'Evening';
  return pick([
    `${part}. What do you need?`,
    `${part}. I'm listening.`,
    'TARS here. Go ahead.',
    "Standing by. What's the mission?",
    "I'm listening.",
    'Go ahead.',
  ]);
}

// Tools that start sound playing. After one, the conversation carries on but
// listens with MEDIA_GATE instead, so the music isn't taken for commands.
const MEDIA_TOOLS = new Set(['play_youtube', 'play_spotify', 'media_control']);

// In a conversation, sound below this fraction of the user's own voice level
// is ignored (about 9 dB quieter).
const VOICE_GATE = 0.35;
// With music or a video playing: only sound nearly as loud as the user counts.
const MEDIA_GATE = 0.6;

// Talking over TARS stops him. Only sound close to the user's own voice level,
// held for ~250 ms, counts, so his own voice leaking back into the mic (echo
// cancellation removes most of it) or a short noise doesn't cut him off.
const BARGE_GATE = 0.6;
const BARGE_FRAMES = 6;

// How long a pause ends a spoken command. Shorter feels snappier; much shorter
// and people get cut off mid-thought.
const COMMAND_SILENCE_MS = 800;

const FAREWELLS = ['Anytime.', 'Standing by.', "I'll be here.", 'Signing off.', 'Copy that.'];

const pick = (list) => list[Math.floor(Math.random() * list.length)];

const SPRING = { type: 'spring', stiffness: 420, damping: 38, mass: 0.9 };

// Outside Electron there is no Alt+Space to summon the overlay, so starting
// hidden would render a permanently blank page. Opening straight into the
// command bar makes `npm run dev` in a plain browser a usable way to work on
// the UI.
const IN_ELECTRON = typeof window !== 'undefined' && Boolean(window.electronAPI);

export default function App() {
  const [mode, setMode] = useState(IN_ELECTRON ? MODE.HIDDEN : MODE.TEXT);
  const [voicePhase, setVoicePhase] = useState('listening'); // listening|thinking|speaking
  const [status, setStatus] = useState('IDLE');              // IDLE|RUNNING|ERROR
  const [isConnected, setIsConnected] = useState(false);
  const [inputText, setInputText] = useState('');
  const [replyText, setReplyText] = useState('');
  const [transcript, setTranscript] = useState('');
  const [activity, setActivity] = useState([]);
  const [pendingConfirm, setPendingConfirm] = useState(null);
  const [history, setHistory] = useState([]);
  const [historyIndex, setHistoryIndex] = useState(-1);

  const inputRef = useRef(null);
  const contentRef = useRef(null);
  const replyEndRef = useRef(null);
  const abortRef = useRef(null);

  // Latest mode for callbacks that outlive their render (speech events fire
  // asynchronously and would otherwise close over a stale value).
  const modeRef = useRef(mode);
  modeRef.current = mode;

  const isMac = typeof window !== 'undefined' && window.electronAPI?.platform === 'darwin';

  // Long-lived singletons. Recreating these per render would drop the
  // AudioContext and the mic stream on every state change.
  const audio = useRef(null);
  if (!audio.current) audio.current = new AudioEngine(BACKEND);
  const mic = useRef(null);
  if (!mic.current) mic.current = new AudioCapture();
  const wake = useRef(null);
  // Bumped per query, so a sentence from an abandoned reply that finishes
  // late can't overwrite the text of the current one.
  const queryIdRef = useRef(0);
  // Set when a reply starts music or a video (see the voice conversation).
  const mediaStartedRef = useRef(false);
  const announceRef = useRef([]); // reminders waiting to be said mid-conversation

  // ------------------------------------------------------------------
  // Liquid glass
  // ------------------------------------------------------------------
  // One WebGL canvas behind the whole (transparent) window draws every
  // [data-glass] surface. Inside the glass it bends a screenshot of the desktop
  // that Electron takes just before the overlay appears; until one arrives, or
  // if capture fails, it bends the kit's aurora glow instead. Outside the glass
  // the canvas is clear, so the live desktop shows around the bar.
  const glassRef = useRef(null);
  useEffect(() => {
    const glass = window.LiquidGlass?.create({
      background: 'aurora',
      clearOutside: true,
      autoRefresh: true,
      tint: 0.6,   // black smoked glass: the desktop shows through, dimmed
      bend: 1.2,
      rim: 28,
      shadow: 0.35,
    });
    if (!glass) return undefined;
    glassRef.current = glass;
    if (glass.supported) document.body.classList.add('glass-live');
    return () => {
      glass.destroy();
      if (glassRef.current === glass) glassRef.current = null;
      document.body.classList.remove('glass-live');
    };
  }, []);

  useEffect(() => {
    window.electronAPI?.onGlassBackdrop?.((dataUrl) => glassRef.current?.set({ background: dataUrl }));
    window.electronAPI?.onGlassPlacement?.((placement) => glassRef.current?.set({ imagePlacement: placement }));
  }, []);

  // ------------------------------------------------------------------
  // Spectrum sources for the visualiser
  // ------------------------------------------------------------------
  const micSpectrum = useCallback(() => mic.current.spectrum(), []);
  const ttsSpectrum = useCallback(() => audio.current.spectrum(), []);

  // ------------------------------------------------------------------
  // Speaking state drives the island between "thinking" and "speaking"
  // ------------------------------------------------------------------
  useEffect(() => {
    return audio.current.subscribe((speaking) => {
      setVoicePhase((prev) => {
        if (speaking) return 'speaking';
        // Stopped speaking: fall back to thinking while the stream is still
        // running, otherwise the island is done.
        return prev === 'speaking' ? 'thinking' : prev;
      });
    });
  }, []);

  // ------------------------------------------------------------------
  // Panel height follows content, like Spotlight growing with results
  // ------------------------------------------------------------------
  const [contentHeight, setContentHeight] = useState(null);
  useEffect(() => {
    const el = contentRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => {
      // borderBoxSize, NOT contentRect. contentRect reports the *content* box,
      // which excludes the panel's 14px top and bottom padding — sizing the
      // shell to it made every panel 28px too short, so content sat misaligned
      // and the input row was clipped off the bottom.
      const box = entry.borderBoxSize?.[0]?.blockSize;
      setContentHeight(box ?? el.getBoundingClientRect().height);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [mode]);

  // ------------------------------------------------------------------
  // Voice flow
  // ------------------------------------------------------------------
  const sessionRef = useRef(null); // AbortController of the live conversation

  const endVoiceSession = useCallback(() => {
    sessionRef.current?.abort();
    sessionRef.current = null;
  }, []);

  // The browser (a YouTube video) is turned down while TARS thinks and talks,
  // and comes back as soon as he's done. Re-sent often while he speaks: a
  // video he just started may only begin playing after the first request.
  // The backend restores the volume itself if these refreshes ever stop.
  const duckedRef = useRef(false);
  useEffect(() => {
    const send = (on) =>
      fetch(`http://${BACKEND}/api/v1/duck`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ on }),
      }).catch(() => {});
    if (mode !== MODE.VOICE || voicePhase === 'listening') {
      if (duckedRef.current) { duckedRef.current = false; send(false); }
      return undefined;
    }
    duckedRef.current = true;
    send(true);
    const timer = setInterval(() => send(true), voicePhase === 'speaking' ? 1500 : 10000);
    return () => clearInterval(timer);
  }, [mode, voicePhase]);

  // ------------------------------------------------------------------
  // Click-through
  // ------------------------------------------------------------------
  // The window is a large transparent square. Only the island and the panel
  // should take clicks; everywhere else, clicks go to whatever is underneath,
  // so working (and clicking) while talking to TARS never dismisses him.
  useEffect(() => {
    const api = window.electronAPI;
    if (!api?.setMouseOverUi) return;
    let over = false;
    const report = (now) => {
      if (now !== over) { over = now; api.setMouseOverUi(now); }
    };
    const onMove = (e) => {
      const el = document.elementFromPoint(e.clientX, e.clientY);
      report(Boolean(el?.closest('[data-ui], [data-glass]')));
    };
    const onLeave = () => report(false);
    window.addEventListener('mousemove', onMove);
    document.documentElement.addEventListener('mouseleave', onLeave);
    return () => {
      window.removeEventListener('mousemove', onMove);
      document.documentElement.removeEventListener('mouseleave', onLeave);
    };
  }, []);

  // ------------------------------------------------------------------
  // Backend health
  // ------------------------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    const ping = async () => {
      try {
        const r = await fetch(`http://${BACKEND}/health`);
        if (!cancelled) setIsConnected(r.ok);
      } catch {
        if (!cancelled) setIsConnected(false);
      }
    };
    ping();
    const interval = setInterval(ping, 5000);
    return () => { cancelled = true; clearInterval(interval); };
  }, []);

  // ------------------------------------------------------------------
  // Electron IPC
  // ------------------------------------------------------------------
  useEffect(() => {
    if (!window.electronAPI) return;
    window.electronAPI.onSummonText(() => {
      audio.current.stop();
      setMode((m) => (m === MODE.CHAT ? MODE.CHAT : MODE.TEXT));
      setStatus('IDLE');
      setTimeout(() => inputRef.current?.focus(), 80);
    });
    window.electronAPI.onSummonVoice(() => {
      audio.current.stop();
      startVoiceCapture();
    });
    // Hidden from outside the page (clicked away, Alt+Space again, closed):
    // go idle so the wake listener re-arms.
    window.electronAPI.onOverlayHidden?.(() => {
      if (modeRef.current !== MODE.HIDDEN) setMode(MODE.HIDDEN);
    });
    // Registered once on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Tell the main process when to pin the window to the top of the screen.
  useEffect(() => {
    window.electronAPI?.setVoiceMode?.(mode === MODE.VOICE);
  }, [mode]);

  // Hiding must also tear down audio and the mic, or TARS keeps talking to an
  // empty screen with the OS recording indicator still lit.
  useEffect(() => {
    // Typing means no voice is in play, so release the mic and clear the OS
    // recording indicator.
    if (mode === MODE.TEXT || mode === MODE.CHAT) mic.current.stop();
    // Leaving the island in any way ends the voice conversation.
    if (mode !== MODE.VOICE) endVoiceSession();

    if (mode !== MODE.HIDDEN) return;
    window.electronAPI?.hideOverlay?.();
    audio.current.stop();
    // NOT mic.stop(): while hidden the wake listener owns the mic, and its
    // effect runs before this one — stopping here would kill the stream it
    // just acquired and silently disable "Hey TARS".
    abortRef.current?.abort();
    setInputText('');
    setReplyText('');
    setTranscript('');
    setActivity([]);
    setPendingConfirm(null);
    setStatus('IDLE');
  }, [mode]);

  useEffect(() => {
    if (mode === MODE.CHAT) replyEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [replyText, mode]);

  // ------------------------------------------------------------------
  // Agent events
  // ------------------------------------------------------------------
  const handleAgentEvent = useCallback((evt) => {
    if (evt.type === 'tool_start') {
      if (MEDIA_TOOLS.has(evt.name)) mediaStartedRef.current = true;
      setActivity((prev) => [...prev, { name: evt.name, label: toolLabel(evt.name), state: 'running' }]);
    } else if (evt.type === 'tool_result') {
      setActivity((prev) => {
        const next = [...prev];
        for (let i = next.length - 1; i >= 0; i--) {
          if (next[i].name === evt.name && next[i].state === 'running') {
            next[i] = { ...next[i], state: evt.status === 'success' ? 'done' : 'failed' };
            break;
          }
        }
        return next;
      });
    } else if (evt.type === 'confirm') {
      setPendingConfirm({ id: evt.id, prompt: evt.prompt, name: evt.name });
      // A confirmation needs buttons, so surface the full panel even mid-voice.
      setMode(MODE.CHAT);
    }
  }, []);

  const respondToConfirm = useCallback(async (approved) => {
    const current = pendingConfirm;
    if (!current) return;
    setPendingConfirm(null);
    try {
      await fetch(`http://${BACKEND}/api/v1/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: current.id, approved }),
      });
    } catch (e) {
      console.error('[TARS] Confirmation failed to send', e);
    }
  }, [pendingConfirm]);

  // ------------------------------------------------------------------
  // Query dispatch
  // ------------------------------------------------------------------
  const dispatchQuery = useCallback(async (query, { voice = false } = {}) => {
    if (!query.trim()) return;

    setHistory((prev) => [query, ...prev.slice(0, 49)]);
    setHistoryIndex(-1);

    // Typed queries grow the bar into the panel. Spoken ones stay on the
    // island — the answer is being read aloud, so a wall of text is noise.
    if (!voice) setMode(MODE.CHAT);

    setStatus('RUNNING');
    setReplyText('');
    setActivity([]);
    setPendingConfirm(null);
    audio.current.stop();

    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const response = await fetch(`http://${BACKEND}/api/v1/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: [{ role: 'user', content: query }] }),
        signal: controller.signal,
      });
      if (!response.body) throw new Error('No response body');

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');

      let spokenBuffer = '';   // accumulates until a sentence boundary
      let fullBuffer = '';
      let lineBuffer = '';     // holds a partial SSE line split across chunks

      // Spoken replies: the voice leads, and each sentence appears on screen
      // as TARS starts saying it, instead of the text racing ahead of the
      // audio. `upTo` is how much of the reply that sentence completes.
      const id = ++queryIdRef.current;
      let lastSpeech;
      let spokeAny = false;
      const speakUpTo = (sentence, upTo) => {
        spokeAny = true;
        lastSpeech = audio.current.speak(sentence, {
          onStart: () => { if (queryIdRef.current === id) setReplyText(fullBuffer.slice(0, upTo)); },
        });
        return lastSpeech;
      };

      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          if (voice) {
            // Show the whole reply once the last sentence ends, even if the
            // voice failed or was skipped.
            // Wait on the last sentence queued, which is often already
            // queued by the time the stream ends. Sentences play in order,
            // so when it is done, TARS has finished talking.
            if (spokenBuffer.trim()) speakUpTo(spokenBuffer.trim(), fullBuffer.length);
            lastSpeech = Promise.resolve(lastSpeech).then(() => {
              if (queryIdRef.current === id) setReplyText(fullBuffer);
            });
          }
          setStatus('DONE');
          break;
        }

        lineBuffer += decoder.decode(value, { stream: true });
        const lines = lineBuffer.split('\n');
        // Keep the last (possibly incomplete) segment so we never JSON.parse a
        // half-received line and silently drop its token.
        lineBuffer = lines.pop();

        for (const line of lines) {
          if (!line.startsWith('data: ')) continue;
          const raw = line.slice(6).trim();
          if (!raw || raw === '{}') continue;

          let data;
          try { data = JSON.parse(raw); } catch { continue; }

          if (data.chunk) {
            fullBuffer += data.chunk;
            const showsDisplay = fullBuffer.includes('<display>');
            if (showsDisplay) setMode(MODE.CHAT);

            // Typed questions get text only, streamed as it arrives: TARS
            // speaks only when spoken to. A <display> block is meant to be
            // read, so it shows at once either way.
            if (!voice || showsDisplay) setReplyText(fullBuffer);
            if (!voice) continue;

            spokenBuffer += data.chunk;
            // The wait before TARS's first word is what the user feels most.
            // A long opening sentence starts at its first clause, rather than
            // waiting for the model to reach the full stop and then for the
            // whole sentence to be voiced. ("1,000" has no space: not a clause.)
            const clause = !spokeAny
              && spokenBuffer.match(/^([\s\S]{28,}?(?:[,;:](?=\s)|[—–]))\s*([\s\S]*)$/);
            // Speak on sentence boundaries so playback starts early but never
            // mid-clause.
            const match = spokenBuffer.match(/([\s\S]*?[.!?])(?:\s+|$)([\s\S]*)/);
            if (clause && !/[.!?](?:\s|$)/.test(clause[1])) {
              speakUpTo(clause[1].trim(), fullBuffer.length - clause[2].length);
              spokenBuffer = clause[2];
            } else if (match) {
              speakUpTo(match[1].trim(), fullBuffer.length - match[2].length);
              spokenBuffer = match[2];
            } else if (spokenBuffer.length > 220) {
              speakUpTo(spokenBuffer.trim(), fullBuffer.length);
              spokenBuffer = '';
            }
          } else if (data.event) {
            handleAgentEvent(data.event);
          } else if (data.detail) {
            setStatus('ERROR');
            setReplyText((p) => p + '\n[ERROR]: ' + data.detail);
          }
        }
      }
      // Spoken replies: the caller (the voice conversation) waits on this to
      // know when TARS has finished talking and it can listen again.
      return lastSpeech;
    } catch (e) {
      if (e.name === 'AbortError') {
        setStatus('IDLE');
      } else {
        console.error('[TARS] Stream failed', e);
        setStatus('ERROR');
        setReplyText((p) => p + '\n[ERROR]: could not reach the backend.');
      }
    } finally {
      abortRef.current = null;
    }
  }, [handleAgentEvent]);

  // ------------------------------------------------------------------
  // Voice conversation
  // ------------------------------------------------------------------
  // A voice conversation: greet, then listen -> think -> speak -> listen again,
  // with the island up the whole time, until the user signs off ("thank you",
  // "bye") or dismisses it (Escape, Alt+Space, the close button). Silence
  // doesn't end it; TARS just keeps listening.

  const conversation = useCallback(async (session, firstCommand, wakeLevel = 0, { idleExit = false } = {}) => {
    const live = () => !session.signal.aborted && modeRef.current === MODE.VOICE;
    let command = firstCommand;
    // Reminders that came due mid-conversation, said between turns.
    const announcePending = async () => {
      while (live() && announceRef.current.length) {
        const line = announceRef.current.shift();
        setVoicePhase('speaking');
        await audio.current.speakAndWait(line, { onStart: () => setReplyText(line) });
        await new Promise((r) => setTimeout(r, 300));
      }
    };
    // How loud the user's voice reaches the mic, from the wake phrase and then
    // each command. Anything well below it (someone across the room, a TV) is
    // not treated as speech at all.
    let voiceLevel = wakeLevel;
    let gate = VOICE_GATE; // raised once TARS starts music or a video
    const heardLevel = (level) => {
      if (level > 0) voiceLevel = voiceLevel ? voiceLevel * 0.6 + level * 0.4 : level;
    };

    // One mic owner drives both the level meter and the recording, and stays
    // open for the whole conversation.
    await mic.current.start();

    while (live()) {
      if (!command) {
        setTranscript('');
        setReplyText('');
        setVoicePhase('listening');
        // Each capture gives up after a while with nothing said; just listen
        // again. Mumbles and filler are dropped rather than sent to the model.
        do {
          await announcePending();
          if (!live()) break;
          setVoicePhase('listening');
          command = await captureCommand({
            capture: mic.current,
            backendAddress: BACKEND,
            waitMs: 10000,
            silenceMs: COMMAND_SILENCE_MS,
            signal: session.signal,
            minLevel: voiceLevel * gate,
            onLevel: heardLevel,
          });
          // Woken by a reminder and nothing said back: go back to sleep.
          if (idleExit && !command && live()) {
            setMode(MODE.HIDDEN);
            return;
          }
        } while (live() && (!command || (isNoise(command) && !parseEnroll(command))));
        if (!live()) break;
      }
      idleExit = false;

      // A sample while TARS learns the user's voice: count it off, no reply.
      const step = parseEnroll(command);
      if (step) {
        const line = step.done ? 'Got it. I know your voice now.'
          : step.short ? 'A bit longer, please. A full sentence.'
            : ['One.', 'Two. Once more.'][step.got - 1] || 'Again.';
        setTranscript('');
        setVoicePhase('speaking');
        await audio.current.speakAndWait(line, { onStart: () => setReplyText(line) });
        command = '';
        await new Promise((r) => setTimeout(r, 300));
        continue;
      }

      setTranscript(command);

      if (isGoodbye(command)) {
        const farewell = pick(FAREWELLS);
        setVoicePhase('speaking');
        await audio.current.speakAndWait(farewell, { onStart: () => setReplyText(farewell) });
        if (!session.signal.aborted) setMode(MODE.HIDDEN);
        break;
      }

      setVoicePhase('thinking');
      mediaStartedRef.current = false;

      // Keep listening while TARS thinks and talks. If the user starts
      // talking, he stops at once and what they say becomes the next command.
      const barge = new AbortController();
      const endBarge = () => barge.abort();
      session.signal.addEventListener('abort', endBarge, { once: true });
      let interrupted = false;
      const bargeIn = captureCommand({
        capture: mic.current,
        backendAddress: BACKEND,
        waitMs: 10 * 60 * 1000, // until the reply ends; aborted below
        silenceMs: COMMAND_SILENCE_MS,
        signal: barge.signal,
        minLevel: Math.max(voiceLevel * BARGE_GATE, 0.02),
        startFrames: BARGE_FRAMES,
        onSpeechStart: () => {
          if (!live()) return;
          interrupted = true;
          abortRef.current?.abort(); // stop the reply being written
          audio.current.stop();      // and being spoken
          setReplyText('');
          setTranscript('');
          setVoicePhase('listening');
        },
      });

      // Resolves once the reply has been spoken to the end, or as soon as
      // the user cuts in (stopping the audio releases it).
      await dispatchQuery(command, { voice: true });
      if (!interrupted) barge.abort();
      const said = await bargeIn;
      session.signal.removeEventListener('abort', endBarge);
      command = '';
      if (!live()) break;
      if (interrupted) {
        // Talked over: whatever they said is the next command (or, if it was
        // just a noise, TARS stays quiet and listens).
        command = said && !isNoise(said) ? said : '';
        continue;
      }
      // Music or a video just started. The conversation stays open until the
      // user signs off, but from here on only speech close to their own
      // level counts, so lyrics and dialogue aren't taken for commands.
      if (mediaStartedRef.current) gate = MEDIA_GATE;
      // A beat after TARS stops talking, so the tail of its own voice isn't
      // heard as the next command.
      await new Promise((r) => setTimeout(r, 300));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const startVoiceSession = useCallback(async ({ greet = false, command = '', level = 0, announce = '' } = {}) => {
    // Stop the wake listener explicitly rather than relying on the mode effect:
    // it and the command capture would otherwise both read the same stream.
    wake.current?.stop();
    endVoiceSession();
    audio.current.stop();

    const session = new AbortController();
    sessionRef.current = session;

    setActivity([]);
    setReplyText('');
    setTranscript('');
    setMode(MODE.VOICE);
    modeRef.current = MODE.VOICE; // the loop checks it before React re-renders

    if (greet) {
      // Show the line as TARS says it, so it's clear he heard you.
      const line = greeting();
      setVoicePhase('speaking');
      await audio.current.speakAndWait(line, { onStart: () => setReplyText(line) });
      if (session.signal.aborted) return;
    }
    if (announce) {
      // A reminder woke TARS: say it, then listen briefly in case the user
      // answers ("snooze it", "thanks"), and go back to sleep if they don't.
      setVoicePhase('speaking');
      await audio.current.speakAndWait(announce, { onStart: () => setReplyText(announce) });
      if (session.signal.aborted) return;
      await new Promise((r) => setTimeout(r, 300));
    }
    conversation(session, command, level, { idleExit: Boolean(announce) });
  }, [conversation, endVoiceSession]);

  // Shift+Alt+Space: straight to listening. "Hey TARS" alone: a greeting
  // first. "Hey TARS, what's the weather": act on it at once.
  const startVoiceCapture = useCallback(() => startVoiceSession(), [startVoiceSession]);

  const onWake = useCallback(
    (trailing, level) => {
      const hasCommand = trailing && trailing.split(/\s+/).length >= 2 && !isNoise(trailing);
      startVoiceSession(hasCommand ? { command: trailing, level } : { greet: true, level });
    },
    [startVoiceSession]
  );

  // ------------------------------------------------------------------
  // Reminders, timers and alarms
  // ------------------------------------------------------------------
  // The backend keeps them; every few seconds ask which have come due and
  // say them. Hidden: TARS comes up to say it. Mid-conversation: between
  // turns. Typing: shown and spoken.
  useEffect(() => {
    let busy = false;
    const tick = async () => {
      if (busy) return;
      busy = true;
      try {
        const res = await fetch(`http://${BACKEND}/api/v1/reminders/due`);
        if (!res.ok) return;
        const { due = [] } = await res.json();
        if (!due.length) return;
        // An alarm is said twice: it has to cut through.
        const lines = due.map((d) => (d.kind === 'alarm' ? `${d.text} ${d.text}` : d.text));
        const m = modeRef.current;
        if (m === MODE.HIDDEN) {
          startVoiceSession({ announce: lines.join(' ') });
        } else if (m === MODE.VOICE) {
          announceRef.current.push(...lines);
        } else {
          const text = lines.join(' ');
          setReplyText(text);
          audio.current.speak(text);
        }
      } catch {
        // Backend restarting: the next tick tries again.
      } finally {
        busy = false;
      }
    };
    const id = setInterval(tick, 5000);
    return () => clearInterval(id);
  }, [startVoiceSession]);

  // ------------------------------------------------------------------
  // Wake listener — armed only while hidden
  // ------------------------------------------------------------------
  useEffect(() => {
    if (!wake.current) {
      wake.current = new WakeListener({
        capture: mic.current,
        backendAddress: BACKEND,
        onWake,
        onError: (msg) => console.warn('[TARS]', msg),
      });
    }

    // Only listen for "Hey TARS" when idle. Leaving it armed during a
    // conversation makes TARS wake itself on its own spoken replies.
    if (mode === MODE.HIDDEN) wake.current.start();
    else wake.current.stop();

    return () => wake.current?.stop();
  }, [mode, onWake]);

  // ------------------------------------------------------------------
  // Handlers
  // ------------------------------------------------------------------
  const handleSubmit = (e) => {
    e.preventDefault();
    const q = inputText;
    setInputText('');
    dispatchQuery(q);
  };

  const handleStop = () => {
    abortRef.current?.abort();
    audio.current.stop();
    setStatus('IDLE');
  };

  const handleClose = () => setMode(MODE.HIDDEN);

  const handleKeyDown = (e) => {
    if (e.key === 'Escape') {
      // Escape must not silently abandon a held action — treat it as a denial
      // so the agent loop unblocks instead of waiting out its timeout.
      if (pendingConfirm) { respondToConfirm(false); return; }
      handleClose();
    } else if (e.key === 'ArrowUp' && history.length > 0 && historyIndex < history.length - 1) {
      const next = historyIndex + 1;
      setHistoryIndex(next);
      setInputText(history[next]);
    } else if (e.key === 'ArrowDown' && historyIndex > 0) {
      const next = historyIndex - 1;
      setHistoryIndex(next);
      setInputText(history[next]);
    }
  };

  const toggleVoice = () => {
    if (mode === MODE.VOICE) { mic.current.stop(); setMode(MODE.HIDDEN); }
    else { audio.current.stop(); startVoiceCapture(); }
  };

  // ------------------------------------------------------------------
  // Render
  // ------------------------------------------------------------------
  if (mode === MODE.HIDDEN) return null;

  const expanded = mode === MODE.CHAT;

  return (
    <div
      className={`w-full h-full flex justify-center bg-transparent ${
        mode === MODE.VOICE ? 'items-start' : 'items-center'
      }`}
      onKeyDown={handleKeyDown}
    >
      <AnimatePresence mode="wait">
        {mode === MODE.VOICE ? (
          <div key="voice" data-ui>
            <VoiceIsland
              mode={voicePhase}
              getSpectrum={voicePhase === 'speaking' ? ttsSpectrum : micSpectrum}
              transcript={transcript}
              caption={replyText}
              isMac={isMac}
            />
          </div>
        ) : (
          <motion.div
            key="panel"
            data-glass
            data-ui
            // Rises and settles rather than zooming — matches how Spotlight and
            // Control Center arrive.
            initial={{ opacity: 0, scale: 0.96, y: -10 }}
            animate={{
              width: expanded ? 680 : 620,
              // Both states measure their own content rather than using a fixed
              // height. A hardcoded collapsed height silently clipped the input
              // row, and would break again under OS font scaling.
              height: expanded
                // Clamped: never taller than the 800px transparent shell hosts.
                ? Math.min(Math.max(contentHeight ?? 240, 190), 580)
                : (contentHeight ?? 76),
              opacity: 1,
              scale: 1,
              y: 0,
            }}
            exit={{ opacity: 0, scale: 0.96, y: -10 }}
            transition={SPRING}
            style={{
              WebkitAppRegion: 'drag',
              borderRadius: 'var(--radius-panel)',
            }}
            className="glass-panel sheen relative flex flex-col overflow-hidden select-none
                       cursor-grab active:cursor-grabbing"
          >
            <CommandPanel
              expanded={expanded}
              inputText={inputText}
              onInputChange={setInputText}
              onSubmit={handleSubmit}
              onVoice={toggleVoice}
              onStop={handleStop}
              onClose={handleClose}
              onKeyDown={handleKeyDown}
              replyText={replyText}
              status={status}
              activity={activity}
              pendingConfirm={pendingConfirm}
              onConfirm={respondToConfirm}
              isConnected={isConnected}
              isListening={false}
              inputRef={inputRef}
              contentRef={contentRef}
              replyEndRef={replyEndRef}
            />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
