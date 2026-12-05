/* =============================================================================================
   TARS adaptation of Liquid Glass v2 by DivveFlow (@divwitholly).
   Original, unmodified: frontend/liquid-glass-kit/liquid-glass.js

   Additions for a transparent, always-on-top overlay window:
     clearOutside    true  → the canvas is transparent everywhere except the glass shapes (and
                             their soft shadow), so the real desktop shows around them.
     imagePlacement  {x, y, scale} → instead of scaling the background image to cover the area,
                             place it like a screenshot of the whole display: (x, y) is the window's
                             top-left on that display in CSS px, scale is image px per CSS px. The
                             glass then bends exactly what is behind it on screen.
     tint            0..1  → darken the glass slightly so white text stays readable on bright windows.
     autoRefresh     true  → re-scan for [data-glass] elements whenever the DOM changes (React
                             mounts and unmounts them as the UI changes mode).
   ---------------------------------------------------------------------------------------------
   Liquid Glass  ·  liquid-glass.js  ·  v2  ·  by DivveFlow (@divwitholly)
   ---------------------------------------------------------------------------------------------
   Real refracting glass for the web: edges bend the light behind them like a lens, with a rainbow
   fringe and a highlight that follows the pointer. One file, no libraries, no build step.
   Works with plain HTML, React, Next.js, Vue, Svelte, WordPress, or any site builder that lets you
   add custom code.

   HOW IT WORKS
   CSS can only blur what's behind an element, it can't bend it. So a WebGL canvas paints the
   background itself, and for every pixel inside a glass shape it looks that background up again
   at a slightly shifted position, shifted most at the curved edge. That's the bend.

   USE IT
     <section id="glass-stage">                 // the area that gets the glass background
       <div data-glass>I'm glass</div>           // any element inside it; its border-radius is used
     </section>

     <script src="liquid-glass.js"></script>
     <script>
       const glass = LiquidGlass.create('#glass-stage', { background: 'aurora' });
     </script>

   Leave out the container (LiquidGlass.create(null, {...}) or LiquidGlass.create({...})) to cover
   the whole page instead: the canvas then sits fixed behind everything.

   OPTIONS (all optional)
     background  'aurora' | 'stripes' | an image URL     what sits behind the glass
     selector    '[data-glass]'   which elements become glass (up to 12 visible at once)
     bend        1.4    how strongly the edge bends light
     rim         38     width of the curved edge, in px
     rainbow     0.22   colour split at the edge (0 = none)
     zoom        1.06   magnification in the middle
     shine       0.9    edge highlight strength
     shadow      0.4    soft shadow under each piece of glass
     maxDpr      1.5    resolution cap (2 = sharpest, 1 = lightest on the GPU)

   THE RETURNED OBJECT
     glass.set({ bend: 2 })     change options live
     glass.refresh()            re-scan after adding or removing glass elements
     glass.destroy()            remove the canvas and stop

   PERFORMANCE
   It only draws while the area is on screen and the tab is visible. With "reduce motion" switched
   on in the visitor's system, the background stops moving and it only redraws when something
   changes. An image background redraws only when something moves.
   ============================================================================================= */
(() => {
  'use strict';
  if (typeof window === 'undefined') return; // server-side rendering: nothing to do until the browser
  const MAX = 12;
  const DEFAULTS = { background: 'aurora', selector: '[data-glass]', bend: 1.4, rim: 38, rainbow: 0.22, zoom: 1.06, shine: 0.9, shadow: 0.4, maxDpr: 1.5, clearOutside: false, imagePlacement: null, tint: 0, autoRefresh: false };

  const VS = `#version 300 es
in vec2 a; void main(){ gl_Position = vec4(a, 0., 1.); }`;

  const FS = `#version 300 es
precision highp float;
#define MAX ${MAX}
uniform vec2 uRes; uniform float uCanvasH, uDpr, uTime;
uniform int uMode; uniform sampler2D uImg; uniform vec2 uImgSize;
uniform int uCount; uniform vec4 uRects[MAX]; uniform float uRadii[MAX];
uniform float uBend, uRim, uDisp, uZoom, uSpec, uShadow; uniform vec2 uLight;
uniform int uClear, uPlace; uniform vec3 uPlacement; uniform float uTint;
out vec4 outColor;

float sdBox(vec2 p, vec2 b, float r){ vec2 q = abs(p) - b + r; return length(max(q, 0.)) + min(max(q.x, q.y), 0.) - r; }
float blob(vec2 uv, vec2 c, float r){ vec2 d = (uv - c) * vec2(uRes.x / uRes.y, 1.); return exp(-dot(d, d) / (r * r)); }

/* ---- what's behind the glass ---- */
vec3 aurora(vec2 p){
  vec2 uv = p / uRes; float t = uTime * .35;
  vec3 c = vec3(.028, .032, .05);
  c += vec3(.48, .36, 1.0) * blob(uv, vec2(.28 + .18 * sin(t * 1.1), .34 + .16 * cos(t * .9)), .24);
  c += vec3(.22, .60, 1.0) * blob(uv, vec2(.68 + .16 * cos(t * .8), .42 + .2 * sin(t * 1.3)), .21);
  c += vec3(1.0, .68, .34) * blob(uv, vec2(.52 + .22 * sin(t * .7 + 2.), .72 + .12 * cos(t * 1.1)), .17);
  c += vec3(.66, .83, .98) * blob(uv, vec2(.14 + .1 * cos(t * 1.3), .78 + .1 * sin(t * .6)), .15);
  c += vec3(.95, .34, .72) * blob(uv, vec2(.86 + .08 * sin(t * 1.7), .16 + .1 * cos(t * .9 + 1.)), .13);
  return c * .9;
}
vec3 stripes(vec2 p){
  float s = (p.x + p.y * .58 - uTime * 60.) / 44.;
  float f = fract(s), aa = 1.3 / 44.;
  float band = smoothstep(-aa, aa, .25 - abs(f - .5));
  vec3 hue = mix(vec3(.62), .5 + .5 * cos(6.2831 * (floor(s) * .085 + p.y / uRes.y * .25 + vec3(0., .33, .67))), .85);
  return mix(vec3(.035, .04, .06), hue, band);
}
vec3 image(vec2 p){                                   /* image scaled to cover the area */
  if (uPlace == 1)                                    /* TARS: a display screenshot, placed where the window is */
    return texture(uImg, clamp((p + uPlacement.xy) * uPlacement.z / uImgSize, 0., 1.)).rgb;
  float s = max(uRes.x / uImgSize.x, uRes.y / uImgSize.y);
  vec2 size = uImgSize * s, off = (uRes - size) * .5;
  return texture(uImg, clamp((p - off) / size, 0., 1.)).rgb;
}
vec3 scene(vec2 p){ return uMode == 0 ? aurora(p) : uMode == 1 ? stripes(p) : image(p); }

/* red, green and blue bend by slightly different amounts: the rainbow fringe */
vec3 look(vec2 at, vec2 off){
  return vec3(scene(at + off * (1. - uDisp)).r, scene(at + off).g, scene(at + off * (1. + uDisp)).b);
}

vec3 glass(vec2 p, vec2 c, vec2 h, float r, float d){
  vec2 lp = p - c;
  float dist = -d;                                    /* how far inside the edge we are */
  float rim = max(4., min(uRim, min(h.x, h.y) * .9));
  float t = clamp(dist / rim, 0., 1.);
  float m = 1. - sqrt(max(0., 1. - (1. - t) * (1. - t)));   /* curved edge: 1 at the edge, 0 past the rim */

  /* which way the edge faces, from a softer copy of the shape so corners bend smoothly */
  float sr = min(max(r, rim * 1.2), min(h.x, h.y));
  vec2 n = vec2(sdBox(lp + vec2(1., 0.), h, sr) - sdBox(lp - vec2(1., 0.), h, sr),
                sdBox(lp + vec2(0., 1.), h, sr) - sdBox(lp - vec2(0., 1.), h, sr));
  n /= max(length(n), 1e-4);

  vec2 off = -n * m * rim * uBend;                    /* THE BEND: look inward, most at the edge */
  vec2 at = c + lp / uZoom;                           /* a little magnification in the middle */
  vec3 col = look(at, off) * 1.03 + .012;
  col -= max(col - .58, 0.) * .7;                     /* tame bright spots so white text stays readable */
  col = mix(col, vec3(0.), uTint);                    /* TARS: black tint, also keeps white text readable */

  /* highlights: the edge facing the light catches it, the opposite edge glows a little */
  vec2 L = uLight - c; L = length(L) > 1. ? normalize(L) : vec2(-.6, -.8);
  float edge = exp(-dist / 1.4), band = exp(-dist / (rim * .32));
  float s1 = pow(max(dot(n, L), 0.), 5.), s2 = pow(max(dot(n, -L), 0.), 5.) * .4;
  col += vec3(1.) * (s1 + s2) * (edge * .95 + band * .2) * uSpec;
  col += vec3(1.) * edge * .1;
  return col * (1. - .07 * m);
}

void main(){
  vec2 p = vec2(gl_FragCoord.x, uCanvasH - gl_FragCoord.y) / uDpr;   /* CSS pixels, top-left origin */
  vec3 col = scene(p);
  float best = 1e9; int k = -1; float shade = 0.;
  for (int i = 0; i < MAX; i++) {
    if (i >= uCount) break;
    vec2 h = uRects[i].zw * .5, c = uRects[i].xy + h;
    float r = min(uRadii[i], min(h.x, h.y));
    float d = sdBox(p - c, h, r);
    if (d < best) { best = d; k = i; }
    shade = max(shade, exp(-max(sdBox(p - c - vec2(0., 14.), h, r), 0.) / 22.) * step(0., d));
  }
  float sh = uShadow * .6 * shade;
  col *= 1. - sh;
  vec3 gcol = vec3(0.); float cover = 0.;
  if (k >= 0 && best < 1.) {
    vec2 h = uRects[k].zw * .5, c = uRects[k].xy + h;
    float r = min(uRadii[k], min(h.x, h.y));
    gcol = glass(p, c, h, r, best);
    cover = clamp(.5 - best, 0., 1.);
    col = mix(col, gcol, cover);
  }
  /* TARS: premultiplied alpha. Glass where the shapes are, a dark shadow around them, clear elsewhere. */
  if (uClear == 1) outColor = vec4(gcol * cover, cover + sh * (1. - cover));
  else outColor = vec4(col, 1.);
}`;

  const BUILT_IN = { aurora: 0, stripes: 1 };
  const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');

  const create = (target, options) => {
    if (target && typeof target === 'object' && !(target instanceof Element)) [target, options] = [null, target];
    const host = typeof target === 'string' ? document.querySelector(target) : target;
    const page = !host;
    const S = { ...DEFAULTS, ...(options || {}) };
    const root = host || document.body;

    const canvas = document.createElement('canvas');
    canvas.setAttribute('aria-hidden', 'true');
    canvas.className = 'liquid-glass-canvas';
    const gl = canvas.getContext('webgl2', { antialias: false, alpha: !!S.clearOutside, premultipliedAlpha: true });

    if (!gl) {
      // No WebGL2 (very rare): plain frosted CSS glass so everything still looks right.
      const st = document.createElement('style');
      st.textContent = `${S.selector}{background:rgba(255,255,255,.08);-webkit-backdrop-filter:blur(18px) saturate(1.6);backdrop-filter:blur(18px) saturate(1.6);box-shadow:inset 0 1px 0 rgba(255,255,255,.35),inset 0 0 0 1px rgba(255,255,255,.18)}`;
      document.head.append(st);
      return { set() {}, refresh() {}, destroy() { st.remove(); }, supported: false };
    }

    if (page) {
      // Whole page: canvas fixed behind everything, and the page itself must not paint over it.
      Object.assign(canvas.style, { position: 'fixed', inset: '0', width: '100vw', height: '100vh', zIndex: '-1', pointerEvents: 'none' });
      document.documentElement.style.background = 'transparent';
      document.body.style.background = 'transparent';
      document.body.prepend(canvas);
    } else {
      // One area: canvas fills it, behind its content. isolation keeps the canvas inside this area.
      if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
      host.style.isolation = 'isolate';
      host.style.overflow = host.style.overflow || 'hidden';
      Object.assign(canvas.style, { position: 'absolute', inset: '0', width: '100%', height: '100%', zIndex: '-1', pointerEvents: 'none', borderRadius: 'inherit' });
      host.prepend(canvas);
    }

    const compile = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      return s;
    };
    const prog = gl.createProgram();
    gl.attachShader(prog, compile(gl.VERTEX_SHADER, VS));
    gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FS));
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
    gl.useProgram(prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const aLoc = gl.getAttribLocation(prog, 'a');
    gl.enableVertexAttribArray(aLoc);
    gl.vertexAttribPointer(aLoc, 2, gl.FLOAT, false, 0, 0);
    const U = {};
    ['uRes', 'uCanvasH', 'uDpr', 'uTime', 'uMode', 'uImg', 'uImgSize', 'uCount', 'uRects', 'uRadii', 'uBend', 'uRim', 'uDisp', 'uZoom', 'uSpec', 'uShadow', 'uLight', 'uClear', 'uPlace', 'uPlacement', 'uTint'].forEach((k) => (U[k] = gl.getUniformLocation(prog, k)));

    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array([8, 9, 13, 255]));
    gl.uniform1i(U.uImg, 0);

    let img = null, els = [], W = 0, H = 0, DPR = 1, raf = 0, visible = true, dirty = true, lastKey = '';
    const light = { x: 0, y: 0, set: false };
    const t0 = performance.now();

    const loadImage = (src) => {
      img = null;
      const im = new Image();
      im.crossOrigin = 'anonymous'; // the image's server must allow this (most CDNs do)
      im.onload = () => {
        gl.activeTexture(gl.TEXTURE0);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, im);
        img = im;
        dirty = true;
      };
      im.src = src;
    };
    if (!(S.background in BUILT_IN)) loadImage(S.background);

    const box = () => (page ? { left: 0, top: 0, width: innerWidth, height: innerHeight } : host.getBoundingClientRect());

    const resize = () => {
      const b = box();
      DPR = Math.min(devicePixelRatio || 1, S.maxDpr);
      W = b.width;
      H = b.height;
      canvas.width = Math.max(1, Math.round(W * DPR));
      canvas.height = Math.max(1, Math.round(H * DPR));
      gl.viewport(0, 0, canvas.width, canvas.height);
      dirty = true;
    };

    const refresh = () => {
      els = [...root.querySelectorAll(S.selector)];
      // The canvas draws the glass, so the element itself must be see-through.
      els.forEach((el) => {
        el.style.background = 'transparent';
        el.style.backdropFilter = el.style.webkitBackdropFilter = 'none';
      });
      dirty = true;
    };

    const frame = (now) => {
      raf = requestAnimationFrame(frame);
      if (!visible || document.hidden) return;
      const origin = box();
      const rects = [], radii = [];
      for (const el of els) {
        if (radii.length >= MAX) break;
        const b = el.getBoundingClientRect();
        const x = b.left - origin.left, y = b.top - origin.top;
        if (!b.width || y + b.height < -60 || y > H + 60 || x + b.width < -60 || x > W + 60) continue;
        rects.push(x, y, b.width, b.height);
        const cr = getComputedStyle(el).borderTopLeftRadius;
        radii.push(cr.endsWith('%') ? (parseFloat(cr) / 100) * Math.min(b.width, b.height) : parseFloat(cr) || 0);
      }
      // Skip the frame when nothing can have changed (still background and nothing moved).
      const animated = S.background in BUILT_IN && !reduceMotion.matches;
      const key = rects.map(Math.round).join(',') + '|' + Math.round(light.x) + ',' + Math.round(light.y) + '|' + W + 'x' + H;
      // TARS: a transparent canvas with no glass on it draws nothing, so don't keep animating it
      // while the overlay is hidden.
      if (S.clearOutside && radii.length === 0 && !dirty && key === lastKey) return;
      if (!animated && !dirty && key === lastKey) return;
      lastKey = key;
      dirty = false;

      const n = radii.length;
      while (rects.length < MAX * 4) rects.push(0, 0, 0, 0);
      while (radii.length < MAX) radii.push(0);
      const mode = S.background in BUILT_IN ? BUILT_IN[S.background] : img ? 2 : 0;
      gl.uniform2f(U.uRes, W, H);
      gl.uniform1f(U.uCanvasH, canvas.height);
      gl.uniform1f(U.uDpr, DPR);
      gl.uniform1f(U.uTime, reduceMotion.matches ? 4 : (now - t0) / 1000);
      gl.uniform1i(U.uMode, mode);
      if (img) gl.uniform2f(U.uImgSize, img.naturalWidth, img.naturalHeight);
      gl.uniform1i(U.uCount, n);
      gl.uniform4fv(U.uRects, rects);
      gl.uniform1fv(U.uRadii, radii);
      gl.uniform1f(U.uBend, S.bend);
      gl.uniform1f(U.uRim, S.rim);
      gl.uniform1f(U.uDisp, S.rainbow);
      gl.uniform1f(U.uZoom, S.zoom);
      gl.uniform1f(U.uSpec, S.shine);
      gl.uniform1f(U.uShadow, S.shadow);
      gl.uniform2f(U.uLight, light.set ? light.x : W * 0.3, light.set ? light.y : H * 0.2);
      gl.uniform1i(U.uClear, S.clearOutside ? 1 : 0);
      gl.uniform1f(U.uTint, S.tint || 0);
      const place = S.imagePlacement;
      gl.uniform1i(U.uPlace, place && img ? 1 : 0);
      gl.uniform3f(U.uPlacement, place ? place.x : 0, place ? place.y : 0, place ? place.scale : 1);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    };

    const onPointer = (e) => {
      const b = box();
      light.x = e.clientX - b.left;
      light.y = e.clientY - b.top;
      light.set = true;
    };
    const onResize = () => resize();
    const ro = new ResizeObserver(onResize);
    ro.observe(page ? document.documentElement : host);
    addEventListener('resize', onResize, { passive: true });
    addEventListener('pointermove', onPointer, { passive: true });
    const io = page ? null : new IntersectionObserver(([e]) => { visible = e.isIntersecting; dirty = true; }, { rootMargin: '100px' });
    io?.observe(host);

    // TARS: React mounts and unmounts glass elements as the UI changes mode.
    let pending = 0;
    const mo = S.autoRefresh
      ? new MutationObserver(() => {
          if (pending) return;
          pending = requestAnimationFrame(() => { pending = 0; refresh(); });
        })
      : null;
    mo?.observe(root, { childList: true, subtree: true });

    resize();
    refresh();
    raf = requestAnimationFrame(frame);

    return {
      supported: true,
      canvas,
      set(next) {
        const bg = S.background;
        Object.assign(S, next);
        if (next.background && next.background !== bg && !(next.background in BUILT_IN)) loadImage(next.background);
        if (next.selector) refresh();
        if (next.maxDpr) resize();
        dirty = true;
      },
      refresh,
      destroy() {
        cancelAnimationFrame(raf);
        cancelAnimationFrame(pending);
        mo?.disconnect();
        ro.disconnect();
        io?.disconnect();
        removeEventListener('resize', onResize);
        removeEventListener('pointermove', onPointer);
        canvas.remove();
        gl.getExtension('WEBGL_lose_context')?.loseContext();
      },
    };
  };

  // v1 compatibility: LiquidGlass.init(options) covers the whole page.
  let pageGlass = null;
  window.LiquidGlass = {
    create,
    init: (options) => (pageGlass = create(null, options)),
    set: (o) => pageGlass?.set(o),
    refresh: () => pageGlass?.refresh(),
  };
})();
