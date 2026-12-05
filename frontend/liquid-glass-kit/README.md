# Liquid Glass Kit

Real glass for the web. The edges bend the light behind them like a lens, with a rainbow fringe and a highlight that follows the pointer. It's one JavaScript file with no libraries and no build step.

Made by DivveFlow (@divwitholly).

## What's in here

| File | What it is |
|---|---|
| `liquid-glass.js` | The effect. This is the only file you need. |
| `glass-lab.js` | Optional playground: drag the glass, switch backgrounds, adjust it with sliders. |
| `index.html` | A demo page that uses both. |
| `PROMPT.md` | A copy-paste prompt if you'd rather have an AI build it into your project. |

## See the demo

Browsers block WebGL pages opened straight from a file, so run any small local server in this folder, for example:

```bash
python3 -m http.server 8000      # then open http://localhost:8000
npx serve .                      # or this, if you use Node
```

## How to use it

1. Pick an **area** (a section, a hero, a card grid).
2. Add `data-glass` to the elements inside it that should be glass.
3. Start the script:

```html
<section id="glass-stage">
  <div data-glass class="card">I'm glass</div>
</section>

<script src="liquid-glass.js"></script>
<script>
  const glass = LiquidGlass.create('#glass-stage', { background: 'aurora' });
</script>
```

Give glass elements a `border-radius` and some padding; the script uses their real size and shape. The area gets its background from the script (a moving glow, stripes or your own image), so the glass has something to bend.

**Whole page instead of one area:** call `LiquidGlass.create({ background: 'aurora' })` with no area. The canvas then sits fixed behind the entire page.

### React / Next.js

```jsx
import { useEffect, useRef } from 'react';
import './liquid-glass.js'; // or load it with a <script> tag; it adds window.LiquidGlass

export default function GlassHero() {
  const ref = useRef(null);
  useEffect(() => {
    const glass = window.LiquidGlass.create(ref.current, { background: 'aurora' });
    return () => glass.destroy();
  }, []);
  return (
    <section ref={ref} style={{ height: 520, borderRadius: 32 }}>
      <div data-glass style={{ borderRadius: 32, padding: 28 }}>I'm glass</div>
    </section>
  );
}
```

In Next.js, put it in a client component (`'use client'`), because it needs the browser.

### Vue

```vue
<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue';
import './liquid-glass.js';
const stage = ref(null);
let glass;
onMounted(() => (glass = window.LiquidGlass.create(stage.value, { background: 'aurora' })));
onBeforeUnmount(() => glass?.destroy());
</script>

<template>
  <section ref="stage" style="height: 520px">
    <div data-glass style="border-radius: 32px; padding: 28px">I'm glass</div>
  </section>
</template>
```

### Site builders (Webflow, Framer, WordPress, Squarespace, Shopify…)

1. Host `liquid-glass.js` somewhere public: your builder's file uploads, a GitHub Gist served through jsDelivr, or your own server.
2. In the builder's **custom code** area (usually "Footer" or "Before `</body>`"), paste the two `<script>` lines above, using the file's full URL.
3. Give your area an ID, such as `glass-stage`, and add the custom attribute `data-glass` to the elements that should be glass.
4. Check the published or preview page. Most builders don't run custom code inside the editor.

## Options

```js
const glass = LiquidGlass.create('#glass-stage', {
  background: 'aurora',  // 'aurora', 'stripes', or an image URL: 'https://…/photo.jpg'
  selector: '[data-glass]', // which elements are glass
  bend: 1.4,             // how strongly the edge bends light
  rim: 38,               // width of the curved edge (px)
  rainbow: 0.22,         // colour split at the edge (0 = none)
  zoom: 1.06,            // magnification in the middle
  shine: 0.9,            // edge highlight
  shadow: 0.4,           // soft shadow under the glass
  maxDpr: 1.5,           // resolution cap: 2 = sharpest, 1 = lightest
});

glass.set({ bend: 2.5 });  // change live
glass.refresh();           // after adding or removing glass elements
glass.destroy();           // remove it
```

An image background must allow cross-origin loading. Images on your own domain and most CDNs (including Unsplash) work.

## The playground (optional)

```html
<section id="lab"> …glass pieces with data-glass… </section>
<div id="lab-controls"></div>
<script src="liquid-glass.js"></script>
<script src="glass-lab.js"></script>
<script>GlassLab.mount('#lab', '#lab-controls', { image: 'https://…/photo.jpg' });</script>
```

## How it works

CSS `backdrop-filter` can only blur what's behind an element; it can't bend it. So this script puts a WebGL canvas behind the area, and the canvas draws the background itself. For every pixel inside a glass shape, it looks the background up again at a slightly shifted position. The shift is biggest at the curved edge and zero in the middle, which is what makes it look like a lens. Red, green and blue are shifted by slightly different amounts to create the rainbow fringe.

## Performance

- It only draws while the area is on screen and the tab is visible.
- With an image background, it redraws only when something moves.
- Visitors with "reduce motion" switched on get a still background.
- For the lightest version, use `maxDpr: 1` and an image background.

## Limits

- The glass bends the **background the script draws**, not other HTML on your page.
- Up to 12 glass pieces can be on screen per area. Don't nest glass inside glass.
- On browsers without WebGL2 (very rare now), it falls back to normal frosted CSS glass.

Free to use in personal and client projects. A credit or a tag is appreciated.
