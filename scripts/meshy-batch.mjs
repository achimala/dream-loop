#!/usr/bin/env node
// Meshy Image to 3D helper (API v2). No dependencies; Node 18+. Run --help for the job format.
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const API = 'https://api.meshy.ai/openapi/v2';
const USER_AGENT = 'dream-loop/meshy-batch';
const FINAL_FAILURES = ['FAILED', 'CANCELED'];

function validatePlan(data, { inputChecks = true } = {}) {
  if (!Array.isArray(data.jobs) || !data.jobs.length) throw new Error('jobs must be a nonempty array.');
  const ids = new Set();
  for (const job of data.jobs) {
    if (!job.id || ids.has(job.id)) throw new Error('Each job needs a unique id.');
    ids.add(job.id);
    if (!job.image || !job.output) throw new Error(`Missing image/output: ${job.id}`);
    // Accepted jobs must remain collectable using their task ID even if their inputs were invalid.
    if (!inputChecks || job.task_id) continue;
    if ('endpoint' in job) throw new Error(`${job.id}: endpoint is a Fal job field; Meshy jobs choose the model with input.ai_model.`);
    const input = job.input || {};
    if (typeof input !== 'object' || Array.isArray(input)) throw new Error(`${job.id}: input must be an object.`);
    if ('image_url' in input || 'input_task_id' in input) throw new Error(`${job.id}: use the local image field; the helper supplies image_url.`);
    for (const field of ['face_limit', 'texture', 'pbr', 'mesh_simplify', 'texture_size']) if (field in input) throw new Error(`${job.id}: ${field} is a Fal option, not a Meshy option.`);
    if ('model_type' in input) throw new Error(`${job.id}: model_type was removed in Meshy API v2; use ai_model.`);
    if (input.should_texture !== false && !input.texture_model) throw new Error(`${job.id}: textured Meshy jobs need texture_model (e.g. "meshy-7").`);
    if (input.texture_model === 'meshy-n1' && input.enable_pbr) throw new Error(`${job.id}: meshy-n1 makes no PBR maps; drop enable_pbr or use texture_model "meshy-7".`);
    if ('target_polycount' in input && !(Number.isInteger(input.target_polycount) && input.target_polycount >= 100)) throw new Error(`${job.id}: target_polycount must be an integer of at least 100.`);
  }
}

function imageMime(bytes) {
  if (bytes.subarray(0, 8).equals(Buffer.from([137,80,78,71,13,10,26,10]))) return 'image/png';
  if (bytes[0] === 255 && bytes[1] === 216) return 'image/jpeg';
  if (bytes.toString('ascii',0,4) === 'RIFF' && bytes.toString('ascii',8,12) === 'WEBP') return 'image/webp';
  throw new Error('Input must be a nonempty PNG, JPEG, or WebP.');
}

function errorDetail(body, key) {
  // Select only human-readable error fields. Never retain echoed inputs or raw bodies.
  const clean = value => String(value).split(key).join('[redacted]')
    .replace(/data:[^\s"']+/gi, '[image redacted]')
    .replace(/https?:\/\/[^\s"']+/gi, '[URL redacted]')
    .replace(/[A-Za-z0-9+/_=-]{80,}/g, '[payload redacted]').slice(0, 400);
  const parts = [body?.code, body?.message].filter(value => typeof value === 'string' && value);
  return parts.length ? clean(parts.join(': ')) : undefined;
}

export async function runBatch(command, filename, { concurrency = 4, fetchFn = fetch, key = process.env.MESHY_API_KEY } = {}) {
  if (!['check', 'submit', 'collect'].includes(command)) throw new Error('Use check, submit or collect.');
  const absolute = path.resolve(filename), base = path.dirname(absolute);
  if (command === 'check') {
    const data = JSON.parse(fs.readFileSync(absolute, 'utf8')); validatePlan(data);
    return data.jobs.map(job => {
      const file = path.resolve(base, job.image);
      try {
        if (['submitting', 'submission-uncertain'].includes(job.state)) return { id: job.id, state: job.state };
        if (!fs.existsSync(file)) return { id: job.id, state: 'waiting-for-image' };
        imageMime(fs.readFileSync(file));
        return { id: job.id, state: job.task_id ? 'already-submitted' : 'ready' };
      } catch (error) { return { id: job.id, state: 'invalid-image', error: error.message }; }
    });
  }
  if (!key) throw new Error('Set MESHY_API_KEY in the environment.');
  const lock = absolute + '.lock';
  const fd = fs.openSync(lock, 'wx');
  try {
    const data = JSON.parse(fs.readFileSync(absolute, 'utf8'));
    validatePlan(data, { inputChecks: command !== 'collect' });
    const save = () => {
      fs.writeFileSync(absolute + '.tmp', JSON.stringify(data, null, 2) + '\n');
      fs.renameSync(absolute + '.tmp', absolute);
    };
    const request = async (url, payload) => {
      const response = await fetchFn(url, {
        method: payload ? 'POST' : 'GET', redirect: 'error',
        headers: { Authorization: `Bearer ${key}`, 'User-Agent': USER_AGENT, ...(payload ? { 'Content-Type': 'application/json' } : {}) },
        ...(payload ? { body: JSON.stringify(payload) } : {}), signal: AbortSignal.timeout(60000),
      });
      if (!response.ok) {
        const error = new Error(`Meshy HTTP ${response.status}`); error.status = response.status;
        try { error.detail = errorDetail(await response.json(), key); } catch { /* No raw HTML/body in logs. */ }
        throw error;
      }
      return response.json();
    };
    const clearError = job => { delete job.error; delete job.error_detail; delete job.error_stage; delete job.error_type; delete job.connection_error; };
    const work = async job => {
      let stage = command;
      try {
        if (command === 'submit') {
          // Never automatically repeat an accepted or uncertain paid submission.
          if (job.task_id || job.state === 'submitting' || job.state === 'submission-uncertain') return;
          const imagePath = path.resolve(base, job.image);
          if (!fs.existsSync(imagePath)) { job.state = 'waiting-for-image'; save(); return; }
          const bytes = fs.readFileSync(imagePath);
          const mime = imageMime(bytes);
          job.state = 'submitting'; job.submitted_at = new Date().toISOString(); clearError(job); save();
          const task = await request(`${API}/image-to-3d`, {
            ...job.input, image_url: `data:${mime};base64,${bytes.toString('base64')}`,
          });
          if (typeof task.id !== 'string' || !task.id) throw new Error('Submission omitted the task ID.');
          Object.assign(job, { task_id: task.id, state: task.status || 'PENDING' });
        } else {
          if (!job.task_id || job.state === 'downloaded' || FINAL_FAILURES.includes(job.state)) return;
          stage = 'status';
          const task = await request(`${API}/tasks/${encodeURIComponent(job.task_id)}`);
          job.state = task.status; job.checked_at = new Date().toISOString(); clearError(job);
          if (typeof task.progress === 'number') job.progress = task.progress;
          save();
          if (FINAL_FAILURES.includes(task.status)) {
            // Meshy refunds failed tasks. A replacement is a deliberate new job, never an automatic retry.
            job.error = `Meshy task ${task.status}`; job.error_stage = 'task';
            if (task.task_error?.type) job.error_type = String(task.task_error.type);
            const detail = errorDetail(task.task_error, key); if (detail) job.error_detail = detail;
            save(); return;
          }
          if (task.status !== 'SUCCEEDED') return;
          stage = 'download';
          const fileUrl = task.output?.model_urls?.glb;
          if (!fileUrl) throw new Error('Succeeded task has no GLB URL; keep "glb" in target_formats.');
          const u = new URL(fileUrl);
          if (u.protocol !== 'https:' || u.username || u.password) throw new Error('Unexpected model download URL.');
          // Do not forward the Meshy credential to the output-file host.
          const response = await fetchFn(fileUrl, { signal: AbortSignal.timeout(120000) });
          if (!response.ok) throw new Error(`Model download HTTP ${response.status}`);
          const bytes = Buffer.from(await response.arrayBuffer());
          if (bytes.length < 20 || bytes.toString('ascii',0,4) !== 'glTF' || bytes.readUInt32LE(4) !== 2 || bytes.readUInt32LE(8) !== bytes.length) throw new Error('Output is not a complete GLB 2.0 file.');
          const output = path.resolve(base, job.output);
          fs.mkdirSync(path.dirname(output), { recursive: true });
          fs.writeFileSync(output + '.part', bytes); fs.renameSync(output + '.part', output);
          Object.assign(job, { state: 'downloaded', bytes: bytes.length, downloaded_at: new Date().toISOString() });
        }
      } catch (error) {
        const connectionCode = error.cause?.code;
        const neverConnected = ['ENOTFOUND', 'EAI_AGAIN', 'ECONNREFUSED', 'ENETUNREACH', 'EHOSTUNREACH', 'UND_ERR_CONNECT_TIMEOUT'].includes(connectionCode);
        // Meshy creates no task for 4xx responses; 429 means wait and submit again.
        if (job.state === 'submitting') job.state = neverConnected || error.status === 429 ? 'not-submitted'
          : [400, 401, 402, 403, 404, 422].includes(error.status) ? 'rejected' : 'submission-uncertain';
        if (stage === 'download') job.state = 'download-error';
        job.error_stage = stage;
        if (error.detail) job.error_detail = error.detail;
        if (connectionCode) job.connection_error = connectionCode;
        // Avoid echoing service payloads, source images, or credentials into logs.
        job.error = error.message.includes(key) ? 'Request failed; credential redacted.' : error.message;
      }
      save();
    };
    const pending = [...data.jobs];
    await Promise.all(Array.from({ length: Math.max(1, Math.min(concurrency, pending.length)) }, async () => {
      while (pending.length) await work(pending.shift());
    }));
    return data.jobs.map(({ id, state, task_id, progress, bytes, error, error_type, error_detail, error_stage, connection_error }) => ({ id, state, task_id, progress, bytes, error, error_type, error_detail, error_stage, connection_error }));
  } finally { fs.closeSync(fd); fs.unlinkSync(lock); }
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  if (process.argv.includes('--help')) {
    console.log('Usage: node meshy-batch.mjs check|submit|collect JOBS.json [CONCURRENCY]\ncheck is offline and needs no API key. submit and collect need MESHY_API_KEY. Paths are relative to JOBS.json. Examples:\n' + JSON.stringify({ jobs: [
      { id: 'gate', image: 'assets/gate.png', output: '../models/gate.glb', input: { ai_model: 'latest', texture_model: 'meshy-7', enable_pbr: true } },
      { id: 'rubble', image: 'assets/rubble.png', output: '../models/rubble.glb', input: { ai_model: 'meshy-t2', texture_model: 'meshy-n1' } },
    ] }, null, 2));
  } else {
    runBatch(process.argv[2], process.argv[3], { concurrency: Number(process.argv[4]) || 4 })
      .then(rows => { console.log(JSON.stringify(rows, null, 2)); if (rows.some(row => row.error)) process.exitCode = 1; })
      .catch(error => { console.error(error.message); process.exitCode = 1; });
  }
}
