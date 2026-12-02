# Dream Loop: harness workflow

An objective harness replaces the LLM judge. LLMs are poor at comparing two images: they miss small
differences, can't measure positions or colors, and stop early. Here, numbers decide what's wrong, where, by
how much, and whether a change helped. You build the content. A numerical optimizer sets every continuous
value. Only measured improvements are kept.

`H` = `<this skill>/scripts/harness`.
- Setup: run `cd $H && npm install` once (if npm's cache isn't writable, add `--cache .dream-loop/npm-cache`).
  Python tools run with `uv run`.
- Never run a dev server in the foreground: it never returns. The harness serves the project itself.
- `capture.mjs` and `tune.mjs` drive headless Chromium on the GPU. Inside an agent sandbox the browser can't
  launch. Start one shared browser with escalated permissions, `node $H/browser.mjs --port 9333`, keep it
  running, and `export DREAM_CDP=http://127.0.0.1:9333`.

## Tools

| tool | what it does |
|---|---|
| `analyze_target.py` | Target → camera FOV and metric depth (MoGe-3), one mask per named element (SAM 3.1), `regions.json` (bbox, color, depth, 3D position per element), `overlay.jpg` to check. |
| `depth_mesh.py` | Measured blockout: depth-shell meshes for terrain-like elements (geometry only), optionally continued behind occluders (`--extend`), plus `rig.json` (camera FOV, pitch, roll). |
| `dream-runtime.js` | Scene side of the contract: tunable params, deterministic capture mode, element tagging, ID and depth passes, moved-camera views. |
| `capture.mjs` | Deterministic capture: `beauty.png`, `ids.png`, `depth.bin`, `meta.json`, plus the same from three moved cameras (`views/`). Refuses builds that read target data. |
| `score.py` | The judge (see below). |
| `tune.mjs` | Optimizer, ~100 renders/s. CMA-ES on any params against the score itself (`--loss match`, default). `--mode color-match` solves element colors directly. |
| `gen_image.py` | Textures, maps, panoramas and asset images through fal (reference crops allowed, any aspect ratio). |
| `browser.mjs` | One shared headless Chromium for sandboxed agents. |
| `progress.py` | Charts the ledger; overlays several runs. |
| `scaffold.py` | Starting build in seconds: measured shells, sky, lights, HUD placeholders, one module per element. |
| `try.mjs` | One call per experiment: tune, capture, score, keep (commit) or restore. `--keep` / `--restore-best` for rebuild checkpoints. |
| `map.py` | `.dream-loop/map.md`: where every element's code, params and assets live. |
| `around.py` | Look-around check (with `capture.mjs --around 1`): holes, back faces and camera-locked parts in 11 views away from the target camera. |
| `alive.py` | Motion check (with `capture.mjs --clip 1`): does each planned motion move smoothly, does anything flicker, does every frame keep the look. |
| `rebuild.mjs` | At a plateau: rebuilds the top elements from scratch in parallel fresh agent sessions (git worktrees), merges the winners, scores the result. |

### The score

`match`: 100 is the target, 0 is a blank image filled with the target's mean color. Unrelated pictures score near or
below 0. Each pixel's error is a weighted sum:
- 35% coarse color (16 px blur, CIELAB): color, lighting, layout.
- 30% structure (mid-scale SSIM): shapes and edges.
- 20% detail (amount of 1-8 px texture, not its position).
- 15% pixel difference (~2 px).

Before the error is measured, every region may slide up to 16 px to its best local alignment, and the slide costs a
small placement penalty. A 3D build is never registered to the pixel. Small misplacement therefore costs a little,
not as much as wrong content: what moves the score is the right things, in the right colors and light, in roughly
the right places. Each element row shows its `slide` in px.

For each element, the report gives its score (100 = like the target, 0 = like blank), "points available" (how much
`match` rises if the element were perfect) and directions: EV, hue, chroma, contrast, missing or excess detail, and
from the ID pass, IoU and pixels to move or scale. It also gives worst tiles, the camera correction in degrees, focus
packs and the ratchet verdict.

Calibration (measured on two targets):

| image | match |
|---|---:|
| the target shifted 4 px | ~96 |
| the target warped by 12 px | ~89 |
| an image-model redraw that looks identical | ~73 |
| a redraw with the same layout, different details | ~55 |
| a heavy redraw (layout partly changed) | ~43 |
| a different picture of the same genre | ~20 |
| blank / unrelated picture | ≤0 |

## Rules

- **Allowed:** color and texture derived from the target. Image models can extract albedo, normal or bump maps,
  decals and clean asset images from target crops. Geometry can be measured from the target. Distant backdrops
  and skyboxes can use reference-derived panoramas.
- **Banned:** any version of the target placed in front of the camera to fool the scorer (cards, projections,
  warped copies, screen-locked overlays).
- **Banned:** baked lighting. Albedo is de-lit. Every surface is lit by the scene's lights (standard lit
  materials, or custom shaders built on the engine's lighting), plus atmosphere and post-processing. A shader that
  lights itself from its own constants is baked lighting, even if it's procedural.
- `score.py` enforces the rules:
  - Lights off: every capture also renders with all lights and fog off. A surface that keeps more than half its
    brightness has its lighting painted in.
  - Depth: each element must render near the target's measured distance.
  - Moved cameras: tracked texture must move exactly as static geometry would.
  A focus element that fails makes the ratchet REJECT the change. Skies and other surfaces with no measured depth
  may emit light.

## Steps

### 1. Decompose the target

1. Lock `.dream-loop/target.png` (see SKILL.md).
2. Write `.dream-loop/elements.json`: every visually distinct thing in the target, in paint order (background
   first; later entries win overlaps):
   ```json
   {"elements": [
     {"id": "sky", "prompts": ["sky"], "fill": [0, 0, 1920, 500], "depth_range": [5000, null], "description": "..."},
     {"id": "<object>", "prompts": ["<what SAM should find>"], "box": [x0, y0, x1, y1], "description": "..."},
     {"id": "<object SAM misses by text>", "box_prompts": [[x0, y0, x1, y1]], "box_prompt_text": "<noun>"},
     {"id": "<ui widget>", "kind": "ui", "rects": [[x0, y0, x1, y1]], "description": "..."}
   ]}
   ```
   - `prompts`: SAM text prompts (instances are unioned).
   - `box`: clips the masks.
   - `fill`: claims still-unassigned pixels (canopy, mist, sky, ground).
   - `depth_range`: metres; sky counts as infinite.
   - `kind: "ui"`: screen overlays.
   - To fix a mask: `point_prompts` `[[x, y, 1|0], ...]`, `close`/`open`/`fill_holes`, `subtract`. Use
     `polygons` only as a last resort.
   - `--relabel` rebuilds labels without new SAM calls.
3. `uv run $H/analyze_target.py .dream-loop`. Check `target/overlay.jpg`: every element right, under 2% unassigned.

### 2. Starting build (seconds, not minutes)

1. `uv run $H/scaffold.py . [--level-ref <water or flat ground>]`. From the target analysis it generates a measured,
   lit, tunable project: depth shells for every solid element (with seam skirts and a backstop so occlusion edges
   don't crack), a sky dome from the target's sky colours by elevation, discs for far sky objects, HUD placeholders
   at the UI rectangles, camera/sun/sky light/fog/exposure params, and **one module per element**
   (`src/elements/<id>.js`: build / params / apply / update). Replacing an element means rewriting its module only,
   so parallel workers never touch the same files.
2. Fit the lights and colours: `node $H/tune.mjs --root . --params 'sun.*,hemi.*,fog.*,exposure'`, then
   `--mode color-match --params '*.albedo.*'`.
3. `node $H/try.mjs --root . --init` commits this as the baseline and scores it. `uv run $H/map.py . --report <it>`
   writes `.dream-loop/map.md`: where every element's code, params and assets live. Read it instead of searching.

Measured: the scaffold plus a 45-second tune scores like a hand-written blockout that took 20 minutes.

### 3. Rounds of parallel workers

Most of a loop's time is model round trips, not tools, and one serial agent plateaus. Work in rounds instead:

1. `node $H/rebuild.mjs start --root . --baseline <latest kept report> --elements <top 4-8 by points available>
   --minutes 15`. Each element gets its own git worktree and a fresh agent session with one job: make that element
   match (replace its module). Workers evaluate every version with one `try.mjs` call.
2. `rebuild.mjs status`; don't do the workers' jobs meanwhile.
3. `rebuild.mjs merge`: merges every worker that beat the baseline and passes the real-3D checks, then scores the
   result. Keep it if the frame `match` rose; revert any merge that breaks a check.
4. Next round with the new top elements. Measured: from a scaffold at 22, one round of six 15-minute workers reached
   36-40 (a serial run needed about 100 minutes for 40).

### The loop (small fixes between rounds)

For a single change, one call does everything: `node $H/try.mjs --root . --focus <id> [--tune '<id>.*'] --why "..."`
tunes, captures, scores, and keeps the change (commit) or restores the last kept state, printing about six lines.
Don't capture, score or back up by hand. Open images only when the numbers can't tell you what's wrong.

### Rebuild on plateau

At a plateau, the elements with the most points available are stuck in local optima that edits can't leave.
Rebuilding them from scratch, each in a fresh agent session, measurably works: on a plateaued build (40.1), three
parallel 25-minute rebuilds of its top elements gained +0.9, +1.9 and +1.3 alone and +4.3 merged, while the same
build's own in-session rebuild gained +0.6.

1. `node $H/rebuild.mjs start --root . --baseline <latest accepted report.json> --elements <top 3 by points
   available> [--cli codex|claude] [--model <id>]`. It commits the build as the baseline, gives each element a git
   worktree and a fresh agent session with one job: replace that element's implementation (25 minutes).
2. `node $H/rebuild.mjs status --root .` every few minutes. Don't do the workers' jobs yourself meanwhile.
3. `node $H/rebuild.mjs merge --root .` merges every rebuild that beat the baseline (best first), then captures and
   scores the merged build. On a merge conflict it stops and says how to resolve it (keep both sides' removals and
   both sides' additions); resolve, commit, rerun merge.
4. Keep the merged build if it beats the baseline. Resume the loop from it, and rebuild again at the next plateau.
   Stop when a round of rebuilds doesn't beat its baseline.

If you can't start agent sessions (no CLI available), rebuild the top element yourself the same way: replace it
entirely, judge only the final result against the baseline, keep it if the frame `match` improved.

### 4. Exit the match stage

The decision is numeric:
- **Rounds:** stop when a round of parallel workers doesn't beat its baseline (or gains less than 1 point).
- **Plateau (serial work):** `uv run $H/progress.py .dream-loop --plateau` reports PLATEAU when the best `match` rose
  less than 0.5 in 10 minutes. Don't keep tweaking: start a round.
- **Budget:** stop when the user's time or cost budget is spent.

Then the two stages below.

## After the match: a world, not a still

Matching one frame optimizes one viewpoint at one instant. Two more stages make it a real place. Each has its own
numbers and ratchet, and the target-view `match` is a guard throughout: a change may cost it at most 1.0.

### 5. Generalize: look around

The target shows one view. Everything outside it, beside it and behind it must exist too, built for any camera.

1. `node $H/capture.mjs --root . --out .dream-loop/captures/<label> --around 1`, then `score.py` (target view) and
   `uv run $H/around.py .dream-loop <capture> --label <label> --score <score report.json>`. It renders 11 views
   (turned 45-180 deg either way, looking up and down, a step forward and back) and reports `completeness`
   (100 - mean % of the view below the horizon that shows nothing or only sky), back faces per element, and
   camera-locked parts. Look at its `sheet.jpg`.
2. Fix the worst views first:
   - Ground and terrain continue past the frame in every direction, in the style the target implies (its
     materials, vegetation and lighting), with real geometry, not a backdrop.
   - Measured shells become solids: rock, cliffs, walls and terrain get backs, sides and thickness. Thin things
     (leaves, cloth, banners, water sheets) may show their back; solid things may not.
   - The sky covers the whole sphere, consistent with the target's (same sun, palette, cloud style).
   - Nothing may be fixed to the screen or decided from the target camera's pose.
3. Ratchet: `around.py --prev <last kept around report> --score <score report>`. Keep a change if completeness
   rose by >= 0.5 (or it fixed a camera-locked part) and the target view fell by no more than 1.0.
4. Exit when completeness >= 95, or it rises less than 2 in 10 minutes.

### 6. Alive: motion

A still-optimized scene is frozen. Make it feel alive, the way a player notices in the first ten seconds.

1. Write `.dream-loop/motion.json`: `{"motions": [{"element": "<id>", "motion": "<what moves and how>", "size":
   "subtle|medium|large"}]}`. Be creative and specific, like the game's art director. Go element by element, then
   add the life the target implies but can't show:
   - wind in foliage, grass, hair, cloth, banners;
   - water flow, foam, ripples, spray, drips;
   - clouds drifting, light shafts shimmering, distant birds;
   - mist and dust drifting, embers, pollen, insects;
   - lights flickering, signals pulsing, screens and machines working;
   - characters breathing, shifting weight, glancing around.
   Add one or two small surprises a player would smile at. Every motion is plausible for this world, sized to the
   scale, continuous (no visible loop seams), and moves `subtle` (breathing, slow drift), `medium` (sway, flow) or
   `large` (crossing birds, swinging lamps). Elements with no entry stay still.
2. Animate from `dream.time()` only (the capture clock), with params for speed and amplitude.
3. `node $H/capture.mjs ... --clip 1` renders t = 0-4 s from the target camera. `uv run $H/alive.py .dream-loop
   <capture> --label <label> --prev <last kept alive report>` checks every plan entry moves enough without
   jitter, that nothing flickers, and that no frame falls more than 1.5 below the t = 0 still. Look at its
   `motion.jpg`. Keep a change if more plan entries pass with no new flicker and the still holds.
4. Exit when every plan entry passes.

Show the user compare.jpg and `progress.py`. Don't stop because it "looks close".
