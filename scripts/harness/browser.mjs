#!/usr/bin/env node
// Start one long-lived headless Chromium for the harness and print its CDP endpoint.
//   node browser.mjs [--port 9333]      (keep it running; e.g. in the background)
//   export DREAM_CDP=http://127.0.0.1:9333   -> capture.mjs / tune.mjs connect to it instead of launching
// Use this inside agent sandboxes that block browser launches: launch this once with escalated permissions,
// then run captures and tunes normally.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { arg, chromiumCandidates, CHROME_ARGS } from './lib.mjs';

const port = parseInt(arg('port', '9333'));
const exe = chromiumCandidates()[0];
if (!exe) { console.error('no Chromium found (set DREAM_CHROMIUM)'); process.exit(2); }
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'dream-browser-'));
const child = spawn(exe, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, '--no-first-run',
  '--no-default-browser-check', ...CHROME_ARGS, 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
child.stderr.on('data', (d) => { if (/DevTools listening/.test(String(d))) console.log(`DREAM_CDP=http://127.0.0.1:${port}`); });
child.on('exit', (c) => { console.error(`browser exited (${c})`); process.exit(c || 0); });
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { child.kill(); process.exit(0); });
