// Shared helper: turn an AnalyserNode into the 0..1 bar values the
// AudioVisualizer draws. Used by both the mic (listening) and TTS (speaking).

export const BAR_COUNT = 24;

export function makeAnalyser(ctx) {
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 256;               // 128 bins
  analyser.smoothingTimeConstant = 0.6;
  return analyser;
}

export function readSpectrum(analyser, sampleRate, bars = BAR_COUNT) {
  const out = new Array(bars).fill(0);
  if (!analyser) return out;

  const bins = new Uint8Array(analyser.frequencyBinCount);
  analyser.getByteFrequencyData(bins);

  // Only the speech band (~80 Hz – 5 kHz) carries anything worth showing;
  // spreading bars over the full 24 kHz leaves most of them dead.
  const hzPerBin = sampleRate / 2 / bins.length;
  const lo = Math.max(1, Math.floor(80 / hzPerBin));
  const hi = Math.min(bins.length - 1, Math.ceil(5000 / hzPerBin));

  for (let i = 0; i < bars; i++) {
    // Log spacing: low frequencies get more bars, the way pitch is heard.
    const a = Math.floor(lo * Math.pow(hi / lo, i / bars));
    const b = Math.max(a + 1, Math.floor(lo * Math.pow(hi / lo, (i + 1) / bars)));
    let peak = 0;
    for (let j = a; j < b && j < bins.length; j++) peak = Math.max(peak, bins[j]);
    // Gentle gain so normal speech reaches most of the bar height.
    out[i] = Math.min(1, (peak / 255) * 1.25);
  }
  return out;
}
