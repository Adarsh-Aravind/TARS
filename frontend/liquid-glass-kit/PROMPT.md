# Liquid glass: copy-paste AI prompt

Paste everything in the box below into Claude, ChatGPT or any coding assistant. Fill in the two lines in square brackets first.

---

```
Build me a "liquid glass" effect: real refracting glass, not a CSS blur.

My project: [e.g. "plain HTML/CSS", "React + Vite", "Next.js App Router", "Vue 3", "a site builder with a custom-code box"]
Where I want it: [e.g. "the hero section", "a card grid", "behind the whole page"]

How it must work:
1. CSS backdrop-filter can only blur, it can't bend light. So put a WebGL2 <canvas> behind the
   chosen area (position: absolute; inset: 0; z-index: -1; pointer-events: none, with the area set
   to position: relative; isolation: isolate). The canvas draws the area's background itself (an
   animated soft-colour glow, or an image scaled to cover), so it knows every pixel behind the glass.
2. Elements inside the area with the attribute data-glass become glass. Every frame, read each one's
   getBoundingClientRect() (relative to the area) and border-radius (resolve % values), and pass
   them to the shader as uniform arrays (up to 12). Make those elements' own background transparent.
3. In the fragment shader, find the nearest glass shape for each pixel using a rounded-rectangle
   signed distance function (SDF). Inside a shape:
   - Edge profile: t = clamp(distanceInsideEdge / rimWidth, 0, 1);
     m = 1 - sqrt(1 - (1 - t)^2)   (1 at the edge, 0 by rimWidth, like a curved lens)
   - Edge direction n: finite differences of the SDF, using a slightly rounder copy of the shape
     so the bend flows smoothly around corners.
   - THE BEND: sample the background at (centre + localPos / zoom) + (-n * m * rimWidth * bend).
     zoom ≈ 1.06 gives slight magnification in the middle.
   - Rainbow fringe: sample red, green and blue with the offset scaled by (1 - 0.22), 1, (1 + 0.22).
   - Highlight: a thin bright line on the edge facing the light (light = pointer position), using
     pow(max(dot(n, lightDir), 0), 5), plus a fainter one on the opposite edge.
   - Tame bright spots inside the glass (col -= max(col - 0.58, 0) * 0.7) so white text stays
     readable.
   - A soft shadow just below each shape. Anti-alias the shape edge over 1px.
4. Defaults: rimWidth 38px, bend 1.4, dispersion 0.22, zoom 1.06, highlight 0.9.
   Return an object with set(options), refresh() and destroy().
5. Performance: only render while the area is on screen (IntersectionObserver) and the tab is
   visible; cap devicePixelRatio at 1.5; with an image background, skip frames when nothing moved;
   respect prefers-reduced-motion with a still background.
6. Fallback: without WebGL2, give [data-glass] a normal CSS frosted glass
   (rgba white 8% + backdrop-filter: blur(18px) saturate(1.6) + a 1px inner highlight).

Write it as one self-contained JavaScript file with no libraries, then show me exactly how to use
it in my project (including cleanup on unmount if it's a component framework).
```

---

**Tip:** if the glass looks flat, raise `bend` (2–3) and `rim` (50–70). It looks best over something with detail, such as stripes, text or a photo.
