# Meshy bootstrap and batch generation

Use [scripts/meshy-batch.mjs](../scripts/meshy-batch.mjs) for Meshy's Image to 3D API. It requires Node 18+ and `MESHY_API_KEY`, uses the same job-file layout and commands as the Fal helper, sends images as data URIs, and never automatically repeats an accepted or uncertain submission.

Use these working recipes first; do not rebuild the API integration on every run. They were checked against the official [Image to 3D v2](https://docs.meshy.ai/api/v2/image-to-3d) and [Models](https://docs.meshy.ai/api/v2/models) docs on 2026-12-07.

| Role | Starting input | Credits |
|---|---|---|
| Architecture, characters, hero props | `{"ai_model":"latest","texture_model":"meshy-7","enable_pbr":true}` | 30 |
| Small props and dressing | `{"ai_model":"meshy-t2","texture_model":"meshy-n1"}` | 15 |

`latest` is Meshy's newest standard model (currently Meshy 7.5) and moves forward when a newer one ships; send `meshy-7.5` instead if results must stay identical. `meshy-t2` builds a clean triangle mesh of about 4,000 faces by default; set `target_polycount` (100 to 15,000) for a different budget, or use `meshy-t2.5` (up to 30,000) for sharper detail. Every textured job needs `texture_model`, and `meshy-n1` makes no PBR maps, so do not add `enable_pbr` to the small-prop recipe.

Create `.dream-loop/meshy-jobs.json`. Keep its job IDs aligned with `.dream-loop/assets.json`. Paths are relative to the jobs file:

```json
{
  "jobs": [
    {
      "id": "arch",
      "image": "assets/arch.png",
      "output": "../models/arch.glb",
      "input": { "ai_model": "latest", "texture_model": "meshy-7", "enable_pbr": true }
    },
    {
      "id": "rubble",
      "image": "assets/rubble.png",
      "output": "../models/rubble.glb",
      "input": { "ai_model": "meshy-t2", "texture_model": "meshy-n1" }
    }
  ]
}
```

Resolve the script path from this skill's directory, then run:

```sh
node /path/to/dream-loop/scripts/meshy-batch.mjs check .dream-loop/meshy-jobs.json
node /path/to/dream-loop/scripts/meshy-batch.mjs submit .dream-loop/meshy-jobs.json
node /path/to/dream-loop/scripts/meshy-batch.mjs collect .dream-loop/meshy-jobs.json
```

`check` is offline, needs no API key, and does not change the job file. It catches copied Fal fields, a missing `texture_model`, and invalid image files. `submit` skips images that do not exist yet; run it as source images become ready. `collect` performs one status/download pass; rerun it every 15 to 30 seconds while doing useful independent work. Textured Meshy jobs usually finish in 2 to 3 minutes. A fourth argument sets concurrency (default 4). Do not run overlapping commands against the same job file.

`downloaded` means a complete GLB was saved, not that visual validation passed. Preview the models and materials before marking assets ready. Meshy 7.5 meshes can be dense; measure the composed scene's FPS.

Use `state`, `error_type`, and the sanitized `error_detail` before deciding how to recover:

- `rejected`: Meshy refused the request (400 input, 401 key, 402 credits or plan, 403 moderation) and created no task. Fix the reported issue, then submit again.
- `not-submitted`: no connection, or a 429 rate/concurrency limit. No task was created; submit again once access is available or running tasks finish.
- `submission-uncertain` or `submitting`: acceptance is unknown, and every create is a new paid task. Find the task in `GET https://api.meshy.ai/openapi/v2/tasks?type=image-to-3d` (newest first) and copy its `id` into the job's `task_id` before any replacement submission.
- `FAILED`: Meshy refunds failed tasks. For `error_type` `timeout`, `service_unavailable`, or `server_error`, add a replacement job with a new ID that records which job it replaces; for `invalid_input`, fix the source image first.
- `download-error`: retry `collect`. Result URLs stay valid for 3 days; do not regenerate an accepted model because its download failed.

Requests send the User-Agent `dream-loop/meshy-batch`. Task statuses and errors: [Tasks](https://docs.meshy.ai/api/v2/tasks), [Errors](https://docs.meshy.ai/api/v2/errors). Prices: [Pricing](https://docs.meshy.ai/api/pricing).
