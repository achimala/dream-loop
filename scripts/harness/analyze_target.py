# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Decompose the target image into measurable parts, once per target.

    uv run analyze_target.py <project>/.dream-loop  [--elements elements.json] [--skip-geometry]

Reads  .dream-loop/target.png and .dream-loop/elements.json (the element list; format in references/harness/workflow.md).
Writes .dream-loop/target/:
  camera.json      fov_x/fov_y/intrinsics estimated by MoGe-3 (use these for the scene camera)
  depth.npy        metric depth per pixel (float32, NaN where invalid e.g. sky)
  depth.png, normal.png        visualizations
  masks/<id>.png   one mask per element (after overlap resolution, paint order = list order)
  labels.png       8-bit label map (index into regions.json["elements"], 0 = unassigned)
  regions.json     per-element stats: bbox, area, centroid, depth, 3D position, color, detail
  overlay.jpg      color-coded overlay for checking the masks by eye
"""
import argparse, json, os, struct, sys, concurrent.futures as cf
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from falrun import fal_run, data_uri, download  # noqa: E402
import imgmath as im  # noqa: E402


def parse_ply(path):
    with open(path, "rb") as f:
        header = b""
        while not header.endswith(b"end_header\n"):
            header += f.readline()
        lines = header.decode().splitlines()
        n = next(int(l.split()[-1]) for l in lines if l.startswith("element vertex"))
        fmt = next(l.split()[1] for l in lines if l.startswith("format"))
        props, cur = [], None
        for l in lines:
            if l.startswith("element"):
                cur = l.split()[1]
            elif l.startswith("property") and cur == "vertex":
                props.append(l.split())
        tmap = {"float": "f4", "float32": "f4", "double": "f8", "uchar": "u1", "uint8": "u1", "int": "i4", "uint": "u4", "short": "i2", "ushort": "u2"}
        endian = "<" if "little" in fmt else ">"
        dt = np.dtype([(p[2], endian + tmap[p[1]]) for p in props])
        data = np.frombuffer(f.read(n * dt.itemsize), dtype=dt, count=n)
    return data


def geometry(dl, W, H):
    out = os.path.join(dl, "target")
    print("MoGe-3: estimating camera + metric depth ...")
    r = fal_run("microsoft/moge-3", {"image_url": data_uri(os.path.join(dl, "target.png")), "export_glb": False,
                                     "export_ply": True, "apply_mask": True, "enable_safety_checker": False}, label="moge-3")
    cache = os.path.join(dl, "cache")
    download(r["depth_map"]["url"], os.path.join(out, "depth.png"))
    download(r["normal_map"]["url"], os.path.join(out, "normal.png"))
    download(r["mask"]["url"], os.path.join(out, "geometry-valid.png"))
    ply = download(r["point_cloud"]["url"], os.path.join(cache, "moge.ply"))
    K = np.array(r["intrinsics"], dtype=np.float64)
    pts = parse_ply(ply)
    x, y, z = (pts[c].astype(np.float64) for c in ("x", "y", "z"))
    if np.median(z) < 0:  # trimesh export is OpenGL-style (y up, -z forward); convert to OpenCV
        y, z = -y, -z
    ok = z > 1e-6
    u = np.round((K[0, 0] * x[ok] / z[ok] + K[0, 2]) * W - 0.5).astype(int)
    v = np.round((K[1, 1] * y[ok] / z[ok] + K[1, 2]) * H - 0.5).astype(int)
    inb = (u >= 0) & (u < W) & (v >= 0) & (v < H)
    depth = np.full((H, W), np.nan, np.float32)
    depth[v[inb], u[inb]] = z[ok][inb]
    np.save(os.path.join(out, "depth.npy"), depth)
    cam = {"fov_x_deg": r["fov_x"], "fov_y_deg": r["fov_y"], "intrinsics_normalized": r["intrinsics"],
           "width": W, "height": H, "source": "MoGe-3 single-image estimate; treat as a strong prior, tune to confirm",
           "convention": "OpenCV camera: x right, y down, z forward; three.js camera space = (x, -y, -z)"}
    json.dump(cam, open(os.path.join(out, "camera.json"), "w"), indent=1)
    print(f"  fov_x={r['fov_x']:.1f}  fov_y={r['fov_y']:.1f}  valid depth px={np.isfinite(depth).mean()*100:.1f}%")
    return depth, K


def segment(dl, elements, W, H):
    out = os.path.join(dl, "target", "masks-raw")
    os.makedirs(out, exist_ok=True)
    img = data_uri(os.path.join(dl, "target.png"), fmt="JPEG")

    def one(el):
        prompts = el.get("prompts") or ([el["prompt"]] if el.get("prompt") else [])
        acc = np.zeros((H, W), bool)
        kept = 0
        calls = [{"prompt": p} for p in prompts]
        for b in el.get("box_prompts", []):  # one SAM call per box: segments the main object in the box
            calls.append({"prompt": el.get("box_prompt_text", el["id"]),
                          "box_prompts": [{"x_min": b[0], "y_min": b[1], "x_max": b[2], "y_max": b[3]}]})
        if el.get("point_prompts"):  # [[x, y, 1|0], ...]: 1 = on the object, 0 = not on it. One call, one object.
            calls.append({"prompt": el.get("box_prompt_text", el["id"]),
                          "point_prompts": [{"x": int(x), "y": int(y), "label": int(l), "object_id": 1} for x, y, l in el["point_prompts"]]})
        for c in calls:
            res = fal_run("fal-ai/sam-3-1/image", {"image_url": img, "include_scores": True, "return_multiple_masks": True,
                                                   "max_masks": el.get("max_instances", 12), "apply_mask": False, **c})
            scores = res.get("scores") or [1.0] * len(res.get("masks", []))
            for m, s in zip(res.get("masks", []), scores):
                if s is not None and s < el.get("min_score", 0.4) and "box_prompts" not in c and "point_prompts" not in c:
                    continue
                path = download(m["url"], os.path.join(dl, "cache", "sam", f"{el['id']}-{kept}.png"))
                a = np.asarray(Image.open(path).convert("L").resize((W, H), Image.NEAREST)) > 127
                acc |= a
                kept += 1
        Image.fromarray((acc * 255).astype(np.uint8)).save(os.path.join(out, f"{el['id']}.png"))
        return el["id"], acc, kept

    raw = {}
    with cf.ThreadPoolExecutor(8) as ex:
        for eid, m, k in ex.map(one, elements):
            raw[eid] = m
            print(f"  SAM {eid:<22} instances={k:<3} area={m.mean()*100:5.1f}%")
    return raw


def polygon_mask(polys, W, H):
    img = Image.new("L", (W, H))
    d = ImageDraw.Draw(img)
    for poly in polys:
        d.polygon([tuple(p) for p in poly], fill=255)
    return np.asarray(img) > 127


def refine(e, m, W, H, refined):
    """Per-element mask edits from elements.json, applied after SAM (and re-applied by --relabel):
    polygons (union; last resort), close/open (px iterations), fill_holes, box (clip), subtract (other element ids)."""
    from scipy import ndimage as ndi
    if e.get("polygons"):
        m = m | polygon_mask(e["polygons"], W, H)
    if e.get("close"):
        m = ndi.binary_closing(m, iterations=int(e["close"])) | m
    if e.get("open"):
        m = ndi.binary_opening(m, iterations=int(e["open"]))
    if e.get("fill_holes"):
        m = ndi.binary_fill_holes(m)
    if "box" in e:
        x0, y0, x1, y1 = e["box"]
        clip = np.zeros_like(m); clip[y0:y1, x0:x1] = True
        m = m & clip
    for o in e.get("subtract", []):
        if o in refined:
            m = m & ~refined[o]
    return m


def rect_masks(elements, W, H):
    """Elements given as explicit rectangles (e.g. HUD widgets) instead of prompts."""
    raw = {}
    for el in elements:
        m = np.zeros((H, W), bool)
        for x0, y0, x1, y1 in el["rects"]:
            m[y0:y1, x0:x1] = True
        raw[el["id"]] = m
    return raw


PALETTE = [(230, 25, 75), (60, 180, 75), (255, 225, 25), (0, 130, 200), (245, 130, 48), (145, 30, 180), (70, 240, 240),
           (240, 50, 230), (210, 245, 60), (250, 190, 212), (0, 128, 128), (220, 190, 255), (170, 110, 40), (255, 250, 200),
           (128, 0, 0), (170, 255, 195), (128, 128, 0), (255, 215, 180), (0, 0, 128), (128, 128, 128), (255, 255, 255)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dl", help="path to the project's .dream-loop folder")
    ap.add_argument("--elements", default=None)
    ap.add_argument("--skip-geometry", action="store_true", help="reuse existing depth.npy/camera.json")
    ap.add_argument("--only", default=None, help="comma list: re-segment only these element ids (others reuse masks-raw)")
    ap.add_argument("--relabel", action="store_true", help="no fal calls: rebuild labels/stats from masks-raw + current elements.json edits")
    a = ap.parse_args()
    dl = os.path.abspath(a.dl)
    spec = json.load(open(a.elements or os.path.join(dl, "elements.json")))
    elements = spec["elements"]
    target = np.asarray(Image.open(os.path.join(dl, "target.png")).convert("RGB"))
    H, W = target.shape[:2]
    os.makedirs(os.path.join(dl, "target", "masks"), exist_ok=True)

    with cf.ThreadPoolExecutor(2) as ex:
        if (a.skip_geometry or a.relabel) and os.path.exists(os.path.join(dl, "target", "depth.npy")):
            gfut = None
        else:
            gfut = ex.submit(geometry, dl, W, H)
        only = set(a.only.split(",")) if a.only else None
        segd = lambda e: bool(e.get("prompts") or e.get("prompt") or e.get("box_prompts") or e.get("point_prompts"))
        rawp = lambda e: os.path.join(dl, "target", "masks-raw", f"{e['id']}.png")
        need = [e for e in elements if segd(e) and (only is None or e["id"] in only)
                and not (a.relabel and os.path.exists(rawp(e)))]
        raw = segment(dl, need, W, H) if need else {}
        for e in elements:
            if not segd(e) and "rects" not in e:
                raw[e["id"]] = np.zeros((H, W), bool)
                continue
            if "rects" in e:
                raw.update(rect_masks([e], W, H))
            elif e["id"] not in raw:
                p = os.path.join(dl, "target", "masks-raw", f"{e['id']}.png")
                raw[e["id"]] = np.asarray(Image.open(p).convert("L")) > 127
        if gfut:
            gfut.result()
    depth = np.load(os.path.join(dl, "target", "depth.npy"))
    cam = json.load(open(os.path.join(dl, "target", "camera.json")))
    K = np.array(cam["intrinsics_normalized"])

    # Paint order: later elements win overlaps. Optional "parent" keeps hierarchy for reporting.
    dz = np.where(np.isfinite(depth), depth, np.inf)  # invalid depth (sky) counts as infinitely far

    def in_depth(e):
        lo, hi = e.get("depth_range", [0, None])
        return (dz >= lo) & (dz <= (np.inf if hi is None else hi))

    refined = {}
    for e in elements:
        refined[e["id"]] = raw[e["id"]] if "rects" in e else refine(e, raw[e["id"]], W, H, refined)
    labels = np.zeros((H, W), np.uint8)
    for i, e in enumerate(elements, start=1):
        m = refined[e["id"]]
        if "depth_range" in e:
            m = m & in_depth(e)
        labels[m] = i
    # "fill" takes whatever is still unassigned inside its box (and depth_range), for stuff SAM can't
    # segment as objects: forest canopy, mist, valley floor, open sky. Applied in list order.
    for i, e in enumerate(elements, start=1):
        if "fill" in e:
            x0, y0, x1, y1 = e["fill"]
            box = np.zeros((H, W), bool); box[y0:y1, x0:x1] = True
            labels[box & (labels == 0) & in_depth(e)] = i
    # Thin unassigned seams (depth-discontinuity pixels MoGe marks invalid) take the nearest label.
    from scipy import ndimage as ndi
    dist, (iy, ix) = ndi.distance_transform_edt(labels == 0, return_indices=True)
    seam = (labels == 0) & (dist <= 8)
    labels[seam] = labels[iy[seam], ix[seam]]
    Image.fromarray(labels).save(os.path.join(dl, "target", "labels.png"))

    lab = im.srgb_to_lab(target.astype(np.float32) / 255)
    bands = im.band_energy(lab[..., 0], levels=3)
    regions = []
    for i, e in enumerate(elements, start=1):
        m = labels == i
        Image.fromarray((m * 255).astype(np.uint8)).save(os.path.join(dl, "target", "masks", f"{e['id']}.png"))
        area = float(m.mean())
        rec = {"id": e["id"], "index": i, "kind": e.get("kind", "scene"), "parent": e.get("parent"), "description": e.get("description", ""),
               "area_pct": round(area * 100, 3), "raw_area_pct": round(float(refined[e["id"]].mean()) * 100, 3)}
        if area > 0:
            ys, xs = np.nonzero(m)
            rec["bbox"] = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
            rec["centroid_px"] = [round(float(xs.mean()), 1), round(float(ys.mean()), 1)]
            L, A, B = (float(lab[..., c][m].mean()) for c in range(3))
            rec["mean_lab"] = [round(L, 1), round(A, 1), round(B, 1)]
            rec["mean_srgb_hex"] = "#%02x%02x%02x" % tuple(int(v) for v in target[m].mean(0))
            rec["detail_energy"] = [round(float(b[m].mean()), 3) for b in bands]
            d = depth[m]
            d = d[np.isfinite(d)]
            if d.size > 50:
                rec["depth_m"] = {"p10": round(float(np.percentile(d, 10)), 2), "median": round(float(np.median(d)), 2),
                                  "p90": round(float(np.percentile(d, 90)), 2), "valid_pct": round(d.size / m.sum() * 100, 1)}
                # 3D centroid of the element in three.js camera space (x right, y up, -z forward), metres
                cx, cy = rec["centroid_px"]
                zc = float(np.median(d))
                X = ((cx + 0.5) / W - K[0, 2]) / K[0, 0] * zc
                Y = ((cy + 0.5) / H - K[1, 2]) / K[1, 1] * zc
                rec["camera_space_xyz"] = [round(X, 2), round(-Y, 2), round(-zc, 2)]
            else:
                rec["depth_m"] = None
        regions.append(rec)
    unassigned = float((labels == 0).mean())
    json.dump({"width": W, "height": H, "camera": cam, "unassigned_pct": round(unassigned * 100, 2),
               "elements": regions}, open(os.path.join(dl, "target", "regions.json"), "w"), indent=1)

    # Overlay for eyeballing the decomposition
    ov = target.astype(np.float32).copy()
    for i, e in enumerate(elements, start=1):
        m = labels == i
        c = np.array(PALETTE[(i - 1) % len(PALETTE)], np.float32)
        ov[m] = ov[m] * 0.45 + c * 0.55
    ov[labels == 0] = ov[labels == 0] * 0.3
    o = Image.fromarray(ov.clip(0, 255).astype(np.uint8))
    d = ImageDraw.Draw(o)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 15)
    except Exception:
        font = ImageFont.load_default()
    for r in regions:
        if r.get("centroid_px"):
            x, y = r["centroid_px"]
            d.text((x, y), r["id"], fill="white", font=font, stroke_width=2, stroke_fill="black", anchor="mm")
    o.save(os.path.join(dl, "target", "overlay.jpg"), quality=88)
    print(f"\nwrote {dl}/target/  ({len(regions)} elements, unassigned {unassigned*100:.1f}% of pixels)")
    for r in sorted(regions, key=lambda r: -r["area_pct"]):
        dm = r.get("depth_m") or {}
        print(f"  {r['id']:<22} {r['area_pct']:6.2f}%  depth~{dm.get('median','-')}  {r.get('mean_srgb_hex','')}")


if __name__ == "__main__":
    main()
