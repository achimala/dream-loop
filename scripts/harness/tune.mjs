#!/usr/bin/env node
// Numerical optimizer: tunes the scene's exposed params so the render matches the target. No LLM involved.
//   node tune.mjs --root <project> --params 'camera.*,sun.*' [--loss match|color|edges] [--elements id1,id2]
//                 [--evals 400] [--scale 0.25] [--workers 3] [--page index.html] [--label name] [--dry]
// --mode color-match: solve '<element>.<name>.r/g/b' colors per element mask (fast; run before CMA-ES).
// Default --mode cma: CMA-ES over the selected params (normalized to their [min,max]); renders the scene headlessly at
// --scale of the target size. --loss is a comma list of terms, each optionally weighted (term:weight):
//   color  = coarse CIELAB dE / 12            (color, lighting, layout)
//   edges  = 1 - NCC of edge maps             (shape alignment)
// match = the score itself (score.py's four parts and weights, at --scale): the DEFAULT and the safe choice; proxies
//          like color alone can 'improve' while the real score falls (e.g. color-only camera tuning).
// 'both' = color,edges. All terms are weighted by target element masks (UI elements always excluded). Writes the best values into
// <root>/params.json only if they beat the starting point. Run it after any change to camera, layout, lights,
// fog, exposure or color grading, and whenever score.py reports a camera correction.
import fs from 'node:fs';
import path from 'node:path';
import { arg, serve, launchBrowser, openScene, readPNG, writePNG, downsampleRGB, downsampleLabels, prepTarget,
  imageLoss, decodePixels, rgbToRGBA, prepMatch, matchLoss } from './lib.mjs';

const root = path.resolve(arg('root', '.'));
const page = arg('page', 'index.html');
const dl = path.resolve(arg('dl', path.join(root, '.dream-loop')));
const scale = parseFloat(arg('scale', '0.25'));
const maxEvals = parseInt(arg('evals', '3000'));
const patience = parseInt(arg('patience', '40')); // generations without improvement before stopping
const workers = parseInt(arg('workers', '3'));
const lossMode = arg('loss', 'match');
const label = arg('label', new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19));
const pats = String(arg('params', '*')).split(',').map((p) => new RegExp('^' + p.trim().replace(/[.]/g, '\\.').replace(/\*/g, '.*') + '$'));
const onlyEls = arg('elements') ? String(arg('elements')).split(',') : null;
// Element-scoped tuning writes params/<element>.json so parallel workers never clobber each other.
const prefixes = String(arg('params', '*')).split(',').map((p) => p.trim().split('.')[0]);
const soleEl = prefixes.length && prefixes.every((p) => p === prefixes[0]) && regions_ids().includes(prefixes[0]) ? prefixes[0] : null;
const paramsFile = path.join(root, arg('params-file', soleEl ? `params/${soleEl}.json` : 'params.json'));
function regions_ids() { return JSON.parse(fs.readFileSync(path.join(path.resolve(arg('dl', path.join(root, '.dream-loop'))), 'target', 'regions.json'), 'utf8')).elements.map((e) => e.id); }

const regions = JSON.parse(fs.readFileSync(path.join(dl, 'target', 'regions.json'), 'utf8'));
const f = Math.round(1 / scale);
const tgt = downsampleRGB(readPNG(path.join(dl, 'target.png')), f);
const lab = downsampleLabels(readPNG(path.join(dl, 'target', 'labels.png')), f);
const idx = Object.fromEntries(regions.elements.map((e) => [e.index, e]));
const weight = new Float32Array(tgt.w * tgt.h);
for (let i = 0; i < weight.length; i++) {
  const el = idx[lab[i]];
  weight[i] = el && el.kind === 'ui' ? 0 : onlyEls ? (el && onlyEls.includes(el.id) ? 1 : 0) : 1;
}
const T = prepTarget(tgt, weight, 8 * scale);
const terms = Object.fromEntries(String(lossMode === 'both' ? 'color,edges' : lossMode).split(',').map((t) => {
  const [k, w] = t.split(':'); return [k.trim(), w ? parseFloat(w) : 1]; }));
for (const k of Object.keys(terms)) if (!['match', 'color', 'edges'].includes(k)) throw new Error(`unknown loss term ${k}`);
const lossOpts = { colorW: terms.color || 0, edgeW: terms.edges || 0 };
const MP = terms.match ? prepMatch(tgt, weight, scale) : null;

const { server, port, violations } = await serve(root);
const browser = await launchBrowser();
const pages = [];
try {
  for (let i = 0; i < workers; i++) pages.push(await openScene(browser, port, page, tgt.w, tgt.h));
  const spec = await pages[0].page.evaluate(() => window.__dream.spec());
  const keys = Object.keys(spec).filter((k) => pats.some((p) => p.test(k)));
  if (!keys.length) throw new Error(`no params match ${arg('params')}. Available: ${Object.keys(spec).join(', ')}`);
  for (const k of keys) if (!(spec[k].max > spec[k].min)) throw new Error(`param ${k} needs min < max`);
  const lo = keys.map((k) => spec[k].min), hi = keys.map((k) => spec[k].max);
  const toVals = (u) => Object.fromEntries(keys.map((k, i) => [k, lo[i] + Math.min(1, Math.max(0, u[i])) * (hi[i] - lo[i])]));
  const x0 = keys.map((k, i) => (spec[k].value - lo[i]) / (hi[i] - lo[i]));

  let evals = 0;
  const evalOn = async (P, u) => {
    const px = await P.page.evaluate((v) => { window.__dream.set(v); return window.__dream.pixels(); }, toVals(u));
    const img = decodePixels(px);
    if (img.w !== tgt.w || img.h !== tgt.h) throw new Error(`render ${img.w}x${img.h} != expected ${tgt.w}x${tgt.h}; the canvas must fill the window at DPR 1`);
    evals++;
    const pen = u.reduce((s, v) => s + (v < 0 ? v * v : v > 1 ? (v - 1) ** 2 : 0), 0);
    const base = lossOpts.colorW || lossOpts.edgeW ? imageLoss(T, img.rgb, lossOpts) : { loss: 0, dE: NaN, ncc: NaN };
    let loss = base.loss, mt = NaN;
    if (terms.match) { const m = matchLoss(MP, img.rgb); mt = m.match; loss += terms.match * m.loss * 10; }
    return { ...base, loss, mt, pen, img };
  };
  const evalBatch = async (us) => {
    const res = new Array(us.length); let next = 0;
    await Promise.all(pages.map(async (P) => { while (next < us.length) { const i = next++; res[i] = await evalOn(P, us[i]); } }));
    return res;
  };

  const start = (await evalBatch([x0]))[0];
  console.log(`tuning ${keys.length} params (${keys.join(', ')}) at ${tgt.w}x${tgt.h}, loss=${lossMode}${onlyEls ? ` on ${onlyEls.join(',')}` : ''}`);
  const parts = (r) => [`match~ ${r.mt.toFixed(2)}`, `dE ${r.dE.toFixed(2)}`, `edge ncc ${r.ncc.toFixed(3)}`]
    .filter((x) => !x.includes('NaN')).join(', ');
  console.log(`start loss ${start.loss.toFixed(4)} (${parts(start)})`);
  if (arg('dry')) throw Object.assign(new Error('dry run'), { dry: true });

  const mode = arg('mode', 'cma');
  let best = { f: start.loss, u: x0, r: start };
  const hist = [{ evals: 1, best: start.loss }];
  if (mode === 'color-match') {
    // Per-element color solve: for every "<element>.<name>.r/g/b" triplet, scale the color by the ratio of target to
    // render mean linear RGB inside that element's target mask. Fixed-point iteration; keeps the best frame.
    const LIN = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    const elIndex = Object.fromEntries(regions.elements.map((e) => [e.id, e.index]));
    const groups = {};
    for (const k of keys) {
      const mm = k.match(/^([^.]+)\.(.+)\.(r|g|b)$/);
      if (mm && mm[1] in elIndex) ((groups[mm[1]] ||= {})[mm[2]] ||= {})[mm[3]] = k;
    }
    const meanIn = (rgb, idx) => { let r = 0, g = 0, b = 0, n = 0;
      for (let i = 0; i < lab.length; i++) if (lab[i] === idx && weight[i]) { r += LIN(rgb[i * 3]); g += LIN(rgb[i * 3 + 1]); b += LIN(rgb[i * 3 + 2]); n++; }
      return n ? [r / n, g / n, b / n] : null; };
    const tMean = Object.fromEntries(Object.keys(groups).map((e) => [e, meanIn(tgt.rgb, elIndex[e])]));
    let vals = toVals(x0);
    const toU = (v) => keys.map((k, i) => (v[k] - lo[i]) / (hi[i] - lo[i]));
    const iters = parseInt(arg('iters', '8'));
    for (let it = 0; it < iters; it++) {
      const r = (await evalBatch([toU(vals)]))[0];
      if (r.loss < best.f) best = { f: r.loss, u: toU(vals), r };
      hist.push({ evals, best: best.f });
      console.log(`  color-match iter ${it}: loss ${r.loss.toFixed(4)} (dE ${r.dE.toFixed(2)})`);
      for (const [e, trip] of Object.entries(groups)) {
        const tm = tMean[e], rm = meanIn(r.img.rgb, elIndex[e]);
        if (!tm || !rm) continue;
        const ratio = [0, 1, 2].map((c) => Math.pow((tm[c] + 1e-4) / (rm[c] + 1e-4), 0.85));
        for (const t of Object.values(trip)) ['r', 'g', 'b'].forEach((ch, c) => {
          if (!t[ch]) return; const i = keys.indexOf(t[ch]);
          vals[t[ch]] = Math.min(hi[i], Math.max(lo[i], vals[t[ch]] * ratio[c]));
        });
      }
    }
  } else {
  // ---- CMA-ES (Hansen) ----
  const N = keys.length;
  const lambda = Math.max(8, 4 + Math.floor(3 * Math.log(N)) + (workers > 1 ? workers - (4 + Math.floor(3 * Math.log(N))) % workers : 0));
  const mu = Math.floor(lambda / 2);
  let w = Array.from({ length: mu }, (_, i) => Math.log(mu + 0.5) - Math.log(i + 1));
  const ws = w.reduce((a, b) => a + b); w = w.map((v) => v / ws);
  const mueff = 1 / w.reduce((a, b) => a + b * b, 0);
  const cc = (4 + mueff / N) / (N + 4 + (2 * mueff) / N), cs = (mueff + 2) / (N + mueff + 5);
  const c1 = 2 / ((N + 1.3) ** 2 + mueff), cmu = Math.min(1 - c1, (2 * (mueff - 2 + 1 / mueff)) / ((N + 2) ** 2 + mueff));
  const damps = 1 + 2 * Math.max(0, Math.sqrt((mueff - 1) / (N + 1)) - 1) + cs, chiN = Math.sqrt(N) * (1 - 1 / (4 * N) + 1 / (21 * N * N));
  let m = x0.slice(), sigma = parseFloat(arg('sigma', String(Math.max(0.02, Math.min(0.15, 0.6 / Math.sqrt(N))))));
  let pc = new Array(N).fill(0), ps = new Array(N).fill(0);
  let C = Array.from({ length: N }, (_, i) => Array.from({ length: N }, (_, j) => (i === j ? 1 : 0)));
  let B = C.map((r) => r.slice()), D = new Array(N).fill(1), invsqrtC = C.map((r) => r.slice()), eigeneval = 0, counteval = 0;
  const randn = () => { let u = 0, v = 0; while (!u) u = Math.random(); while (!v) v = Math.random(); return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v); };
  const mv = (M, v) => M.map((r) => r.reduce((s, x, j) => s + x * v[j], 0));
  let stale = 0, gen = 0;
  while (evals < maxEvals && sigma > 1e-3 && stale < patience) {
    gen++;
    const zs = [], ys = [], us = [];
    for (let k = 0; k < lambda; k++) {
      const z = Array.from({ length: N }, randn);
      const y = mv(B, z.map((v, i) => D[i] * v));
      zs.push(z); ys.push(y); us.push(m.map((v, i) => v + sigma * y[i]));
    }
    const rs = await evalBatch(us);
    counteval += lambda;
    const fit = rs.map((r) => r.loss + 10 * r.pen);
    const order = fit.map((v, i) => [v, i]).sort((a, b) => a[0] - b[0]).map((p) => p[1]);
    const prevBest = best.f;
    if (rs[order[0]].loss < best.f && rs[order[0]].pen === 0) best = { f: rs[order[0]].loss, u: us[order[0]], r: rs[order[0]] };
    stale = best.f < prevBest - 1e-4 ? 0 : stale + 1;
    const xold = m.slice();
    m = Array.from({ length: N }, (_, i) => order.slice(0, mu).reduce((s, k, j) => s + w[j] * us[k][i], 0));
    const yw = m.map((v, i) => (v - xold[i]) / sigma);
    const cy = mv(invsqrtC, yw);
    ps = ps.map((v, i) => (1 - cs) * v + Math.sqrt(cs * (2 - cs) * mueff) * cy[i]);
    const psn = Math.hypot(...ps);
    const hsig = psn / Math.sqrt(1 - (1 - cs) ** ((2 * counteval) / lambda)) / chiN < 1.4 + 2 / (N + 1) ? 1 : 0;
    pc = pc.map((v, i) => (1 - cc) * v + hsig * Math.sqrt(cc * (2 - cc) * mueff) * yw[i]);
    const ar = order.slice(0, mu).map((k) => us[k].map((v, i) => (v - xold[i]) / sigma));
    for (let i = 0; i < N; i++) for (let j = 0; j < N; j++) {
      let rank = 0; for (let k = 0; k < mu; k++) rank += w[k] * ar[k][i] * ar[k][j];
      C[i][j] = (1 - c1 - cmu) * C[i][j] + c1 * (pc[i] * pc[j] + (1 - hsig) * cc * (2 - cc) * C[i][j]) + cmu * rank;
    }
    sigma *= Math.exp((cs / damps) * (psn / chiN - 1));
    sigma = Math.min(sigma, 0.5);
    if (counteval - eigeneval > lambda / (c1 + cmu) / N / 10) {
      eigeneval = counteval;
      const { vals, vecs } = jacobiEigen(C);
      D = vals.map((v) => Math.sqrt(Math.max(v, 1e-20)));
      B = vecs;
      invsqrtC = Array.from({ length: N }, (_, i) => Array.from({ length: N }, (_, j) => B[i].reduce((s, _, k) => s + (B[i][k] * B[j][k]) / D[k], 0)));
    }
    hist.push({ evals, best: best.f, sigma });
    if (gen % 5 === 0 || evals >= maxEvals) console.log(`  gen ${gen}  evals ${evals}  best ${best.f.toFixed(4)}  sigma ${sigma.toFixed(3)}`);
  }
  }

  const outDir = path.join(dl, 'tune', label);
  fs.mkdirSync(outDir, { recursive: true });
  const bestVals = toVals(best.u);
  // the search reuses each region's slide between full searches; decide on exact (full) values
  const exact = (r) => (terms.match && !(lossOpts.colorW || lossOpts.edgeW) ? matchLoss(MP, r.img.rgb, { full: true }).loss * 10 * terms.match : r.loss);
  const improved = exact(best.r) < exact(start) - 1e-4;
  writePNG(path.join(outDir, 'before.png'), tgt.w, tgt.h, rgbToRGBA(start.img));
  writePNG(path.join(outDir, 'after.png'), tgt.w, tgt.h, rgbToRGBA(best.r.img));
  fs.writeFileSync(path.join(outDir, 'log.json'), JSON.stringify({ keys, start: { loss: start.loss, dE: start.dE, ncc: start.ncc, values: toVals(x0) },
    best: { loss: best.f, dE: best.r.dE, ncc: best.r.ncc, values: bestVals }, evals, lossMode, elements: onlyEls, hist }, null, 1));
  console.log(`\n${improved ? 'IMPROVED' : 'NO IMPROVEMENT'}: loss ${start.loss.toFixed(4)} -> ${best.f.toFixed(4)}  (${parts(start)}  ->  ${parts(best.r)}) in ${evals} renders`);
  for (const k of keys) {
    const a = spec[k].value, b = bestVals[k];
    const edge = (b - spec[k].min) / (spec[k].max - spec[k].min);
    console.log(`  ${k.padEnd(28)} ${fmt(a)} -> ${fmt(b)}${edge < 0.02 || edge > 0.98 ? '   <- AT BOUND: widen min/max and rerun' : ''}`);
  }
  if (improved && !arg('no-write')) {
    // Write each value where the runtime reads it LAST (params/<prefix>.json overrides params.json), or a saved value
    // can be silently shadowed by an older one.
    const byFile = new Map();
    for (const k of keys) {
      const pf = path.join(root, 'params', `${k.split('.')[0]}.json`);
      const file = arg('params-file') ? paramsFile : fs.existsSync(pf) ? pf : paramsFile;
      if (!byFile.has(file)) byFile.set(file, {});
      byFile.get(file)[k] = +bestVals[k].toPrecision(6);
    }
    for (const [file, kv] of byFile) {
      const saved = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
      Object.assign(saved, kv);
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file, JSON.stringify(saved, null, 1) + '\n');
      console.log(`wrote ${path.relative(process.cwd(), file)}`);
    }
    // Verify: a fresh load of the saved state must reproduce the tuned result.
    const fresh = await openScene(browser, port, page, tgt.w, tgt.h);
    const px = await fresh.page.evaluate(() => window.__dream.pixels());
    const img = decodePixels(px);
    const chk = terms.match ? matchLoss(MP, img.rgb, { full: true }).match : imageLoss(T, img.rgb, lossOpts).loss;
    const want = terms.match ? matchLoss(MP, best.r.img.rgb, { full: true }).match : best.r.loss;
    if (Math.abs(chk - want) > Math.max(0.3, Math.abs(want) * 0.01)) {
      console.log(`WARNING: reloaded scene gives ${chk.toFixed(3)} but the tuned state gave ${want.toFixed(3)}: some saved value `
        + `is shadowed or not applied at load (duplicate param names? values applied only via set()?). Fix before trusting this.`);
      process.exitCode = 4;
    } else console.log(`verified: reloaded scene reproduces the tuned result (${chk.toFixed(3)})`);
    await fresh.ctx.close();
  }
  console.log(`before/after: ${path.relative(process.cwd(), outDir)}/{before,after}.png`);
} catch (e) {
  if (!e.dry) { console.error(`tune failed: ${e.message}`); process.exitCode = 2; }
} finally {
  await browser.close(); server.close();
  if (violations.length) { console.error(`REJECTED: scene requested target data: ${violations.join(', ')}`); process.exitCode = 3; }
}

function fmt(v) { return Math.abs(v) >= 100 ? v.toFixed(1) : Math.abs(v) >= 1 ? v.toFixed(3) : v.toFixed(4); }

function jacobiEigen(A) {
  const n = A.length, a = A.map((r) => r.slice()), v = Array.from({ length: n }, (_, i) => Array.from({ length: n }, (_, j) => (i === j ? 1 : 0)));
  for (let sweep = 0; sweep < 60; sweep++) {
    let off = 0; for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) off += a[i][j] ** 2;
    if (off < 1e-22) break;
    for (let p = 0; p < n; p++) for (let q = p + 1; q < n; q++) {
      if (Math.abs(a[p][q]) < 1e-30) continue;
      const th = (a[q][q] - a[p][p]) / (2 * a[p][q]);
      const t = Math.sign(th || 1) / (Math.abs(th) + Math.sqrt(th * th + 1)), c = 1 / Math.sqrt(t * t + 1), s = t * c;
      for (let k = 0; k < n; k++) { const akp = a[k][p], akq = a[k][q]; a[k][p] = c * akp - s * akq; a[k][q] = s * akp + c * akq; }
      for (let k = 0; k < n; k++) { const apk = a[p][k], aqk = a[q][k]; a[p][k] = c * apk - s * aqk; a[q][k] = s * apk + c * aqk; }
      for (let k = 0; k < n; k++) { const vkp = v[k][p], vkq = v[k][q]; v[k][p] = c * vkp - s * vkq; v[k][q] = s * vkp + c * vkq; }
    }
  }
  return { vals: a.map((r, i) => r[i]), vecs: v }; // columns of v are eigenvectors: v[i][k] = component i of vector k
}
