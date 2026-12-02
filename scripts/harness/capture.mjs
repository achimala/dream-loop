#!/usr/bin/env node
// Deterministic capture of the scene for scoring.
//   node capture.mjs --root <project> [--page index.html] --out <dir> [--size WxH (default: target size)] [--dl <project>/.dream-loop] [--set k=v,...]
// Writes beauty.png (full page incl. DOM UI overlays), ids.png (element ID pass, if the scene tags elements), depth.bin
// (float32 view depth, row-major from the top), meta.json (camera, params, missing tags, page errors, frame time), and
// views/v1, views/v2: the same passes from two moved cameras (offsets scale with the scene's depth), which score.py
// uses to check the build is real 3D (anything that only works from the target camera fails there).
// --views none skips them. Fails if the page tried to read target data.
import fs from 'node:fs';
import path from 'node:path';
import { arg, serve, launchBrowser, openScene, writePNG } from './lib.mjs';

const root = path.resolve(arg('root', '.'));
const page = arg('page', 'index.html');
const dl = path.resolve(arg('dl', path.join(root, '.dream-loop')));
const out = path.resolve(arg('out', path.join(dl, 'captures', 'latest')));
const regions = JSON.parse(fs.readFileSync(path.join(dl, 'target', 'regions.json'), 'utf8'));
const [W, H] = (arg('size') || `${regions.width}x${regions.height}`).split('x').map(Number);
fs.mkdirSync(out, { recursive: true });

const { server, port, violations } = await serve(root);
const browser = await launchBrowser();
const t0 = Date.now();
let code = 0;
try {
  const { page: pg, errors } = await openScene(browser, port, page, W, H);
  const loadMs = Date.now() - t0;
  // --set k=v,k=v overrides params for this capture only (e.g. novel views: camera.yaw=8,camera.x=2)
  if (arg('set')) {
    const ov = Object.fromEntries(String(arg('set')).split(',').map((kv) => { const [k, v] = kv.split('='); return [k.trim(), parseFloat(v)]; }));
    await pg.evaluate((o) => window.__dream.set(o), ov);
  }
  await pg.evaluate(() => window.__dream.frame());
  await pg.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  await pg.evaluate(() => window.__dream.frame());
  await pg.screenshot({ path: path.join(out, 'beauty.png') });
  // frame cost: N synchronous frames with a GPU finish
  const frameMs = await pg.evaluate(() => {
    const d = window.__dream; const c = document.querySelector('canvas'); const gl = c && (c.getContext('webgl2') || c.getContext('webgl'));
    d.frame(); gl && gl.finish();
    const t = performance.now(); for (let i = 0; i < 10; i++) { d.frame(); gl && gl.finish(); }
    return (performance.now() - t) / 10;
  });
  const indexMap = Object.fromEntries(regions.elements.map((e) => [e.id, e.index]));
  const tagged = await pg.evaluate(() => window.__dream.elementIds());
  const hasDepth = await pg.evaluate(() => typeof window.__dream.depthPixels === 'function');
  const passes = async (dir) => {
    fs.mkdirSync(dir, { recursive: true });
    if (tagged.length) {
      const px = await pg.evaluate((m) => window.__dream.idPixels(m), indexMap);
      const buf = Buffer.from(px.data, 'base64'), rgba = new Uint8Array(px.w * px.h * 4);
      for (let y = 0; y < px.h; y++) buf.copy(rgba, y * px.w * 4, (px.h - 1 - y) * px.w * 4, (px.h - y) * px.w * 4);
      writePNG(path.join(dir, 'ids.png'), px.w, px.h, rgba);
    }
    if (hasDepth) {
      const d = await pg.evaluate(() => window.__dream.depthPixels());
      const raw = Buffer.from(d.data, 'base64'), rowB = d.w * 4, flipped = Buffer.alloc(raw.length);
      for (let y = 0; y < d.h; y++) raw.copy(flipped, y * rowB, (d.h - 1 - y) * rowB, (d.h - y) * rowB);
      fs.writeFileSync(path.join(dir, 'depth.bin'), flipped);
      return { w: d.w, h: d.h, f32: new Float32Array(flipped.buffer, flipped.byteOffset, d.w * d.h) };
    }
    return null;
  };
  const depth = await passes(out);
  // lights-off pass for the baked-lighting check
  if (await pg.evaluate(() => typeof window.__dream.lightsOffPixels === 'function')) {
    const px = await pg.evaluate(() => window.__dream.lightsOffPixels());
    const buf = Buffer.from(px.data, 'base64'), rgba = new Uint8Array(px.w * px.h * 4);
    for (let y = 0; y < px.h; y++) buf.copy(rgba, y * px.w * 4, (px.h - 1 - y) * px.w * 4, (px.h - y) * px.w * 4);
    writePNG(path.join(out, 'lightsoff.png'), px.w, px.h, rgba);
    const on = await pg.evaluate(() => window.__dream.pixels());
    const b2 = Buffer.from(on.data, 'base64'), rgba2 = new Uint8Array(on.w * on.h * 4);
    for (let y = 0; y < on.h; y++) b2.copy(rgba2, y * on.w * 4, (on.h - 1 - y) * on.w * 4, (on.h - y) * on.w * 4);
    writePNG(path.join(out, 'lightson.png'), on.w, on.h, rgba2);   // same canvas path, for a like-for-like ratio
  }
  const views = [];
  if (depth && String(arg('views', 'auto')) !== 'none') {
    // offsets in scene units, scaled by the near-field depth so the parallax test means the same at any scale
    const ds = Array.from(depth.f32).filter((v) => v > 0).sort((a, b) => a - b);
    const q = (f) => (ds.length ? ds[Math.floor(ds.length * f)] : 1);
    // three steps for three depth bands (closest objects, near field, mid field); score.py judges each element only
    // in the views where its parallax is meaningful (3-80 px)
    const offs = [{ name: 'v0', dx: 0.025 * q(0.03), dy: 0.01 * q(0.03), dz: 0, yaw: 0, pitch: 0 },
                  { name: 'v1', dx: 0.08 * q(0.2), dy: 0, dz: 0, yaw: 0, pitch: 0 },
                  { name: 'v2', dx: -0.015 * q(0.6), dy: 0.008 * q(0.6), dz: 0, yaw: 3, pitch: 0 }];
    for (const v of offs) {
      const dir = path.join(out, 'views', v.name);
      await pg.evaluate((o) => window.__dream.setView(o), v);
      await pg.evaluate(() => window.__dream.frame());
      await passes(dir);
      await pg.evaluate(() => window.__dream.frame());
      await pg.screenshot({ path: path.join(dir, 'beauty.png') });
      fs.writeFileSync(path.join(dir, 'meta.json'), JSON.stringify({ camera: await pg.evaluate(() => window.__dream.camera()), offset: v, size: [W, H],
        depth: { w: depth.w, h: depth.h } }, null, 1));
      views.push(v);
    }
    await pg.evaluate(() => window.__dream.setView(null));
    await pg.evaluate(() => window.__dream.frame());
  }
  // --around: look-around views (turn about world up, look up/down, step forward/back) for around.py, which checks
  // that the scene is complete and real away from the target camera: holes, shells seen from behind, camera-locked parts.
  const around = [];
  if (depth && arg('around')) {
    const ds = Array.from(depth.f32).filter((v) => v > 0).sort((a, b) => a - b);
    const step = 0.5 * (ds.length ? ds[Math.floor(ds.length * 0.2)] : 1);
    const offs = [-135, -90, -45, 45, 90, 135, 180].map((t) => ({ name: `turn${t < 0 ? 'L' : 'R'}${Math.abs(t)}`, turn: t, look: 0 }))
      .concat([{ name: 'lookdown', turn: 0, look: -35 }, { name: 'lookup', turn: 0, look: 25 },
               { name: 'forward', dz: -step, turn: 0, look: 0 }, { name: 'back', dz: step, turn: 0, look: 0 }]);
    const hasFacing = await pg.evaluate(() => typeof window.__dream.facingPixels === 'function');
    for (const v of offs) {
      const dir = path.join(out, 'around', v.name);
      await pg.evaluate((o) => window.__dream.setView(o), v);
      await pg.evaluate(() => window.__dream.frame());
      await passes(dir);
      if (hasFacing) {
        const px = await pg.evaluate(() => window.__dream.facingPixels());
        const buf = Buffer.from(px.data, 'base64'), rgba = new Uint8Array(px.w * px.h * 4);
        for (let y = 0; y < px.h; y++) buf.copy(rgba, y * px.w * 4, (px.h - 1 - y) * px.w * 4, (px.h - y) * px.w * 4);
        writePNG(path.join(dir, 'facing.png'), px.w, px.h, rgba);
      }
      await pg.evaluate(() => window.__dream.frame());
      await pg.screenshot({ path: path.join(dir, 'beauty.png') });
      fs.writeFileSync(path.join(dir, 'meta.json'), JSON.stringify({ camera: await pg.evaluate(() => window.__dream.camera()), offset: v, size: [W, H] }, null, 1));
      around.push(v);
    }
    await pg.evaluate(() => window.__dream.setView(null));
    await pg.evaluate(() => window.__dream.frame());
  }
  // --clip: frames from the target camera at several times (seconds) for alive.py's motion checks. The scene must
  // animate from dream.time(); setTime() moves the frozen capture clock.
  const clip = [];
  if (arg('clip') && await pg.evaluate(() => typeof window.__dream.setTime === 'function')) {
    const times = String(arg('clip')) === '1' ? [0, 0.5, 1, 1.0333, 1.5, 2, 2.5, 3, 3.5, 4] : String(arg('clip')).split(',').map(Number);
    fs.mkdirSync(path.join(out, 'clip'), { recursive: true });
    for (const t of times) {
      await pg.evaluate((x) => { window.__dream.setTime(x); window.__dream.frame(); }, t);
      await pg.evaluate(() => new Promise((r) => requestAnimationFrame(() => r())));
      await pg.evaluate((x) => { window.__dream.setTime(x); window.__dream.frame(); }, t);
      await pg.screenshot({ path: path.join(out, 'clip', `t${t.toFixed(4)}.png`) });
      clip.push(t);
    }
    await pg.evaluate(() => { window.__dream.setTime(0); window.__dream.frame(); });
  }
  const meta = {
    camera: await pg.evaluate(() => window.__dream.camera()),
    params: await pg.evaluate(() => window.__dream.values()),
    tagged_elements: tagged,
    untagged_target_elements: regions.elements.filter((e) => e.kind !== 'ui' && !tagged.includes(e.id)).map((e) => e.id),
    unknown_tags: tagged.filter((t) => !(t in indexMap)),
    page_errors: errors.slice(0, 20),
    load_ms: loadMs, frame_ms: Math.round(frameMs * 10) / 10, size: [W, H],
    depth: depth ? { w: depth.w, h: depth.h } : null, views, around, clip,
    target_read_violations: violations,
  };
  fs.writeFileSync(path.join(out, 'meta.json'), JSON.stringify(meta, null, 1));
  console.log(`captured ${out}  (${W}x${H}, load ${(loadMs / 1000).toFixed(1)}s, frame ${meta.frame_ms}ms${tagged.length ? `, ids for ${tagged.length} elements` : ', no element tags'}${depth ? ', depth' : ''}${views.length ? `, ${views.length} novel views` : ''}${around.length ? `, ${around.length} look-around views` : ''})`);
  if (meta.untagged_target_elements.length) console.log(`  untagged target elements: ${meta.untagged_target_elements.join(', ')}`);
  if (meta.unknown_tags.length) console.log(`  tags not in regions.json: ${meta.unknown_tags.join(', ')}`);
  if (errors.length) console.log(`  page errors (${errors.length}):\n   ${errors.slice(0, 5).join('\n   ')}`);
} catch (e) {
  console.error(`capture failed: ${e.message}`);
  code = 2;
} finally {
  await browser.close();
  server.close();
}
if (violations.length) {
  console.error(`REJECTED: the scene requested target data (${violations.join(', ')}). Builds must not read the target.`);
  code = 3;
}
process.exit(code);
