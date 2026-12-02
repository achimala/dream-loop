// Shared Node helpers for capture.mjs and tune.mjs: static server, browser, PNG I/O, image loss.
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { PNG } = require('pngjs');

export function arg(name, def = undefined) {
  const i = process.argv.indexOf(`--${name}`);
  if (i < 0) return def;
  const v = process.argv[i + 1];
  return v === undefined || v.startsWith('--') ? true : v;
}

const MIME = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.json': 'application/json',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.glb': 'model/gltf-binary',
  '.gltf': 'model/gltf+json', '.bin': 'application/octet-stream', '.hdr': 'application/octet-stream', '.ktx2': 'image/ktx2',
  '.css': 'text/css', '.svg': 'image/svg+xml', '.wasm': 'application/wasm', '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.exr': 'application/octet-stream' };

// Serves the project root. The scene may never read the target or the harness's analysis of it:
// any request under .dream-loop/ is refused and recorded as a violation.
export function serve(root) {
  const violations = [];
  const server = http.createServer((req, res) => {
    let p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
    if (p.includes('.dream-loop') || /(^|\/)target[^/]*\.(png|jpe?g|webp)$/i.test(p)) {
      violations.push(p); res.writeHead(403); return res.end('forbidden: scenes may not read dream-loop target data');
    }
    if (p.endsWith('/')) p += 'index.html';
    const f = path.join(root, p);
    if (!f.startsWith(path.resolve(root))) { res.writeHead(403); return res.end(); }
    fs.readFile(f, (err, data) => {
      if (err) {
        // optional per-element params files: missing means "no saved values"
        if (/(^|\/)params\/[^/]+\.json$/.test(p) || p === '/params.json') { res.writeHead(200, { 'Content-Type': 'application/json' }); return res.end('{}'); }
        if (p === '/favicon.ico') { res.writeHead(204); return res.end(); }
        res.writeHead(404); return res.end('not found');
      }
      res.writeHead(200, { 'Content-Type': MIME[path.extname(f).toLowerCase()] || 'application/octet-stream', 'Cache-Control': 'no-store' });
      res.end(data);
    });
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port, violations })));
}

export function chromiumCandidates() {
  const cache = path.join(process.env.HOME, 'Library/Caches/ms-playwright');
  return [process.env.DREAM_CHROMIUM,
    ...(fs.existsSync(cache) ? fs.readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => +b.split('-')[1] - +a.split('-')[1])
      .flatMap((d) => [path.join(cache, d, 'chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'),
        path.join(cache, d, 'chrome-mac/Chromium.app/Contents/MacOS/Chromium'), path.join(cache, d, 'chrome-linux/chrome'), path.join(cache, d, 'chrome-linux64/chrome')]) : []),
    '/opt/pw-browsers/chromium'].filter((p) => p && fs.existsSync(p));
}
export const CHROME_ARGS = ['--use-angle=metal', '--ignore-gpu-blocklist', '--enable-gpu-rasterization', '--enable-unsafe-swiftshader', '--force-color-profile=srgb'];

// DREAM_CDP=http://127.0.0.1:<port> connects to a browser started by browser.mjs (one escalated launch, then every
// capture/tune can run inside an agent sandbox). Otherwise launches a private headless Chromium.
export async function launchBrowser() {
  const { chromium } = await import('playwright-core');
  if (process.env.DREAM_CDP) return chromium.connectOverCDP(process.env.DREAM_CDP);
  const cache = path.join(process.env.HOME, 'Library/Caches/ms-playwright');
  const cands = [process.env.DREAM_CHROMIUM,
    ...(fs.existsSync(cache) ? fs.readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => +b.split('-')[1] - +a.split('-')[1])
      .flatMap((d) => [path.join(cache, d, 'chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'),
        path.join(cache, d, 'chrome-mac/Chromium.app/Contents/MacOS/Chromium'), path.join(cache, d, 'chrome-linux/chrome'), path.join(cache, d, 'chrome-linux64/chrome')]) : []),
    '/opt/pw-browsers/chromium'].filter((p) => p && fs.existsSync(p));
  try {
    return await chromium.launch({ executablePath: cands[0], headless: true,
    args: ['--use-angle=metal', '--ignore-gpu-blocklist', '--enable-gpu-rasterization', '--enable-unsafe-swiftshader', '--force-color-profile=srgb'] });
  } catch (e) {
    const msg = String(e.message || e);
    throw new Error(`headless Chromium failed to launch (${msg.split('\n')[0].slice(0, 200)}).\n` +
      'If you are inside an agent sandbox (Codex seatbelt, etc.), the browser and GPU are blocked: rerun this exact command ' +
      'with escalated / unsandboxed permissions rather than trying other browser binaries. Set DREAM_CHROMIUM to pick a binary.');
  }
}

export async function openScene(browser, port, page, w, h, { capture = true, extra = '' } = {}) {
  const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1 });
  const pg = await ctx.newPage();
  const errors = [];
  pg.on('pageerror', (e) => errors.push(String(e).slice(0, 300)));
  pg.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 300)); });
  const url = `http://127.0.0.1:${port}/${page}${page.includes('?') ? '&' : '?'}${capture ? 'capture=1' : ''}${extra}`;
  await pg.goto(url, { waitUntil: 'load', timeout: 120000 });
  try {
    await pg.waitForFunction(() => window.__dream, null, { timeout: 60000 });
    await pg.evaluate(() => Promise.race([window.__dream.ready, new Promise((_, rej) => setTimeout(() => rej(new Error('scene never called dream.markReady()')), 180000))]));
  } catch (e) {
    throw new Error(`${e.message}\npage errors:\n${errors.join('\n')}`);
  }
  return { ctx, page: pg, errors };
}

export function readPNG(file) {
  const png = PNG.sync.read(fs.readFileSync(file));
  return { w: png.width, h: png.height, data: png.data }; // RGBA
}

export function writePNG(file, w, h, rgba) {
  const png = new PNG({ width: w, height: h });
  png.data = Buffer.from(rgba.buffer ? rgba.buffer : rgba, rgba.byteOffset || 0, w * h * 4);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, PNG.sync.write(png));
}

// Box-downsample RGBA by integer factor -> Float32 RGB (0..1, sRGB encoded).
export function downsampleRGB({ w, h, data }, f) {
  const W = Math.floor(w / f), H = Math.floor(h / f);
  const out = new Float32Array(W * H * 3);
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    let r = 0, g = 0, b = 0;
    for (let j = 0; j < f; j++) for (let i = 0; i < f; i++) {
      const k = ((y * f + j) * w + (x * f + i)) * 4; r += data[k]; g += data[k + 1]; b += data[k + 2];
    }
    const n = 255 * f * f, o = (y * W + x) * 3;
    out[o] = r / n; out[o + 1] = g / n; out[o + 2] = b / n;
  }
  return { w: W, h: H, rgb: out };
}

export function downsampleLabels({ w, h, data }, f) {
  // majority-free: nearest sample at block centre (labels are categorical)
  const W = Math.floor(w / f), H = Math.floor(h / f), out = new Uint8Array(W * H);
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) out[y * W + x] = data[((y * f + (f >> 1)) * w + x * f + (f >> 1)) * 4];
  return out;
}

const LIN = new Float32Array(256).map((_, i) => { const c = i / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
const fLab = (t) => (t > 216 / 24389 ? Math.cbrt(t) : (24389 / 27 * t + 16) / 116);
export function toLab(rgb01, n) {
  const out = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) {
    const r = LIN[Math.round(rgb01[i * 3] * 255)], g = LIN[Math.round(rgb01[i * 3 + 1] * 255)], b = LIN[Math.round(rgb01[i * 3 + 2] * 255)];
    const X = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047;
    const Y = 0.2126729 * r + 0.7151522 * g + 0.072175 * b;
    const Z = (0.0193339 * r + 0.119192 * g + 0.9503041 * b) / 1.08883;
    const fx = fLab(X), fy = fLab(Y), fz = fLab(Z);
    out[i * 3] = 116 * fy - 16; out[i * 3 + 1] = 500 * (fx - fy); out[i * 3 + 2] = 200 * (fy - fz);
  }
  return out;
}

// Approximate gaussian: 3 box passes per axis on a single channel image.
export function blur1(src, w, h, sigma) {
  if (sigma <= 0) return src.slice();
  const r = Math.max(1, Math.round(Math.sqrt((12 * sigma * sigma) / 3 + 1) / 2));
  let a = src.slice(), b = new Float32Array(src.length);
  for (let pass = 0; pass < 3; pass++) {
    for (let y = 0; y < h; y++) { // horizontal
      let acc = 0; const row = y * w;
      for (let x = -r; x <= r; x++) acc += a[row + Math.min(w - 1, Math.max(0, x))];
      for (let x = 0; x < w; x++) {
        b[row + x] = acc / (2 * r + 1);
        acc += a[row + Math.min(w - 1, x + r + 1)] - a[row + Math.max(0, x - r)];
      }
    }
    for (let x = 0; x < w; x++) { // vertical
      let acc = 0;
      for (let y = -r; y <= r; y++) acc += b[Math.min(h - 1, Math.max(0, y)) * w + x];
      for (let y = 0; y < h; y++) {
        a[y * w + x] = acc / (2 * r + 1);
        acc += b[Math.min(h - 1, y + r + 1) * w + x] - b[Math.max(0, y - r) * w + x];
      }
    }
  }
  return a;
}

export function channel(lab, n, c) { const o = new Float32Array(n); for (let i = 0; i < n; i++) o[i] = lab[i * 3 + c]; return o; }

export function gradMag(L, w, h) {
  const g = new Float32Array(w * h);
  for (let y = 1; y < h - 1; y++) for (let x = 1; x < w - 1; x++) {
    const i = y * w + x;
    const gx = L[i + 1 - w] + 2 * L[i + 1] + L[i + 1 + w] - L[i - 1 - w] - 2 * L[i - 1] - L[i - 1 + w];
    const gy = L[i + w - 1] + 2 * L[i + w] + L[i + w + 1] - L[i - w - 1] - 2 * L[i - w] - L[i - w + 1];
    g[i] = Math.hypot(gx, gy);
  }
  return g;
}

// Precompute what the loss needs from the target once.
export function prepTarget(tgt, weight, coarseSigma) {
  const { w, h, rgb } = tgt, n = w * h;
  const lab = toLab(rgb, n);
  const chans = [0, 1, 2].map((c) => blur1(channel(lab, n, c), w, h, coarseSigma));
  const L1 = blur1(channel(lab, n, 0), w, h, 1);
  const g = gradMag(L1, w, h);
  return { w, h, n, chans, g, weight, coarseSigma };
}

// loss = mean weighted coarse dE / 12  +  edgeW * (1 - weighted NCC of gradient magnitude)
export function imageLoss(T, rgb, { edgeW = 1, colorW = 1 } = {}) {
  const { w, h, n, weight } = T;
  const lab = toLab(rgb, n);
  let dE = 0, ws = 0;
  if (colorW > 0) {
    const ch = [0, 1, 2].map((c) => blur1(channel(lab, n, c), w, h, T.coarseSigma));
    for (let i = 0; i < n; i++) {
      const wt = weight[i]; if (!wt) continue;
      const a = ch[0][i] - T.chans[0][i], b = ch[1][i] - T.chans[1][i], c = ch[2][i] - T.chans[2][i];
      dE += wt * Math.sqrt(a * a + b * b + c * c); ws += wt;
    }
    dE /= ws || 1;
  }
  let ncc = 1;
  if (edgeW > 0) {
    const g = gradMag(blur1(channel(lab, n, 0), w, h, 1), w, h);
    let sw = 0, mt = 0, mr = 0;
    for (let i = 0; i < n; i++) { const wt = weight[i]; sw += wt; mt += wt * T.g[i]; mr += wt * g[i]; }
    mt /= sw; mr /= sw;
    let st = 0, sr = 0, str = 0;
    for (let i = 0; i < n; i++) { const wt = weight[i]; if (!wt) continue; const a = T.g[i] - mt, b = g[i] - mr; st += wt * a * a; sr += wt * b * b; str += wt * a * b; }
    ncc = str / Math.sqrt(st * sr + 1e-9);
  }
  return { loss: colorW * dE / 12 + edgeW * (1 - ncc), dE, ncc };
}

export function decodePixels({ w, h, data, flipY }) {
  const buf = Buffer.from(data, 'base64');
  const rgb = new Float32Array(w * h * 3);
  for (let y = 0; y < h; y++) {
    const sy = flipY ? h - 1 - y : y;
    for (let x = 0; x < w; x++) {
      const s = (sy * w + x) * 4, d = (y * w + x) * 3;
      rgb[d] = buf[s] / 255; rgb[d + 1] = buf[s + 1] / 255; rgb[d + 2] = buf[s + 2] / 255;
    }
  }
  return { w, h, rgb };
}

export function rgbToRGBA({ w, h, rgb }) {
  const out = new Uint8Array(w * h * 4);
  for (let i = 0; i < w * h; i++) { out[i * 4] = rgb[i * 3] * 255; out[i * 4 + 1] = rgb[i * 3 + 1] * 255; out[i * 4 + 2] = rgb[i * 3 + 2] * 255; out[i * 4 + 3] = 255; }
  return out;
}

// ---- detail term: local energy of Laplacian bands on L, compared as |log2(render/target)| ----
export function bandEnergies(L, w, h, sigmas = [0.5, 1, 2]) {
  const out = []; let prev = blur1(L, w, h, sigmas[0] * 0.5);
  for (const s of sigmas) {
    const nxt = blur1(L, w, h, s);
    const band = new Float32Array(w * h);
    for (let i = 0; i < band.length; i++) band[i] = Math.abs(prev[i] - nxt[i]);
    out.push(blur1(band, w, h, 4 * s)); prev = nxt;
  }
  return out;
}
// ---- the score itself: same four parts, weights and curves as score.py, at tune resolution ----
// Optimizing this (and not a proxy) means whatever tune.mjs improves, score.py's `match` improves too.
// Score v2 (see slide.py): every region may slide up to 16 px (full res) to its best local alignment before its
// error is measured, plus a small placement penalty; then normalized so a blank mean-colour image = 0, target = 100.
// The tuner tries slides 8 px apart (score.py: 4 px) to stay fast.
const SLIDE_PX = 16, TUNE_STEP_PX = 8, WINDOW_PX = 24, PLACE_W = 0.045;
function prepMaps(lab, w, h, sc) {
  const n = w * h, L = channel(lab, n, 0);
  const coarse = [0, 1, 2].map((c) => blur1(channel(lab, n, c), w, h, 8 * sc));
  const Ls = blur1(L, w, h, 2 * sc);
  const sg = Math.max(0.75, 6 * sc);
  const mu = blur1(Ls, w, h, sg);
  const LL = new Float32Array(n); for (let i = 0; i < n; i++) LL[i] = Ls[i] * Ls[i];
  const ss = blur1(LL, w, h, sg), vr = new Float32Array(n); for (let i = 0; i < n; i++) vr[i] = ss[i] - mu[i] * mu[i];
  const bands = bandEnergies(L, w, h, [0.5, 1, 2].map((v) => Math.max(0.5, v * sc * 2)));
  const px = [0, 1, 2].map((c) => blur1(channel(lab, n, c), w, h, Math.max(0.5, 1 * sc)));
  return { coarse, Ls, mu, vr, bands, px };
}
// per-pixel components (raw, 0..1) of render maps R read through index map `map` (the slide); writes into o
function comps(T, R, w, h, map, sg, o) {
  const n = w * h, AB = new Float32Array(n);
  for (let i = 0; i < n; i++) AB[i] = T.Ls[i] * R.Ls[map[i]];
  const sAB = blur1(AB, w, h, sg);
  const Tc0 = T.coarse[0], Tc1 = T.coarse[1], Tc2 = T.coarse[2], Rc0 = R.coarse[0], Rc1 = R.coarse[1], Rc2 = R.coarse[2];
  const Tp0 = T.px[0], Tp1 = T.px[1], Tp2 = T.px[2], Rp0 = R.px[0], Rp1 = R.px[1], Rp2 = R.px[2];
  const Tb = T.bands, Rb = R.bands;
  for (let i = 0; i < n; i++) {
    const j = map[i];
    const a = Rc0[j] - Tc0[i], b = Rc1[j] - Tc1[i], c = Rc2[j] - Tc2[i];
    o.c[i] = 1 - Math.exp(-Math.sqrt(a * a + b * b + c * c) / 12);
    const mA = T.mu[i], mB = R.mu[j], cov = sAB[i] - mA * mB;
    const ssim = ((2 * mA * mB + 1) * (2 * cov + 9)) / ((mA * mA + mB * mB + 1) * (T.vr[i] + R.vr[j] + 9));
    o.s[i] = ssim > 1 ? 0 : ssim < 0 ? 1 : 1 - ssim;
    const oct = Math.abs(Math.log2((Rb[0][j] + 0.6) / (Tb[0][i] + 0.6))) + Math.abs(Math.log2((Rb[1][j] + 0.6) / (Tb[1][i] + 0.6)))
      + Math.abs(Math.log2((Rb[2][j] + 0.6) / (Tb[2][i] + 0.6)));
    o.d[i] = 1 - Math.exp(-(oct / 3) / 0.7);
    const pa = Rp0[j] - Tp0[i], pb = Rp1[j] - Tp1[i], pc = Rp2[j] - Tp2[i];
    o.p[i] = 1 - Math.exp(-Math.sqrt(pa * pa + pb * pb + pc * pc) / 25);
  }
}
function slideMap(w, h, dy, dx) {
  const m = new Int32Array(w * h);
  for (let y = 0; y < h; y++) { const yy = Math.min(h - 1, Math.max(0, y - dy)) * w;
    for (let x = 0; x < w; x++) m[y * w + x] = yy + Math.min(w - 1, Math.max(0, x - dx)); }
  return m;
}
const newComps = (n) => ({ c: new Float32Array(n), s: new Float32Array(n), d: new Float32Array(n), p: new Float32Array(n) });
export function prepMatch(tgt, weight, scale) {
  const { w, h, rgb } = tgt, n = w * h, lab = toLab(rgb, n);
  const sc = Math.max(scale, 0.0625);
  const T = prepMaps(lab, w, h, sc);
  // blank image of the target's mean colour: the zero point
  const mean = [0, 0, 0]; for (let i = 0; i < n; i++) for (let c = 0; c < 3; c++) mean[c] += rgb[i * 3 + c] / n;
  const flatRgb = new Float32Array(n * 3); for (let i = 0; i < n; i++) for (let c = 0; c < 3; c++) flatRgb[i * 3 + c] = mean[c];
  const F = prepMaps(toLab(flatRgb, n), w, h, sc);
  const sg = Math.max(0.75, 6 * sc);
  const f = newComps(n);
  comps(T, F, w, h, slideMap(w, h, 0, 0), sg, f);
  let fl = 0, ws = 0, fc = 0, fs = 0, fd = 0, fp = 0;
  for (let i = 0; i < n; i++) { const wt = weight[i]; if (!wt) continue; ws += wt;
    fl += wt * (0.35 * f.c[i] + 0.30 * f.s[i] + 0.20 * f.d[i] + 0.15 * f.p[i]); fc += wt * f.c[i]; fs += wt * f.s[i]; fd += wt * f.d[i]; fp += wt * f.p[i]; }
  const R_ = Math.max(1, Math.round(SLIDE_PX * sc)), st = Math.max(1, Math.round(TUNE_STEP_PX * sc));
  const shifts = [];
  for (let dy = -R_; dy <= R_; dy += st) for (let dx = -R_; dx <= R_; dx += st)
    if (Math.hypot(dy, dx) <= R_) shifts.push({ dy, dx, pen: PLACE_W * Math.hypot(dy, dx) / R_, map: slideMap(w, h, dy, dx) });
  return { w, h, n, T, weight, sc, sg, shifts, win: WINDOW_PX * sc, field: null, age: 0,
           flat: Math.max(fl, 0.15 * ws), flatParts: [fc, fs, fd, fp].map((v) => Math.max(v, 0.15 * ws)) };
}
// Full search picks every window's best slide (slow, ~13 slides). Between full searches (every REFRESH calls) the last
// slide field is reused (one pass). Pass {full: true} for an exact, cache-free value (verification).
const REFRESH = 12;
export function matchLoss(P, rgb, opts = {}) {
  const { w, h, n, weight, sc, sg } = P;
  const R = prepMaps(toLab(rgb, n), w, h, sc);
  const o = newComps(n), best = { ...newComps(n), pen: new Float32Array(n) };
  if (opts.full || !P.field || P.age >= REFRESH) {
    const bestEs = new Float32Array(n).fill(Infinity), field = new Uint8Array(n), e = new Float32Array(n);
    P.shifts.forEach((S, k) => {
      comps(P.T, R, w, h, S.map, sg, o);
      for (let i = 0; i < n; i++) e[i] = 0.35 * o.c[i] + 0.30 * o.s[i] + 0.20 * o.d[i] + 0.15 * o.p[i] + S.pen;
      const es = blur1(e, w, h, P.win);
      for (let i = 0; i < n; i++) if (es[i] < bestEs[i]) { bestEs[i] = es[i]; field[i] = k; best.c[i] = o.c[i]; best.s[i] = o.s[i]; best.d[i] = o.d[i]; best.p[i] = o.p[i]; best.pen[i] = S.pen; }
    });
    if (!opts.full) { P.field = field; P.age = 0; }
  } else {
    P.age++;
    const map = new Int32Array(n);
    for (let i = 0; i < n; i++) { const S = P.shifts[P.field[i]]; map[i] = S.map[i]; best.pen[i] = S.pen; }
    comps(P.T, R, w, h, map, sg, best);
  }
  let tot = 0, ec = 0, es_ = 0, ed = 0, ep = 0;
  for (let i = 0; i < n; i++) {
    const wt = weight[i]; if (!wt) continue;
    tot += wt * (0.35 * best.c[i] + 0.30 * best.s[i] + 0.20 * best.d[i] + 0.15 * best.p[i] + best.pen[i]);
    ec += wt * best.c[i]; es_ += wt * best.s[i]; ed += wt * best.d[i]; ep += wt * best.p[i];
  }
  const loss = tot / P.flat;
  return { loss, match: 100 * (1 - loss), parts: [ec, es_, ed, ep].map((v, k) => 100 * (1 - v / P.flatParts[k])) };
}
