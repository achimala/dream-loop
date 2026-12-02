#!/usr/bin/env node
// Parallel rebuilds: when the loop plateaus, rebuild the elements with the most points available from scratch, each
// in a fresh agent session in its own git worktree, then merge the winners and score the result.
//
//   node rebuild.mjs start  --root <project> --baseline <report.json> --elements a,b,c [--cli codex|claude]
//                           [--model <id>] [--minutes 25] [--effort low|medium|high]
//   node rebuild.mjs status --root <project>
//   node rebuild.mjs merge  --root <project>        (merge every rebuild that beat the baseline, then score)
//   node rebuild.mjs stop   --root <project>
//
// Measured: three parallel 25-minute rebuilds of a plateaued build's top elements gained +0.9, +1.9 and +1.3 alone
// and +4.3 merged (40.1 -> 44.4), while the same build's in-session rebuild gained +0.6.
//
// Each worker gets a fresh context, the project at the baseline, and one job: replace one element's implementation.
// Workers remove their element's old code from shared files (main.js, shared modules) and put the new one in its
// own module, so merges rarely conflict; when they do, `merge` stops and says how to resolve.
// Inside an agent sandbox, run start and merge with escalated permissions (they spawn agents and a browser).
import fs from 'node:fs';
import path from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { arg } from './lib.mjs';

const H = path.dirname(fileURLToPath(import.meta.url));
const SKILL = path.resolve(H, '..', '..');
const cmd = process.argv[2];
const root = path.resolve(arg('root', '.'));
const dl = path.join(root, '.dream-loop');
const rdir = path.join(dl, 'rebuilds');
const statusFile = path.join(rdir, 'status.json');
const git = (args, cwd = root, check = true) => {
  const r = spawnSync('git', args, { cwd, encoding: 'utf8' });
  if (check && r.status !== 0) throw new Error(`git ${args.join(' ')} failed in ${cwd}:\n${r.stderr || r.stdout}`);
  return r;
};
const load = () => (fs.existsSync(statusFile) ? JSON.parse(fs.readFileSync(statusFile, 'utf8')) : null);
const save = (s) => fs.writeFileSync(statusFile, JSON.stringify(s, null, 1));
const alive = (pid) => { try { process.kill(pid, 0); return true; } catch { return false; } };
const readJSON = (p) => JSON.parse(fs.readFileSync(p, 'utf8'));

function ensureRepo() {
  if (git(['rev-parse', '--is-inside-work-tree'], root, false).stdout.trim() !== 'true') git(['init', '-q']);
  const gi = path.join(root, '.gitignore');
  const have = fs.existsSync(gi) ? fs.readFileSync(gi, 'utf8') : '';
  const need = ['node_modules', '.dream-loop/', 'dist'].filter((l) => !have.split('\n').includes(l));
  if (need.length) fs.writeFileSync(gi, (have && !have.endsWith('\n') ? have + '\n' : have) + need.join('\n') + '\n');
  git(['add', '-A']);
  const st = git(['status', '--porcelain']).stdout.trim();
  if (st || git(['rev-parse', 'HEAD'], root, false).status !== 0)
    git(['-c', 'user.name=dream-loop', '-c', 'user.email=dream-loop@localhost', 'commit', '-q', '--allow-empty', '-m', 'rebuild baseline']);
  return git(['rev-parse', 'HEAD']).stdout.trim();
}

// copy the measured target data and the baseline score/capture into a worker's .dream-loop
function seedDreamLoop(wdir, baseline) {
  const src = dl, dst = path.join(wdir, '.dream-loop');
  fs.mkdirSync(path.join(dst, 'scores'), { recursive: true });
  fs.mkdirSync(path.join(dst, 'captures'), { recursive: true });
  const skip = (n) => ['captures', 'scores', 'reports', 'rebuilds', 'tune', 'cache', 'backups', 'ledger.jsonl'].includes(n) || /^bak/.test(n) || /^r\d+/.test(n);
  for (const n of fs.readdirSync(src)) if (!skip(n)) fs.cpSync(path.join(src, n), path.join(dst, n), { recursive: true });
  const rep = readJSON(baseline);
  fs.cpSync(path.dirname(baseline), path.join(dst, 'scores', 'baseline'), { recursive: true });
  fs.cpSync(rep.capture, path.join(dst, 'captures', 'baseline'), { recursive: true });
  const r2 = readJSON(path.join(dst, 'scores', 'baseline', 'report.json'));
  r2.capture = path.join(dst, 'captures', 'baseline'); r2.label = 'baseline';
  fs.writeFileSync(path.join(dst, 'scores', 'baseline', 'report.json'), JSON.stringify(r2, null, 1));
  if (fs.existsSync(path.join(root, 'node_modules')) && !fs.existsSync(path.join(wdir, 'node_modules')))
    fs.symlinkSync(path.join(root, 'node_modules'), path.join(wdir, 'node_modules'));
  return r2;
}

function brief(el, base, minutes) {
  const row = (base.elements || []).find((e) => e.id === el) || {};
  return `This project is a three.js scene built with the dream-loop skill (at ${SKILL}; read its SKILL.md and references/harness/workflow.md) to match the target. The score report of the current build is .dream-loop/scores/baseline/report.json (match ${base.global.score}) and its capture is .dream-loop/captures/baseline.

The build has plateaued. You are one of several parallel rebuild workers. Your job: REBUILD the \`${el}\` element (${row.points_available ?? '?'} points available; see its row in the report and its description in .dream-loop/elements.json) from scratch and replace its current implementation. Take a bold, complete approach rather than tweaking what exists. Rules:
- Start with .dream-loop/map.md (where every element's code, params and assets live) instead of searching the tree. If src/elements/${el}.js exists, the element is that one module (build / params / apply / update): rewrite it and add your own assets; touch nothing else. Otherwise put the new implementation in its own module(s) and in shared files only remove the old ${el} code and add the lines that load the new module. Other workers are rebuilding other elements in parallel and your changes will be merged with theirs.
- The skill's rules hold: measured geometry and placement, every surface lit by the scene's lights (the lights-off check must pass), no copies of the target in front of the camera.
- Evaluate every version with one call: \`node ${H}/try.mjs --root . --focus ${el} --keep [--tune '${el}.*'] --why "<what changed>"\` (tune, capture, score and checkpoint in one step; it prints ~6 lines). Individual versions don't need to be ACCEPTed; what counts is the final result. Open images only when the numbers can't tell you what's wrong, and prefer the focus pack's side.jpg.
- Time budget: ${minutes} minutes. Don't use the plateau exit.
- At the end: \`node ${H}/try.mjs --root . --restore-best\`, then \`node ${H}/capture.mjs --root . --out .dream-loop/captures/rebuild-final\` and \`uv run ${H}/score.py .dream-loop .dream-loop/captures/rebuild-final --prev .dream-loop/scores/baseline/report.json --focus ${el} --label rebuild-final\`, and report the final match, the element's score and what you built in three lines.
Don't download assets from the internet; fal.ai is fine. Work autonomously without asking questions.`;
}

function launch(cli, model, wdir, text, log, effort = 'high') {
  const out = fs.openSync(log, 'a');
  let bin, args;
  if (cli === 'claude') {
    bin = 'claude'; args = ['-p', text, '--permission-mode', 'bypassPermissions', '--output-format', 'stream-json', '--verbose', ...(model ? ['--model', model] : [])];
  } else {
    bin = 'codex'; args = ['exec', '--json', '--skip-git-repo-check', '--approve-for-me', ...(model ? ['-m', model] : []),
      '-c', `model_reasoning_effort="${effort}"`, '-c', 'sandbox_workspace_write.network_access=true',
      '--add-dir', H, '--add-dir', path.join(process.env.HOME || '', '.cache', 'uv'), '-C', wdir, text];
  }
  const p = spawn(bin, args, { cwd: wdir, detached: true, stdio: ['ignore', out, out] });
  p.unref();
  return p.pid;
}

function finalOf(w) {
  const rep = path.join(w.dir, '.dream-loop', 'scores', 'rebuild-final', 'report.json');
  if (fs.existsSync(rep)) {
    const r = readJSON(rep);
    const fails = r.elements.filter((e) => e.id === w.element && (e.view_dependent || e.baked_lighting || e.depth_flag)).length > 0;
    return { match: r.global.score, report: rep, final: true, fails };
  }
  const led = path.join(w.dir, '.dream-loop', 'ledger.jsonl');
  if (!fs.existsSync(led)) return null;
  const rows = fs.readFileSync(led, 'utf8').trim().split('\n').filter(Boolean).map((l) => JSON.parse(l));
  return rows.length ? { match: Math.max(...rows.map((r) => r.match)), final: false } : null;
}

if (cmd === 'start') {
  const baseline = path.resolve(arg('baseline'));
  const els = String(arg('elements') ?? '').split(',').filter(Boolean);
  const known = new Set(readJSON(path.join(dl, 'target', 'regions.json')).elements.map((e) => e.id));
  const bad = els.filter((e) => !known.has(e));
  if (!els.length || bad.length) throw new Error(`--elements must list target element ids${bad.length ? `; unknown: ${bad.join(', ')}` : ''}`);
  const cli = arg('cli', 'codex'), model = arg('model', ''), minutes = parseInt(arg('minutes', '25'));
  if (!fs.existsSync(baseline)) throw new Error(`no baseline report at ${baseline}`);
  fs.mkdirSync(rdir, { recursive: true });
  const head = ensureRepo();
  const base = readJSON(baseline);
  const st = { baseline, base_match: base.global.score, head, started: new Date().toISOString(), minutes, workers: [] };
  for (const el of els) {
    const wdir = `${root}-rebuild-${el}`;
    if (fs.existsSync(wdir)) { git(['worktree', 'remove', '--force', wdir], root, false); fs.rmSync(wdir, { recursive: true, force: true }); }
    git(['branch', '-D', `rebuild/${el}`], root, false);
    git(['worktree', 'add', '-q', '-b', `rebuild/${el}`, wdir, head]);
    const b = seedDreamLoop(wdir, baseline);
    const log = path.join(rdir, `${el}.log`);
    // workers evaluate with try.mjs: give each a baseline state at the copied baseline
    fs.mkdirSync(path.join(wdir, '.dream-loop', 'try'), { recursive: true });
    fs.writeFileSync(path.join(wdir, '.dream-loop', 'try', 'state.json'), JSON.stringify({ report: path.join(wdir, '.dream-loop', 'scores', 'baseline', 'report.json'),
      commit: head, n: 0, kept: 0 }, null, 1));
    spawnSync('uv', ['run', path.join(H, 'map.py'), wdir, '--report', path.join(wdir, '.dream-loop', 'scores', 'baseline', 'report.json')], { stdio: 'ignore' });
    const pid = launch(cli, model, wdir, brief(el, b, minutes), log, arg('effort', 'high'));
    st.workers.push({ element: el, dir: wdir, branch: `rebuild/${el}`, pid, log, merged: false });
    console.log(`started ${el}: ${wdir} (pid ${pid}, log ${path.relative(root, log)})`);
  }
  save(st);
  // hard stop: kill workers that overrun by 10 minutes
  const killer = spawn(process.execPath, ['-e', `setTimeout(()=>{for(const p of ${JSON.stringify(st.workers.map((w) => w.pid))}){try{process.kill(p)}catch{}}}, ${(minutes + 10) * 60000})`], { detached: true, stdio: 'ignore' });
  killer.unref();
  console.log(`\n${els.length} rebuilds running (${minutes} min each, hard stop at ${minutes + 10}). Poll with \`node ${path.relative(process.cwd(), fileURLToPath(import.meta.url))} status --root ${root}\`, then merge.`);
} else if (cmd === 'status') {
  const st = load(); if (!st) throw new Error('no rebuilds started');
  const mins = ((Date.now() - Date.parse(st.started)) / 60000).toFixed(0);
  console.log(`baseline ${st.base_match} - ${mins} min since start`);
  for (const w of st.workers) {
    const f = finalOf(w);
    console.log(`  ${w.element.padEnd(16)} ${alive(w.pid) ? 'running' : 'done   '}  ${f ? `${f.final ? 'final' : 'best so far'} ${f.match} (${(f.match - st.base_match >= 0 ? '+' : '')}${(f.match - st.base_match).toFixed(2)})` : 'no score yet'}${w.merged ? '  [merged]' : ''}`);
  }
  if (st.workers.every((w) => !alive(w.pid))) console.log('\nall done: run merge');
} else if (cmd === 'merge') {
  const st = load(); if (!st) throw new Error('no rebuilds started');
  if (st.workers.some((w) => alive(w.pid))) console.log('WARNING: some workers are still running; merging only finished ones');
  if (git(['diff', '--name-only', '--diff-filter=U']).stdout.trim()) {
    console.log('Unresolved conflicts remain. Resolve them (rule below), `git add` the files, `git commit --no-edit`, then rerun merge.');
    process.exit(3);
  }
  // finish a merge the conductor just resolved and committed
  const pending = st.workers.find((w) => w.merging);
  if (pending) { pending.merging = false; pending.merged = true; save(st); }
  const ready = st.workers.filter((w) => !w.merged && !w.skipped && !alive(w.pid)).map((w) => ({ w, f: finalOf(w) }))
    .sort((a, b) => (b.f?.match ?? -1e9) - (a.f?.match ?? -1e9));
  for (const { w, f } of ready) {
    if (!f || f.match <= st.base_match) { w.skipped = true; console.log(`skip ${w.element}: ${f ? f.match : 'no score'} does not beat the baseline ${st.base_match}`); continue; }
    if (f.fails) { w.skipped = true; console.log(`skip ${w.element}: its final version fails the real-3D checks (view-dependent, baked lighting or wrong depth)`); continue; }
    git(['add', '-A'], w.dir);
    git(['-c', 'user.name=dream-loop', '-c', 'user.email=dream-loop@localhost', 'commit', '-q', '--allow-empty', '-m', `rebuild ${w.element} (${f.match})`], w.dir);
    const r = git(['-c', 'user.name=dream-loop', '-c', 'user.email=dream-loop@localhost', '-c', 'merge.conflictStyle=diff3', 'merge', '--no-ff', '--no-edit', w.branch], root, false);
    if (r.status !== 0) {
      w.merging = true; save(st);
      const files = git(['diff', '--name-only', '--diff-filter=U']).stdout.trim();
      console.log(`CONFLICT merging ${w.element} in:\n${files}\n
Each worker removed its own element's old code from shared files and added the lines that load its new module. Resolve
every conflict by applying BOTH sides: drop the code that either side removed, keep the lines that either side added
(e.g. both new imports, both new build calls; a list entry removed by either side stays removed). The ||||||| block is
the common baseline. Then \`git add\` the files, \`git commit --no-edit\`, and rerun merge.`);
      process.exit(3);
    }
    w.merged = true; save(st);
    console.log(`merged ${w.element} (${f.match}, ${(f.match - st.base_match).toFixed(2)} alone)`);
  }
  const merged = st.workers.filter((w) => w.merged).map((w) => w.element);
  if (!merged.length) { console.log('nothing merged'); process.exit(0); }
  const label = `rebuild-merged-${merged.join('+')}`.slice(0, 80);
  const cap = path.join(dl, 'captures', label);
  const c = spawnSync(process.execPath, [path.join(H, 'capture.mjs'), '--root', arg('serve-root', root), '--dl', dl, '--out', cap], { stdio: 'inherit', cwd: root });
  if (c.status !== 0) { console.log('capture failed; fix the merged build, then capture and score it yourself'); process.exit(4); }
  spawnSync('uv', ['run', path.join(H, 'score.py'), dl, cap, '--label', label, '--prev', st.baseline], { stdio: 'inherit', cwd: root });
  const mr = readJSON(path.join(dl, 'scores', label, 'report.json'));
  const bad = mr.elements.filter((e) => e.view_dependent || e.baked_lighting || e.depth_flag).map((e) => e.id);
  if (bad.length) console.log(`\nWARNING: in the merged build ${bad.join(', ')} fail the real-3D checks. Revert the merge that broke them (git log --merges) and rescore.`);
  console.log(`\nmerged ${merged.join(', ')}. If the frame match beat ${st.base_match} keep it (it is committed); otherwise \`git reset --hard ${st.head}\`` +
    ` or revert the worst rebuild's merge commit and rescore.`);
} else if (cmd === 'stop') {
  const st = load(); if (!st) throw new Error('no rebuilds started');
  for (const w of st.workers) if (alive(w.pid)) { try { process.kill(w.pid); console.log(`stopped ${w.element}`); } catch {} }
} else {
  console.log('usage: rebuild.mjs start|status|merge|stop --root <project> ...');
  process.exit(1);
}
