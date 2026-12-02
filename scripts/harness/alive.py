# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Alive check: does the scene move like a living world, without losing the look?

    node capture.mjs --root <project> --out <capture> --clip 1      (frames at t = 0 .. 4 s from the target camera)
    uv run alive.py <project>/.dream-loop <capture> --label m02 [--plan .dream-loop/motion.json] [--prev <alive report.json>]

A still-optimized scene is frozen. The motion plan (.dream-loop/motion.json, written by the builder) lists what
should move:
    {"motions": [{"element": "river", "motion": "water flows downstream, glints shift", "size": "medium"}, ...]}
size: subtle (breathing, slow drift), medium (sway, flow), large (birds crossing, swinging lamps).
For each element this measures, over the clip:
- motion: how much its pixels change over 4 s (luminance std, 0-255 units);
- jitter: how much they change between two frames 1/30 s apart, relative to the motion. Smooth motion changes little
  in 1/30 s; flicker and per-frame noise change as much as over seconds;
- look: the target match of every frame (score v2). Animation may not wreck the still: the worst frame must stay
  within 1.5 of the t=0 frame.
Each plan entry passes when its element moves at least its size's floor and doesn't jitter. Elements not in the plan
should be still or move smoothly. Writes <dl>/alive/<label>/{report.md, report.json, motion.jpg} (motion heat map).
"""
import argparse, json, os, sys
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import slide  # noqa: E402

FLOOR = {"subtle": 0.6, "medium": 1.5, "large": 3.0}   # luminance std over the clip, 0-255 units, within the element
JITTER = 0.6            # close-frame change / clip motion above this = flicker or per-frame noise
LOOK_DROP = 1.5         # worst frame may fall this far below t=0
EDGE_PX = 8             # element rims ignored when measuring its motion


def decode_ids(path, size):
    a = np.asarray(Image.open(path).convert("RGB").resize(size, Image.NEAREST)).astype(np.int32)
    idx = a[..., 0]; ok = (a[..., 2] > 200) & ((idx ^ 0x5A) == a[..., 1])
    return np.where(ok, idx, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dl"); ap.add_argument("capture")
    ap.add_argument("--label", default="alive"); ap.add_argument("--plan"); ap.add_argument("--prev")
    a = ap.parse_args()
    dl = os.path.abspath(a.dl); cap = os.path.abspath(a.capture)
    cdir = os.path.join(cap, "clip")
    if not os.path.isdir(cdir):
        sys.exit(f"no clip in {cap}: capture with --clip 1")
    frames = sorted((float(f[1:-4]), os.path.join(cdir, f)) for f in os.listdir(cdir) if f.startswith("t") and f.endswith(".png"))
    regions = json.load(open(os.path.join(dl, "target", "regions.json")))["elements"]
    names = {r["index"]: r["id"] for r in regions}; ui = {r["index"] for r in regions if r.get("kind") == "ui"}
    T = np.asarray(Image.open(os.path.join(dl, "target.png")).convert("RGB")).astype(np.float32) / 255
    H, W = T.shape[:2]
    ld = lambda p: np.asarray(Image.open(p).convert("RGB").resize((W, H), Image.LANCZOS)).astype(np.float32) / 255
    imgs = [ld(p) for _, p in frames]
    Y = np.stack([255 * (0.2126 * f[..., 0] + 0.7152 * f[..., 1] + 0.0722 * f[..., 2]) for f in imgs])
    ids = decode_ids(os.path.join(cap, "ids.png"), (W, H)) if os.path.exists(os.path.join(cap, "ids.png")) else np.zeros((H, W), int)
    times = [t for t, _ in frames]
    std = Y.std(0)
    # the closest pair of frames (1/30 s apart) for jitter
    k = int(np.argmin(np.diff(times))); dt = times[k + 1] - times[k]
    close = np.abs(Y[k + 1] - Y[k])
    looks = [round(100 * (1 - slide.v2_maps(T, f)["e"].mean()), 2) for f in imgs]
    els = {}
    for i in np.unique(ids):
        if i in ui:
            continue
        m = ids == i
        if m.mean() < 0.002:
            continue
        core = ndi.binary_erosion(m, iterations=EDGE_PX)   # ignore the rim: neighbours swaying across it aren't this element's motion
        m = core if core.sum() > 0.5 * m.sum() * 0.25 else m
        mo = float(std[m].mean()); ji = float(close[m].mean())
        els[names.get(int(i), "ambient (untagged)")] = {"area_pct": round(float(m.mean() * 100), 2), "motion": round(mo, 2),
                                                        "jitter": round(ji / max(mo, 0.25), 2)}
    plan = []
    pp = a.plan or os.path.join(dl, "motion.json")
    if os.path.exists(pp):
        for it in json.load(open(pp)).get("motions", []):
            e = els.get(it.get("element")); size = it.get("size", "medium")
            ok = bool(e and e["motion"] >= FLOOR.get(size, 1.5) and e["jitter"] <= JITTER)
            plan.append({**it, "measured_motion": e["motion"] if e else None, "jitter": e["jitter"] if e else None,
                         "ok": ok, "why": "" if ok else ("element not visible from the target camera" if not e else
                                                         f"moves {e['motion']:.2f} < {FLOOR.get(size, 1.5)} for '{size}'" if e["motion"] < FLOOR.get(size, 1.5) else
                                                         f"jitters ({e['jitter']:.2f} of its motion happens in 1/30 s)")})
    planned = {p["element"] for p in plan}
    flicker = [k_ for k_, e in els.items() if e["motion"] >= 0.6 and e["jitter"] > JITTER]
    look_drop = round(looks[0] - min(looks), 2)
    rep = {"label": a.label, "capture": cap, "times": times, "look_t0": looks[0], "look_min": min(looks), "look_mean": round(float(np.mean(looks)), 2),
           "look_drop": look_drop, "plan_ok": sum(p["ok"] for p in plan), "plan_total": len(plan), "plan": plan,
           "flicker": flicker, "elements": dict(sorted(els.items(), key=lambda kv: -kv[1]["motion"]))}
    verdict = None
    if a.prev:
        prev = json.load(open(a.prev))
        ok = (rep["plan_ok"] > prev["plan_ok"] or (rep["plan_ok"] == prev["plan_ok"] and rep["plan_total"] > prev["plan_total"])) \
            and look_drop <= LOOK_DROP and rep["look_t0"] >= prev["look_t0"] - 0.5 and len(flicker) <= len(prev.get("flicker", []))
        verdict = {"accept": bool(ok), "reason": "more of the plan moves, smoothly, without losing the look" if ok else
                   (f"a frame falls {look_drop:.2f} below t=0 (max {LOOK_DROP})" if look_drop > LOOK_DROP else
                    "the t=0 still got worse" if rep["look_t0"] < prev["look_t0"] - 0.5 else
                    "new flicker" if len(flicker) > len(prev.get("flicker", [])) else "no more plan items pass")}
    rep["verdict"] = verdict
    out = os.path.join(dl, "alive", a.label); os.makedirs(out, exist_ok=True)
    json.dump(rep, open(os.path.join(out, "report.json"), "w"), indent=1)
    heat = np.clip(std / 8.0, 0, 1)
    base = (np.asarray(Image.open(frames[0][1]).convert("L").resize((W, H))).astype(np.float32) * 0.35)
    rgb = np.stack([base + 255 * heat * 0.65, base + 160 * heat * 0.65 * (1 - heat), base], -1)
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8)).save(os.path.join(out, "motion.jpg"), quality=85)
    L = []
    if verdict:
        L.append(f"**VERDICT: {'ACCEPT' if verdict['accept'] else 'REJECT'}**: {verdict['reason']}\n")
    L.append(f"# alive {a.label}: plan {rep['plan_ok']}/{rep['plan_total']} moving | look t=0 {looks[0]:.2f}, worst frame {min(looks):.2f} "
             f"(drop {look_drop:.2f}, max {LOOK_DROP})" + (f" | FLICKER: {', '.join(flicker)}" if flicker else ""))
    L.append(f"Motion heat map (bright = moving): {os.path.join(out, 'motion.jpg')}. Frames: t = {', '.join(f'{t:g}' for t in times)} s.\n")
    if plan:
        L.append("| plan: element | motion | size | measured | jitter | ok |")
        L.append("|---|---|---|---:|---:|---|")
        for p in plan:
            L.append(f"| {p['element']} | {p.get('motion', '')} | {p.get('size', 'medium')} | {p['measured_motion'] if p['measured_motion'] is not None else '-'} | "
                     f"{p['jitter'] if p['jitter'] is not None else '-'} | {'yes' if p['ok'] else 'NO: ' + p['why']} |")
    else:
        L.append(f"No motion plan at {pp}: write one (see the workflow's Alive stage).")
    L.append("\n| element | area % | motion | jitter | in plan |")
    L.append("|---|---:|---:|---:|---|")
    for k_, e in rep["elements"].items():
        L.append(f"| {k_} | {e['area_pct']} | {e['motion']} | {e['jitter']} | {'yes' if k_ in planned else ''} |")
    open(os.path.join(out, "report.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
