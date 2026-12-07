import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { runBatch } from './meshy-batch.mjs';

function fixture(t, count = 2) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'meshy-batch-test-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const filename = path.join(dir, 'jobs.json');
  // A real tiny PNG fixture; only local mocked fetches are used in these tests.
  fs.writeFileSync(path.join(dir, 'input.png'), Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a5XcAAAAASUVORK5CYII=', 'base64'));
  fs.writeFileSync(filename, JSON.stringify({ jobs: Array.from({ length: count }, (_, i) => ({ id: `asset-${i}`, image: 'input.png', output: `models/${i}.glb`, input: { ai_model: 'latest', texture_model: 'meshy-7', enable_pbr: true } })) }));
  return { dir, filename, read: () => JSON.parse(fs.readFileSync(filename)) };
}
const json = (data, status = 200) => new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });
function glb() {
  const raw = JSON.stringify({ asset: { version: '2.0' } });
  const body = Buffer.from(raw.padEnd(Math.ceil(raw.length / 4) * 4, ' '));
  const b = Buffer.alloc(20 + body.length);
  b.write('glTF'); b.writeUInt32LE(2, 4); b.writeUInt32LE(b.length, 8);
  b.writeUInt32LE(body.length, 12); b.write('JSON', 16); body.copy(b, 20);
  return b;
}

test('submits concurrently to v2, resumes without duplicate spending, and collects GLBs', async t => {
  const f = fixture(t); let active = 0, peak = 0, posts = 0, polls = 0;
  const fetchFn = async (url, options) => {
    if (options.method === 'POST') {
      const i = posts++; active++; peak = Math.max(peak, active);
      assert.equal(url, 'https://api.meshy.ai/openapi/v2/image-to-3d');
      assert.equal(options.headers.Authorization, 'Bearer test-only-key');
      assert.match(options.headers['User-Agent'], /^dream-loop\//);
      const body = JSON.parse(options.body);
      assert.match(body.image_url, /^data:image\/png;base64,.+/);
      assert.equal(body.ai_model, 'latest'); assert.equal(body.texture_model, 'meshy-7');
      await new Promise(resolve => setTimeout(resolve, 10)); active--;
      return json({ id: `task-${i}`, type: 'image-to-3d', status: 'PENDING', output: null }, 202);
    }
    if (url.startsWith('https://api.meshy.ai/openapi/v2/tasks/')) {
      polls++;
      return json(polls <= 2 ? { status: 'IN_PROGRESS', progress: 40 } : { status: 'SUCCEEDED', progress: 100, output: { model_urls: { glb: 'https://assets.example/model.glb' } } });
    }
    assert.equal(url, 'https://assets.example/model.glb');
    assert.equal(options.headers, undefined, 'download must not receive Meshy credentials');
    return new Response(glb());
  };
  const config = { key: 'test-only-key', fetchFn };
  await runBatch('submit', f.filename, config);
  assert.equal(peak, 2); assert.equal(posts, 2);
  assert.deepEqual(f.read().jobs.map(j => j.task_id).sort(), ['task-0', 'task-1']);
  await runBatch('submit', f.filename, config); assert.equal(posts, 2);
  const first = await runBatch('collect', f.filename, config);
  assert.ok(first.every(row => row.state === 'IN_PROGRESS' && row.progress === 40));
  const rows = await runBatch('collect', f.filename, config);
  assert.ok(rows.every(row => row.state === 'downloaded'));
  assert.deepEqual(fs.readFileSync(path.join(f.dir, 'models/0.glb')), glb());
});

test('offline preflight catches Fal recipes and missing texture models before any paid request', async t => {
  const f = fixture(t, 1), data = f.read(); let calls = 0;
  const config = { key: '', fetchFn: async () => { calls++; } };
  const expectReject = async (job, pattern) => {
    fs.writeFileSync(f.filename, JSON.stringify({ jobs: [{ ...data.jobs[0], ...job }] }));
    await assert.rejects(runBatch('check', f.filename, config), pattern);
  };
  await expectReject({ endpoint: 'tripo3d/h3.1/image-to-3d' }, /Fal job field/);
  await expectReject({ input: { ai_model: 'latest', texture_model: 'meshy-7', face_limit: 200000 } }, /Fal option/);
  await expectReject({ input: { ai_model: 'latest' } }, /need texture_model/);
  await expectReject({ input: { ai_model: 'meshy-t2', texture_model: 'meshy-n1', enable_pbr: true } }, /no PBR maps/);
  await expectReject({ input: { model_type: 'lowpoly', texture_model: 'meshy-7' } }, /removed in Meshy API v2/);
  fs.writeFileSync(f.filename, JSON.stringify({ jobs: [{ ...data.jobs[0], input: { ai_model: 'latest', should_texture: false } }] }));
  const before = fs.readFileSync(f.filename, 'utf8');
  assert.equal((await runBatch('check', f.filename, config))[0].state, 'ready');
  assert.equal(calls, 0); assert.equal(fs.readFileSync(f.filename, 'utf8'), before);
});

test('invalid images never reach the paid submission API', async t => {
  const f = fixture(t, 1); fs.writeFileSync(path.join(f.dir, 'input.png'), '');
  let called = false;
  const rows = await runBatch('submit', f.filename, { key: 'test-only-key', fetchFn: () => { called = true; } });
  assert.equal(called, false); assert.ok(rows[0].error);
});

test('uncertain submissions are not retried automatically', async t => {
  const f = fixture(t, 1); let calls = 0;
  const options = { key: 'test-only-key', fetchFn: async () => { calls++; throw new Error('network timeout'); } };
  await runBatch('submit', f.filename, options);
  assert.equal(f.read().jobs[0].state, 'submission-uncertain');
  await runBatch('submit', f.filename, options); assert.equal(calls, 1);
  const missingId = fixture(t, 1);
  await runBatch('submit', missingId.filename, { key: 'test-only-key', fetchFn: async () => json({ status: 'PENDING' }, 202) });
  assert.equal(missingId.read().jobs[0].state, 'submission-uncertain');
});

test('rejected and rate-limited submissions report sanitized errors and can be submitted again', async t => {
  const f = fixture(t, 1); const key = 'test-only-secret-key';
  const rows = await runBatch('submit', f.filename, { key, fetchFn: async () => json({
    type: 'insufficient_credits', code: 'insufficient_credits', message: `Not enough credits ${key} data:image/png;base64,AAAA`, input: 'DO NOT SAVE THIS IMAGE',
  }, 402) });
  assert.equal(rows[0].state, 'rejected'); assert.equal(rows[0].error, 'Meshy HTTP 402');
  assert.match(rows[0].error_detail, /^insufficient_credits: Not enough credits/);
  const saved = fs.readFileSync(f.filename, 'utf8');
  for (const value of [key, 'DO NOT SAVE THIS IMAGE', 'base64,AAAA']) assert.equal(saved.includes(value), false);
  const limited = await runBatch('submit', f.filename, { key, fetchFn: async () => json({ type: 'rate_limited', code: 'pending_task_limit_reached', message: 'Too many tasks' }, 429) });
  assert.equal(limited[0].state, 'not-submitted');
  let calls = 0;
  await runBatch('submit', f.filename, { key, fetchFn: async () => { calls++; return json({ id: 'fixed', status: 'PENDING' }, 202); } });
  assert.equal(calls, 1); assert.equal(f.read().jobs[0].task_id, 'fixed');
});

test('failed tasks keep their task ID and error type and are never resubmitted or polled again', async t => {
  const f = fixture(t, 1), data = f.read();
  Object.assign(data.jobs[0], { task_id: 'accepted', state: 'IN_PROGRESS' });
  fs.writeFileSync(f.filename, JSON.stringify(data));
  let posts = 0, gets = 0;
  const config = { key: 'test-only-key', fetchFn: async (url, opts) => {
    if (opts.method === 'POST') posts++; else gets++;
    return json({ status: 'FAILED', task_error: { type: 'server_error', code: null, message: 'Generation failed' } });
  } };
  const rows = await runBatch('collect', f.filename, config);
  assert.equal(rows[0].state, 'FAILED'); assert.equal(rows[0].task_id, 'accepted');
  assert.equal(rows[0].error_type, 'server_error'); assert.equal(rows[0].error_detail, 'Generation failed');
  await runBatch('submit', f.filename, config); await runBatch('collect', f.filename, config);
  assert.equal(posts, 0); assert.equal(gets, 1);
});

test('download failures keep the accepted task for another collect pass', async t => {
  const f = fixture(t, 1), data = f.read();
  Object.assign(data.jobs[0], { task_id: 'accepted', state: 'IN_PROGRESS' });
  fs.writeFileSync(f.filename, JSON.stringify(data));
  const rows = await runBatch('collect', f.filename, { key: 'test-only-key', fetchFn: async url => url.includes('/tasks/')
    ? json({ status: 'SUCCEEDED', output: { model_urls: { glb: 'https://assets.example/model.glb' } } })
    : new Response('not found', { status: 404 }) });
  assert.equal(rows[0].state, 'download-error'); assert.equal(rows[0].task_id, 'accepted');
  assert.equal(fs.existsSync(path.join(f.dir, 'models/0.glb')), false);
});
