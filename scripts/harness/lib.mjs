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
export function prepMatch(tgt, weight, scale) {
  const { w, h, rgb } = tgt, n = w * h, lab = toLab(rgb, n);
  const L = channel(lab, n, 0);
  const sc = Math.max(scale, 0.0625);
  const coarse = [0, 1, 2].map((c) => blur1(channel(lab, n, c), w, h, 8 * sc));
  const Ls = blur1(L, w, h, 2 * sc);
  const bands = bandEnergies(L, w, h, [0.5, 1, 2].map((v) => Math.max(0.5, v * sc * 2)));
  return { w, h, n, lab, coarse, Ls, bands, weight, sc };
}
export function matchLoss(P, rgb) {
  const { w, h, n, weight, sc } = P;
  const lab = toLab(rgb, n);
  const coarse = [0, 1, 2].map((c) => blur1(channel(lab, n, c), w, h, 8 * sc));
  const L = channel(lab, n, 0);
  const Ls = blur1(L, w, h, 2 * sc);
  const bands = bandEnergies(L, w, h, [0.5, 1, 2].map((v) => Math.max(0.5, v * sc * 2)));
  // SSIM on mid-scale luminance (sigma 6 px at full res)
  const sg = Math.max(0.75, 6 * sc), C1 = 1, C2 = 9;
  const mA = blur1(P.Ls, w, h, sg), mB = blur1(Ls, w, h, sg);
  const AA = new Float32Array(n), BB = new Float32Array(n), AB = new Float32Array(n);
  for (let i = 0; i < n; i++) { AA[i] = P.Ls[i] * P.Ls[i]; BB[i] = Ls[i] * Ls[i]; AB[i] = P.Ls[i] * Ls[i]; }
  const sAA = blur1(AA, w, h, sg), sBB = blur1(BB, w, h, sg), sAB = blur1(AB, w, h, sg);
  let tot = 0, ws = 0, ec = 0, es = 0, ed = 0, ep = 0;
  for (let i = 0; i < n; i++) {
    const wt = weight[i]; if (!wt) continue;
    const a = coarse[0][i] - P.coarse[0][i], b = coarse[1][i] - P.coarse[1][i], c = coarse[2][i] - P.coarse[2][i];
    const eC = 1 - Math.exp(-Math.sqrt(a * a + b * b + c * c) / 12);
    const va = sAA[i] - mA[i] * mA[i], vb = sBB[i] - mB[i] * mB[i], cov = sAB[i] - mA[i] * mB[i];
    const ssim = ((2 * mA[i] * mB[i] + C1) * (2 * cov + C2)) / ((mA[i] * mA[i] + mB[i] * mB[i] + C1) * (va + vb + C2));
    const eS = Math.min(1, Math.max(0, 1 - ssim));
    let oct = 0; for (let k = 0; k < 3; k++) oct += Math.abs(Math.log2((bands[k][i] + 0.6) / (P.bands[k][i] + 0.6)));
    const eD = 1 - Math.exp(-(oct / 3) / 0.7);
    const pa = lab[i * 3] - P.lab[i * 3], pb = lab[i * 3 + 1] - P.lab[i * 3 + 1], pc = lab[i * 3 + 2] - P.lab[i * 3 + 2];
    const eP = 1 - Math.exp(-Math.sqrt(pa * pa + pb * pb + pc * pc) / 25);
    tot += wt * (0.35 * eC + 0.30 * eS + 0.20 * eD + 0.15 * eP); ws += wt;
    ec += wt * eC; es += wt * eS; ed += wt * eD; ep += wt * eP;
  }
  return { loss: tot / ws, match: 100 * (1 - tot / ws), parts: [ec, es, ed, ep].map((v) => 100 * (1 - v / ws)) };
}
