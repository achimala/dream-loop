---
name: dream-loop
description: Build a game or app from a description so that a live screenshot matches a generated rendering. Use when the user says "dream loop" or asks for something built to a very high level of graphical fidelity.
license: MIT
---

# dream-loop

This is a process for you to autonomously build extremely impressive visuals, especially for 3D scenes (e.g. in a game or app).

Your first step is to determine which workflow to use:
- **Harness workflow (default).** An objective harness measures the target, builds a measured blockout, scores
  every change against the target, keeps only measured improvements, and tunes every continuous value with an
  optimizer. It needs Node 18+, `uv`, and a fal.ai key (`FAL_KEY` or `FAL_API_KEY`). Read
  [references/harness/workflow.md](references/harness/workflow.md).
- If those prerequisites are missing and can't be installed, fall back. If the user told you to use Plus or Pro,
  do that. Otherwise use Plus for low-tier subscriptions (ChatGPT Plus or equivalent) and Pro for high-tier.

Plus workflow: [references/plus-mode/workflow.md](references/plus-mode/workflow.md). Pro workflow: [references/pro-mode/workflow.md](references/pro-mode/workflow.md).

Read only the workflow you chose. They are not inter-compatible.

# Guidance applicable to all workflows

## General

Create and use a `.dream-loop` folder for working context/files, and gitignore it.

## The target image

The key piece of Dream Loop is to first create the "dream version" of the user request using image generation, then iterate to build it.

If the user supplies this, use that directly.
If not, you need to generate it.

If you don't have an image generation tool, stop and ask the user to either provide the target image, or connect you to an image generation API.

Before generating the image, determine if there is an existing product or if you're starting fresh. If fresh, you can directly generate a new image. If there's an existing product, you should capture a screenshot of the current version of it, then use that as the baseline input to the image model and generate a refined version of it based on the user direction, so that it is an improvement over the original and not a divergence.

When generating images, avoid using words like "concept art" in the prompt. This is not an artist's interpretation. It is meant to be an exact, realistic target screenshot. You will try to match it down to the pixel. For example, if the user is asking you to make a game, you should prompt the image model for a real in-engine screenshot of the target. Not a cinematic shot, photo, painting, artist concept, etc.

Store the image in `.dream-loop/target.png`.

## Time budget

If the user gives a time budget, record the time at start of the loop (after locking target.png), and check the clock between rounds.

Don't degrade visual fidelity to hit the time budget. Don't take shortcuts. It's better to hit the time limit with meaningful, beautiful progress than with something roughly complete but ugly.

If the user doesn't give a time budget, run until you hit an exit criterion, but warn that this may consume a lot of tokens.

