# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow"]
# ///
"""Look-around check: is the scene complete and real away from the target camera?

    node capture.mjs --root <project> --out <capture> --around 1
    uv run around.py <project>/.dream-loop <capture> --label g03 [--prev <around report.json>] [--score <score report.json>]

A build tuned to one viewpoint is often a stage set: depth shells that only face the target camera, nothing behind
or beside it, backdrops fixed to the screen. capture.mjs --around renders 11 views (turn 45-180 deg either way, look
up/down, step forward/back). For each view this measures, without any reference image:
- holes: below the horizon, pixels where nothing is drawn or only the sky shows (looking through the world);
- back faces: visible pixels that are the back side of a surface (shells seen from behind);
- camera-locked parts: elements that look the same after the camera turns (screen-fixed backdrops, HUD-like cards).
`completeness` = 100 - mean hole % over the views. Back faces are reported per element but not scored: thin things
(leaves, cloth, banners, rings, water sheets) may show their back; solid things (rock, terrain, walls) must not. Writes <dl>/around/<label>/{report.md,
report.json, sheet.jpg}: the sheet shows every view with holes in red and back faces in magenta.
With --prev and --score: a ratchet verdict (keep a change if completeness rose by >= 0.5 or a locked part was fixed,
and the target-view match fell by no more than 1.0).
"""
import argparse, json, math, os, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HORIZON_DEG = 2.0       # rays this far below the horizon must hit the world
LOCK_NCC = 0.92         # an element whose pixels barely change after a >=45 deg turn is fixed to the screen


def quat_rot(q, v):
    x, y, z, w = q
    u = np.array([x, y, z]); s = w
    return 2 * np.dot(u, v) * u + (s * s - np.dot(u, u)) * v + 2 * s * np.cross(u, v)


def ray_below(meta, W, H):
    cam = meta["camera"]; fy = math.tan(math.radians(cam["fov_y_deg"]) / 2); fx = fy * cam.get("aspect", W / H)
    u = (np.arange(W) + 0.5) / W * 2 - 1; v = 1 - (np.arange(H) + 0.5) / H * 2
    X, Y = np.meshgrid(u * fx, v * fy)
    d = np.stack([X, Y, -np.ones_like(X)], -1)
    q = cam["quaternion"]; x, y, z, w = q
    R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    wd = d @ R.T
    elev = np.degrees(np.arcsin(wd[..., 1] / np.linalg.norm(wd, axis=-1)))
    return elev < -HORIZON_DEG


def decode_ids(path, size):
    a = np.asarray(Image.open(path).convert("RGB").resize(size, Image.NEAREST)).astype(np.int32)
    idx = a[..., 0]; ok = (a[..., 2] > 200) & ((idx ^ 0x5A) == a[..., 1])
    return np.where(ok, idx, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dl"); ap.add_argument("capture")
    ap.add_argument("--label", default="around"); ap.add_argument("--prev"); ap.add_argument("--score")
    a = ap.parse_args()
    dl = os.path.abspath(a.dl); cap = os.path.abspath(a.capture)
    regions = json.load(open(os.path.join(dl, "target", "regions.json")))["elements"]
    labels = np.asarray(Image.open(os.path.join(dl, "target", "labels.png")))
    tdep = np.load(os.path.join(dl, "target", "depth.npy")) if os.path.exists(os.path.join(dl, "target", "depth.npy")) else None
    skylike = set()
    for r in regions:
        m = labels == r["index"]
        if r.get("kind") != "ui" and tdep is not None and m.any() and np.isfinite(tdep[m]).mean() < 0.5:
            skylike.add(r["index"])
    names = {r["index"]: r["id"] for r in regions}
    ui = {r["index"] for r in regions if r.get("kind") == "ui"}
    vroot = os.path.join(cap, "around")
    if not os.path.isdir(vroot):
        sys.exit(f"no look-around views in {cap}: capture with --around 1")
    base_rgb = np.asarray(Image.open(os.path.join(cap, "beauty.png")).convert("L")).astype(np.float32)
    H, W = base_rgb.shape
    base_ids = decode_ids(os.path.join(cap, "ids.png"), (W, H)) if os.path.exists(os.path.join(cap, "ids.png")) else None
    views, tiles = [], []
    order = ["turnL135", "turnL90", "turnL45", "turnR45", "turnR90", "turnR135", "turnR180", "lookdown", "lookup", "forward", "back"]
    for name in [n for n in order if os.path.isdir(os.path.join(vroot, n))]:
        vd = os.path.join(vroot, name); meta = json.load(open(os.path.join(vd, "meta.json")))
        beauty = Image.open(os.path.join(vd, "beauty.png")).convert("RGB").resize((W, H))
        depth = np.fromfile(os.path.join(vd, "depth.bin"), np.float32)
        dw, dh = (meta.get("depth") or {}).get("w", W), (meta.get("depth") or {}).get("h", H)
        depth = depth[: dw * dh].reshape(dh, -1) if depth.size >= dw * dh else np.zeros((H, W), np.float32)
        if depth.shape != (H, W):
            depth = np.asarray(Image.fromarray(depth).resize((W, H), Image.NEAREST))
        ids = decode_ids(os.path.join(vd, "ids.png"), (W, H)) if os.path.exists(os.path.join(vd, "ids.png")) else np.zeros((H, W), int)
        drawn = (depth > 0) & np.isfinite(depth) & (depth < 1e7)
        below = ray_below(meta, W, H)
        hole = below & (~drawn | np.isin(ids, list(skylike)))
        back = np.zeros((H, W), bool)
        if os.path.exists(os.path.join(vd, "facing.png")):
            f = np.asarray(Image.open(os.path.join(vd, "facing.png")).convert("RGB").resize((W, H), Image.NEAREST))
            back = (f[..., 1] > 128) & (f[..., 0] < 128)
        back_by = {}
        for i in np.unique(ids[back]):
            back_by[names.get(int(i), "untagged")] = round(float((back & (ids == i)).mean() * 100), 2)
        locked = []
        turned = abs((meta.get("offset") or {}).get("turn", 0)) >= 45
        if turned and base_ids is not None:
            g = np.asarray(beauty.convert("L")).astype(np.float32)
            for i in np.unique(base_ids):
                if i == 0 or i in ui:
                    continue
                m = base_ids == i
                if m.mean() < 0.005:
                    continue
                a0, a1 = base_rgb[m], g[m]
                if a0.std() < 2 or a1.std() < 2:
                    continue
                ncc = float(np.corrcoef(a0, a1)[0, 1])
                if ncc > LOCK_NCC:
                    locked.append({"element": names.get(int(i), str(i)), "ncc": round(ncc, 3)})
        v = {"view": name, "offset": meta.get("offset"), "hole_pct": round(float(hole.mean() * 100), 2),
             "backface_pct": round(float(back.mean() * 100), 2), "drawn_pct": round(float(drawn.mean() * 100), 1),
             "backfaces_by_element": dict(sorted(back_by.items(), key=lambda kv: -kv[1])), "camera_locked": locked}
        views.append(v)
        ov = np.asarray(beauty).astype(np.float32)
        ov[hole] = ov[hole] * 0.3 + np.array([255, 0, 0]) * 0.7
        ov[back] = ov[back] * 0.3 + np.array([255, 0, 255]) * 0.7
        tiles.append((name, Image.fromarray(ov.astype(np.uint8)), v))
    if not views:
        sys.exit("no views found")
    defect = float(np.mean([v["hole_pct"] for v in views]))
    completeness = round(100 - defect, 2)
    locked_all = sorted({l["element"] for v in views for l in v["camera_locked"]})
    rep = {"label": a.label, "capture": cap, "completeness": completeness, "camera_locked": locked_all, "views": views}
    verdict = None
    if a.prev:
        prev = json.load(open(a.prev))
        dc = completeness - prev["completeness"]
        fixed = set(prev.get("camera_locked", [])) - set(locked_all)
        dm = None
        if a.score and prev.get("match") is not None:
            rep["match"] = json.load(open(a.score))["global"]["score"]; dm = rep["match"] - prev["match"]
        elif a.score:
            rep["match"] = json.load(open(a.score))["global"]["score"]
        ok = (dc >= 0.5 or bool(fixed)) and (dm is None or dm >= -1.0) and not (set(locked_all) - set(prev.get("camera_locked", [])))
        verdict = {"accept": bool(ok), "completeness_delta": round(dc, 2), "match_delta": None if dm is None else round(dm, 2),
                   "fixed_locked": sorted(fixed),
                   "reason": ("more complete without hurting the target view" if ok else
                              "target view fell by more than 1.0" if dm is not None and dm < -1.0 else
                              "a new camera-locked part" if set(locked_all) - set(prev.get("camera_locked", [])) else
                              "completeness did not rise by >= 0.5")}
    elif a.score:
        rep["match"] = json.load(open(a.score))["global"]["score"]
    rep["verdict"] = verdict
    out = os.path.join(dl, "around", a.label); os.makedirs(out, exist_ok=True)
    json.dump(rep, open(os.path.join(out, "report.json"), "w"), indent=1)
    L = []
    if verdict:
        L.append(f"**VERDICT: {'ACCEPT' if verdict['accept'] else 'REJECT'}**: {verdict['reason']} (completeness {verdict['completeness_delta']:+.2f}"
                 + (f", target view {verdict['match_delta']:+.2f}" if verdict['match_delta'] is not None else "") + ")\n")
    L.append(f"# look-around {a.label}: completeness {completeness:.2f}" + (f" | target-view match {rep['match']:.2f}" if rep.get("match") is not None else ""))
    L.append("100 = no holes in any look-around view. Red = holes (looking through the world below the horizon: nothing or "
             "only sky there), magenta = back faces (fine on thin things like leaves, cloth, banners, rings; wrong on solid "
             "rock, terrain and walls: a shell seen from behind). Sheet: " + os.path.join(out, "sheet.jpg") + "\n")
    if locked_all:
        L.append(f"**CAMERA-LOCKED** (look the same after the camera turns: fixed to the screen, not part of the world): {', '.join(locked_all)}\n")
    L.append("| view | holes % | back faces % | drawn % | back faces by element |")
    L.append("|---|---:|---:|---:|---|")
    for v in sorted(views, key=lambda v: -(v["hole_pct"] + v["backface_pct"])):
        bb = ", ".join(f"{k} {x}" for k, x in list(v["backfaces_by_element"].items())[:4]) or "-"
        L.append(f"| {v['view']} | {v['hole_pct']:.1f} | {v['backface_pct']:.1f} | {v['drawn_pct']:.0f} | {bb} |")
    open(os.path.join(out, "report.md"), "w").write("\n".join(L) + "\n")
    # contact sheet
    tw = 520; th = int(H * tw / W); cols = 4; rows = math.ceil(len(tiles) / cols)
    sheet = Image.new("RGB", (tw * cols, (th + 30) * rows), (15, 15, 15)); d = ImageDraw.Draw(sheet)
    try:
        f = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 18)
    except Exception:
        f = ImageFont.load_default()
    for k, (name, im, v) in enumerate(tiles):
        x, y = (k % cols) * tw, (k // cols) * (th + 30)
        sheet.paste(im.resize((tw, th)), (x, y + 30))
        d.text((x + 6, y + 6), f"{name}: holes {v['hole_pct']:.1f}%  back {v['backface_pct']:.1f}%" + ("  LOCKED" if v["camera_locked"] else ""), fill=(255, 255, 255), font=f)
    sheet.save(os.path.join(out, "sheet.jpg"), quality=85)
    print("\n".join(L))


if __name__ == "__main__":
    main()
