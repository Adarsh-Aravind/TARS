/* =============================================================================================
   Glass Lab  ·  glass-lab.js  ·  optional playground for liquid-glass.js
   ---------------------------------------------------------------------------------------------
   Turns an area into a test bench: drag the glass pieces around, switch the background, and tune
   the bend with sliders. Load it after liquid-glass.js.

     <section id="lab"> <div data-glass>Drag me</div> … </section>
     <div id="lab-controls"></div>
     <script>GlassLab.mount('#lab', '#lab-controls');</script>

   Options: GlassLab.mount(area, controls, { image: 'https://…/photo.jpg', glass: { …liquid-glass options } })
   The image (optional) adds a third background button. It must allow cross-origin loading.
   ============================================================================================= */
(() => {
  'use strict';
  if (typeof window === 'undefined') return;
  const CSS = `
.glab{display:flex;flex-wrap:wrap;gap:14px 26px;align-items:center;font:500 14px/1.3 system-ui,-apple-system,'Segoe UI',sans-serif;color:rgba(242,247,255,.78)}
.glab-bgs{display:flex;gap:4px;padding:4px;border-radius:999px;background:rgba(255,255,255,.06);box-shadow:inset 0 0 0 1px rgba(255,255,255,.1)}
.glab-bgs button{all:unset;cursor:pointer;padding:8px 14px;border-radius:999px;font-weight:600;color:rgba(242,247,255,.7)}
.glab-bgs button[aria-pressed="true"]{background:#f2f7ff;color:#08090d}
.glab-bgs button:focus-visible,.glab input:focus-visible,.glab-reset:focus-visible{outline:2px solid #a9d3fa;outline-offset:2px}
.glab label{display:flex;align-items:center;gap:10px;white-space:nowrap}
.glab input[type=range]{width:120px;accent-color:#a9d3fa}
.glab output{min-width:2.6em;font-variant-numeric:tabular-nums;color:#f2f7ff}
.glab-reset{all:unset;cursor:pointer;padding:8px 14px;border-radius:999px;font-weight:600;color:rgba(242,247,255,.7);box-shadow:inset 0 0 0 1px rgba(255,255,255,.16)}
[data-glass-lab] [data-glass]{cursor:grab;touch-action:none;user-select:none;-webkit-user-select:none}
[data-glass-lab] [data-glass].is-dragging{cursor:grabbing}
@media (max-width:600px){.glab input[type=range]{width:96px}}`;

  const SLIDERS = [
    ['bend', 'Bend', 0, 4, 0.05],
    ['rim', 'Edge', 6, 90, 1],
    ['rainbow', 'Rainbow', 0, 0.6, 0.01],
    ['zoom', 'Zoom', 1, 1.3, 0.01],
  ];

  const mount = (area, controls, options = {}) => {
    const stage = typeof area === 'string' ? document.querySelector(area) : area;
    const panel = typeof controls === 'string' ? document.querySelector(controls) : controls;
    if (!stage || !window.LiquidGlass) return null;
    stage.setAttribute('data-glass-lab', '');
    if (!document.getElementById('glab-css')) document.head.append(Object.assign(document.createElement('style'), { id: 'glab-css', textContent: CSS }));

    const start = { background: 'aurora', bend: 1.4, rim: 38, rainbow: 0.22, zoom: 1.06, ...(options.glass || {}) };
    const glass = LiquidGlass.create(stage, start);
    const state = { ...start };

    /* ---- drag the glass pieces ---- */
    const pieces = [...stage.querySelectorAll('[data-glass]')];
    const offsets = new Map(pieces.map((el) => [el, { x: 0, y: 0 }]));
    pieces.forEach((el) => {
      el.addEventListener('pointerdown', (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        el.setPointerCapture(e.pointerId);
        el.classList.add('is-dragging');
        const o = offsets.get(el), sx = e.clientX - o.x, sy = e.clientY - o.y;
        const s = stage.getBoundingClientRect();
        const b = el.getBoundingClientRect();
        // How far it can move and still stay inside the area.
        const min = { x: o.x - (b.left - s.left), y: o.y - (b.top - s.top) };
        const max = { x: o.x + (s.right - b.right), y: o.y + (s.bottom - b.bottom) };
        const move = (ev) => {
          o.x = Math.max(min.x, Math.min(max.x, ev.clientX - sx));
          o.y = Math.max(min.y, Math.min(max.y, ev.clientY - sy));
          el.style.translate = `${o.x}px ${o.y}px`;
        };
        const up = () => {
          el.classList.remove('is-dragging');
          el.removeEventListener('pointermove', move);
          el.removeEventListener('pointerup', up);
          el.removeEventListener('pointercancel', up);
        };
        el.addEventListener('pointermove', move);
        el.addEventListener('pointerup', up);
        el.addEventListener('pointercancel', up);
      });
      // Links inside the lab are for dragging, not navigating.
      if (el.tagName === 'A') el.addEventListener('click', (e) => e.preventDefault());
    });

    if (!panel) return glass;

    /* ---- controls ---- */
    const ui = document.createElement('div');
    ui.className = 'glab';
    const bgs = document.createElement('div');
    bgs.className = 'glab-bgs';
    bgs.setAttribute('role', 'group');
    bgs.setAttribute('aria-label', 'Background behind the glass');
    const choices = [['aurora', 'Glow'], ['stripes', 'Stripes']];
    if (options.image) choices.push([options.image, options.imageLabel || 'Photo']);
    choices.forEach(([value, label]) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = label;
      b.setAttribute('aria-pressed', String(value === state.background));
      b.addEventListener('click', () => {
        state.background = value;
        glass.set({ background: value });
        bgs.querySelectorAll('button').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
      });
      bgs.append(b);
    });
    ui.append(bgs);

    const outputs = {};
    SLIDERS.forEach(([key, label, min, max, step]) => {
      const l = document.createElement('label');
      const input = Object.assign(document.createElement('input'), { type: 'range', min, max, step, value: state[key] });
      const out = document.createElement('output');
      const show = () => (out.textContent = key === 'rim' ? `${Math.round(state[key])}px` : (+state[key]).toFixed(2));
      input.addEventListener('input', () => {
        state[key] = +input.value;
        glass.set({ [key]: state[key] });
        show();
      });
      show();
      outputs[key] = [input, show];
      l.append(label, input, out);
      ui.append(l);
    });

    const reset = document.createElement('button');
    reset.type = 'button';
    reset.className = 'glab-reset';
    reset.textContent = 'Reset';
    reset.addEventListener('click', () => {
      SLIDERS.forEach(([key]) => {
        state[key] = start[key];
        outputs[key][0].value = start[key];
        outputs[key][1]();
      });
      glass.set(Object.fromEntries(SLIDERS.map(([k]) => [k, start[k]])));
      offsets.forEach((o, el) => {
        o.x = o.y = 0;
        el.style.translate = '';
      });
    });
    ui.append(reset);
    panel.replaceChildren(ui);
    return glass;
  };

  window.GlassLab = { mount };
})();
