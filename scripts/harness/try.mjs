#!/usr/bin/env node
// One call per experiment: tune -> capture -> score -> verdict -> keep (git commit) or restore (git reset).
//
//   node try.mjs --root <project> --focus <id[,id]> [--tune '<params glob>'] [--evals 300] [--label <name>]
//                [--around] [--clip] [--serve-root <dir>] [--why "<one line: what this change does>"]
//   node try.mjs --root <project> --init [--baseline <report.json>]     (first call: commit the build as baseline)
//   --keep: commit the change even if the ratchet rejects it (a checkpoint, for rebuilds that get worse before better);
//   node try.mjs --root <project> --restore-best    (go back to the best-scoring checkpoint)
//
// Prints ~10 lines: the verdict, the frame and focus deltas, the focus element's top issues, the biggest gaps, and
// where the images are (don't open them unless you need to). Keeps the change (commits it) on ACCEPT and restores
// the last kept state exactly on REJECT, so nothing needs backing up by hand. State: .dream-loop/try/state.json.
// Why: most of a loop's time is model round trips, not tools. One call here replaces 6-8 (backup, tune, capture,
// score, read report, decide, restore).
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { arg } from './lib.mjs';

const H = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(arg('root', '.'));
const dl = path.join(root, '.dream-loop');
const tdir = path.join(dl, 'try');
const stateFile = path.join(tdir, 'state.json');
const flag = (k) => process.argv.includes(`--${k}`);
const git = (args, check = true) => {
  const r = spawnSync('git', ['-c', 'user.name=dream-loop', '-c', 'user.email=dream-loop@localhost', ...args], { cwd: root, encoding: 'utf8' });
  if (check && r.status !== 0) throw new Error(`git ${args.join(' ')}: ${r.stderr || r.stdout}`);
  return r;
};
const run = (cmd, args, log) => {
  const r = spawnSync(cmd, args, { cwd: root, encoding: 'utf8', maxBuffer: 64 << 20 });
  if (log) fs.writeFileSync(log, (r.stdout || '') + (r.stderr || ''));
  return r;
};
const readJSON = (p) => JSON.parse(fs.readFileSync(p, 'utf8'));
fs.mkdirSync(tdir, { recursive: true });

function ensureRepo() {
  if (git(['rev-parse', '--is-inside-work-tree'], false).stdout.trim() !== 'true') git(['init', '-q']);
  const gi = path.join(root, '.gitignore');
  const have = fs.existsSync(gi) ? fs.readFileSync(gi, 'utf8') : '';
  const need = ['node_modules', '.dream-loop/', 'dist'].filter((l) => !have.split('\n').includes(l));
  if (need.length) fs.writeFileSync(gi, (have && !have.endsWith('\n') ? have + '\n' : have) + need.join('\n') + '\n');
}

function summary(rep, prev, focus) {
  const L = [];
  const g = rep.global.score, d = prev ? g - prev.global.score : null;
  const v = rep.verdict;
  L.push(`${v ? (v.accept ? 'ACCEPT' : 'REJECT') + ': ' + v.reason : 'scored'} | match ${g.toFixed(2)}${d != null ? ` (${d >= 0 ? '+' : ''}${d.toFixed(2)})` : ''}`);
  const pm = Object.fromEntries((prev?.elements || []).map((e) => [e.id, e]));
  for (const id of focus) {
    const e = rep.elements.find((x) => x.id === id); if (!e) continue;
    const pd = pm[id] ? ` (${e.score - pm[id].score >= 0 ? '+' : ''}${(e.score - pm[id].score).toFixed(1)})` : '';
    L.push(`${id}: score ${e.score.toFixed(1)}${pd}, ${e.points_available.toFixed(2)} pts available; ${(e.issues || []).slice(0, 3).join('; ') || 'no issues'}`);
  }
  const bad = rep.elements.filter((e) => e.view_dependent || e.baked_lighting || e.depth_flag).map((e) => `${e.id}${e.view_dependent ? ' VIEW-DEPENDENT' : ''}${e.baked_lighting ? ' BAKED-LIGHTING' : ''}${e.depth_flag ? ' WRONG-DEPTH' : ''}`);
  if (bad.length) L.push(`checks: ${bad.join(', ')}`);
  const top = [...rep.elements].sort((a, b) => b.points_available - a.points_available).slice(0, 4);
  L.push(`biggest gaps: ${top.map((e) => `${e.id} ${e.points_available.toFixed(1)}`).join(', ')}`);
  return L;
}

const st = fs.existsSync(stateFile) ? readJSON(stateFile) : null;

if (flag('init')) {
  ensureRepo();
  git(['add', '-A']);
  git(['commit', '-q', '--allow-empty', '-m', 'try: baseline']);
  let base = arg('baseline');
  if (!base) {
    const cap = path.join(dl, 'captures', 'try-base');
    const c = run(process.execPath, [path.join(H, 'capture.mjs'), '--root', arg('serve-root', root), '--dl', dl, '--out', cap], path.join(tdir, 'init-capture.log'));
    if (c.status !== 0) { console.log(`capture failed: see ${path.join(tdir, 'init-capture.log')}`); process.exit(2); }
    run('uv', ['run', path.join(H, 'score.py'), dl, cap, '--label', 'try-base'], path.join(tdir, 'init-score.log'));
    base = path.join(dl, 'scores', 'try-base', 'report.json');
  }
  const rep = readJSON(path.resolve(base));
  fs.writeFileSync(stateFile, JSON.stringify({ report: path.resolve(base), commit: git(['rev-parse', 'HEAD']).stdout.trim(), n: 0, kept: 0 }, null, 1));
  console.log(summary(rep, null, []).join('\n'));
  console.log(`baseline committed; every change from here: node ${path.relative(root, path.join(H, 'try.mjs'))} --root . --focus <id> [--tune '<id>.*']`);
  process.exit(0);
}
if (!st) { console.log('run with --init first'); process.exit(1); }
if (flag('restore-best')) {
  if (!st.best) { console.log('no checkpoints yet'); process.exit(0); }
  git(['reset', '-q', '--hard', st.best.commit]); git(['clean', '-qfd']);
  fs.writeFileSync(stateFile, JSON.stringify({ ...st, commit: st.best.commit, report: st.best.report }, null, 1));
  console.log(`restored the best checkpoint: ${st.best.label} (match ${st.best.match})`);
  process.exit(0);
}

const focus = String(arg('focus', '')).split(',').filter(Boolean);
if (!focus.length) { console.log('--focus <element id> is required'); process.exit(1); }
const n = st.n + 1;
const label = arg('label', `t${String(n).padStart(3, '0')}-${focus[0]}`);
const logs = path.join(tdir, label); fs.mkdirSync(logs, { recursive: true });
const out = [];
if (arg('tune')) {
  const t = run(process.execPath, [path.join(H, 'tune.mjs'), '--root', arg('serve-root', root), '--dl', dl, '--params', arg('tune'),
    '--elements', focus.join(','), '--evals', arg('evals', '300'), '--scale', arg('scale', '0.25'), '--label', label], path.join(logs, 'tune.log'));
  const m = (t.stdout || '').match(/(IMPROVED|NO IMPROVEMENT)[^\n]*/); const bound = ((t.stdout || '').match(/AT BOUND/g) || []).length;
  out.push(`tune: ${m ? m[0].slice(0, 110) : 'failed (see tune.log)'}${bound ? ` | ${bound} param(s) AT BOUND: widen their ranges` : ''}`);
}
const cap = path.join(dl, 'captures', label);
const capArgs = [path.join(H, 'capture.mjs'), '--root', arg('serve-root', root), '--dl', dl, '--out', cap];
if (flag('around')) capArgs.push('--around', '1');
if (flag('clip')) capArgs.push('--clip', '1');
const c = run(process.execPath, capArgs, path.join(logs, 'capture.log'));
if (c.status !== 0) {
  git(['reset', '-q', '--hard', st.commit]); git(['clean', '-qfd']);
  console.log(`REJECT: capture failed (restored). ${((c.stderr || c.stdout || '').trim().split('\n').slice(-3).join(' | ')).slice(0, 300)}\nlog: ${path.join(logs, 'capture.log')}`);
  fs.writeFileSync(stateFile, JSON.stringify({ ...st, n }, null, 1));
  process.exit(3);
}
const meta = readJSON(path.join(cap, 'meta.json'));
if (meta.page_errors?.length) out.push(`page errors: ${meta.page_errors.slice(0, 2).join(' | ').slice(0, 200)}`);
run('uv', ['run', path.join(H, 'score.py'), dl, cap, '--label', label, '--prev', st.report, '--focus', focus.join(','), '--pack', focus.join(',')], path.join(logs, 'score.log'));
const repPath = path.join(dl, 'scores', label, 'report.json');
if (!fs.existsSync(repPath)) { git(['reset', '-q', '--hard', st.commit]); git(['clean', '-qfd']); console.log(`REJECT: scoring failed (restored); log ${path.join(logs, 'score.log')}`); process.exit(3); }
const rep = readJSON(repPath), prev = readJSON(st.report);
let accept = !!rep.verdict?.accept;
const extra = [];
if (flag('around')) {
  const args = [path.join(H, 'around.py'), dl, cap, '--label', label, '--score', repPath];
  if (st.around) args.push('--prev', st.around);
  run('uv', ['run', ...args], path.join(logs, 'around.log'));
  const ar = readJSON(path.join(dl, 'around', label, 'report.json'));
  extra.push(`look-around: completeness ${ar.completeness}${ar.verdict ? ` (${ar.verdict.accept ? 'ok' : 'REJECT: ' + ar.verdict.reason})` : ''}${ar.camera_locked.length ? ` | camera-locked: ${ar.camera_locked.join(', ')}` : ''} | sheet ${path.join(dl, 'around', label, 'sheet.jpg')}`);
  if (st.around) accept = ar.verdict.accept && (rep.global.score >= prev.global.score - 1.0);
  st.aroundNext = path.join(dl, 'around', label, 'report.json');
}
if (flag('clip')) {
  const args = [path.join(H, 'alive.py'), dl, cap, '--label', label];
  if (st.alive) args.push('--prev', st.alive);
  run('uv', ['run', ...args], path.join(logs, 'alive.log'));
  const al = readJSON(path.join(dl, 'alive', label, 'report.json'));
  const failing = al.plan.filter((p) => !p.ok).map((p) => `${p.element}: ${p.why}`);
  extra.push(`alive: plan ${al.plan_ok}/${al.plan_total}, worst frame -${al.look_drop}${al.flicker.length ? `, FLICKER ${al.flicker.join(', ')}` : ''}${failing.length ? ` | failing: ${failing.slice(0, 3).join('; ')}` : ''}`);
  if (st.alive) accept = al.verdict.accept && (rep.global.score >= prev.global.score - 1.0);
  st.aliveNext = path.join(dl, 'alive', label, 'report.json');
}
const lines = summary(rep, prev, focus);
if (flag('around') || flag('clip')) lines[0] = `${accept ? 'ACCEPT' : 'REJECT'} (stage ratchet) | match ${rep.global.score.toFixed(2)} (${(rep.global.score - prev.global.score >= 0 ? '+' : '')}${(rep.global.score - prev.global.score).toFixed(2)})`;
const next = { ...st, n };
const keep = flag('keep');
if (keep || accept) {
  git(['add', '-A']);
  git(['commit', '-q', '--allow-empty', '-m', `try ${label}: ${focus.join(',')} ${rep.global.score.toFixed(2)}${arg('why') ? ' - ' + arg('why') : ''}`]);
  next.commit = git(['rev-parse', 'HEAD']).stdout.trim(); next.kept = st.kept + 1;
  if (accept) next.report = repPath;   // --keep checkpoints don't move the ratchet's baseline
  // a checkpoint can be "best" only if its focus elements pass the real-3D checks
  const fails = rep.elements.filter((e) => focus.includes(e.id) && (e.view_dependent || e.baked_lighting || e.depth_flag)).map((e) => e.id);
  if (fails.length) lines.push(`NOT ELIGIBLE as best: ${fails.join(', ')} fail the real-3D checks (view-dependent, baked lighting or wrong depth)`);
  else if (!st.best || rep.global.score > st.best.match) next.best = { match: rep.global.score, commit: next.commit, report: repPath, label };
  if (st.aroundNext || next.aroundNext) next.around = next.aroundNext;
  if (next.aliveNext) next.alive = next.aliveNext;
} else {
  git(['reset', '-q', '--hard', st.commit]); git(['clean', '-qfd']);
}
delete next.aroundNext; delete next.aliveNext;
fs.writeFileSync(stateFile, JSON.stringify(next, null, 1));
fs.appendFileSync(path.join(tdir, 'log.jsonl'), JSON.stringify({ label, time: new Date().toISOString(), focus, match: rep.global.score, accept, why: arg('why') || '' }) + '\n');
console.log([...lines, ...out, ...extra, accept ? 'kept (committed)' : keep ? `checkpoint kept (best so far: ${next.best?.label} ${next.best?.match})` : 'restored the last kept state',
  `images if needed: ${path.join(dl, 'scores', label, 'packs', focus[0], 'side.jpg')} (target | render | error), ${path.join(dl, 'scores', label, 'compare.jpg')}`].join('\n'));
