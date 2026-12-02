# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Objective comparison of a render against the target. No LLM involved.

    uv run score.py <project>/.dream-loop <capture-dir> [--label r03] [--prev <report.json>] [--focus <element>]
                    [--pack <element,...|worst:N>]

<capture-dir> comes from capture.mjs: beauty.png (required), ids.png + depth.bin + meta.json (optional, from the
scene runtime). Writes <project>/.dream-loop/scores/<label>/ with report.md (read this), report.json, compare.jpg,
heat.png and optional packs/<element>/ focus packs for subagents. Appends a line to .dream-loop/ledger.jsonl.

Headline `match`: 100 = the target, 0 = a blank image filled with the target's mean colour (unrelated pictures land
near or below 0). Per-pixel error is a weighted sum of:
  coarse    (35%) color/lighting/layout: CIELAB dE of 16px-blurred images
  structure (30%) shapes/edges: 1 - SSIM of mid-scale luminance
  detail    (20%) amount of texture at 1-8px scales: |log2 band-energy ratio| (tolerant to texture phase)
  pixel     (15%) CIELAB dE at ~2px
measured after each region slides up to 16 px to its best local alignment (slide.py): a rebuild is never registered
to the pixel, so small misplacement costs a little (a placement penalty) instead of as much as wrong content.
Calibration: target shifted 4 px ~96, warped 12 px ~90, an identical-looking image-model redraw ~73, a redraw with
the same layout and different details ~55, a heavy redraw ~40, a different picture of the same genre ~20.
Every point lost is attributed to an element (target masks) and a tile, so "points available" says exactly where
the remaining error lives.
"""
import argparse, json, math, os, sys, time
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import imgmath as im  # noqa: E402
import views as V  # noqa: E402
import slide as SL  # noqa: E402
METRIC = 2          # score version (v1: no slide tolerance, no blank normalization)
FLOOR = 0.15        # minimum mean blank error per pixel when normalizing an element (flat-coloured regions)

W_COARSE, W_STRUCT, W_DETAIL, W_PIXEL = 0.35, 0.30, 0.20, 0.15
UNLIT_FLAG = 0.5    # share of an element's brightness that may survive with all lights off (lit windows, lamps, emissive trim)
TAU_COARSE, TAU_DETAIL, TAU_PIXEL = 12.0, 0.7, 25.0
TILE_COLS, TILE_ROWS = 16, 9


def load_rgb(path, size=None):
    img = Image.open(path).convert("RGB")
    if size and img.size != size:
        img = img.resize(size, Image.LANCZOS)
    return np.asarray(img).astype(np.float32) / 255


def font(sz):
    try:
        return ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", sz)
    except Exception:
        return ImageFont.load_default()


# ----------------------------------------------------------------------------------------------- core maps
def error_maps(T, R):
    Tl, Rl = im.srgb_to_lab(T), im.srgb_to_lab(R)
    Tc, Rc = im.blur(Tl, 8), im.blur(Rl, 8)
    dE_c = np.linalg.norm(Tc - Rc, axis=-1)
    ssim = im.ssim_map(im.blur(Tl[..., 0], 2), im.blur(Rl[..., 0], 2), sigma=6)
    bT = im.band_energy(Tl[..., 0], 3)
    bR = im.band_energy(Rl[..., 0], 3)
    eps = 0.6
    ratios = [np.log2((r + eps) / (t + eps)) for r, t in zip(bR, bT)]
    det = np.mean([np.abs(r) for r in ratios], 0)
    dE_p = np.linalg.norm(Tl - Rl, axis=-1)
    v = SL.v2_maps(T, R)
    # e: per-pixel error normalized so that match = 100*(1 - mean(e)); raw/flat: un-normalized error of the render and
    # of the blank image (per-element normalization); e_*/f_*: components of the render and the blank image.
    return dict(Tl=Tl, Rl=Rl, Tc=Tc, Rc=Rc, dE_c=dE_c, ssim=ssim, ratios=ratios, det=det, dE_p=dE_p,
                e=v["e"], raw=v["raw"], flat=v["flat"], slide=v["slide"], place=v["place"],
                e_c=v["c_coarse"], e_s=v["c_structure"], e_d=v["c_detail"], e_p=v["c_pixel"],
                f_c=v["f_coarse"], f_s=v["f_structure"], f_d=v["f_detail"], f_p=v["f_pixel"],
                Ty=im.luminance(T), Ry=im.luminance(R))


def subscores(M, mask=None):
    sel = (lambda a: a[mask]) if mask is not None else (lambda a: a.ravel())
    raw = sel(M["raw"])
    if raw.size == 0:
        return None
    def norm(e, f):  # 100 = target, 0 = blank image, within this region
        return round(100 * (1 - float(e.sum()) / max(float(f.sum()), FLOOR * e.size)), 2)
    return {
        "score": norm(raw, sel(M["flat"])) if mask is not None else round(100 * (1 - float(sel(M["e"]).mean())), 2),
        "coarse": norm(sel(M["e_c"]), sel(M["f_c"])),
        "structure": norm(sel(M["e_s"]), sel(M["f_s"])),
        "detail": norm(sel(M["e_d"]), sel(M["f_d"])),
        "pixel": norm(sel(M["e_p"]), sel(M["f_p"])),
        "slide_px": round(float(sel(M["slide"]).mean()), 1),
        "dE_coarse": round(float(sel(M["dE_c"]).mean()), 2),
        "ssim": round(float(sel(M["ssim"]).mean()), 3),
        "dE_pixel": round(float(sel(M["dE_p"]).mean()), 2),
    }


# --------------------------------------------------------------------------------------- directions (words)
def hue_words(da, db):
    w = []
    if db < -2: w.append(f"too blue (b* {db:+.1f})")
    if db > 2: w.append(f"too yellow (b* {db:+.1f})")
    if da < -2: w.append(f"too green (a* {da:+.1f})")
    if da > 2: w.append(f"too magenta/red (a* {da:+.1f})")
    return w


def tone_stats(M, mask):
    Ty, Ry = M["Ty"][mask], M["Ry"][mask]
    TL, RL = M["Tc"][..., 0][mask], M["Rc"][..., 0][mask]
    ev = math.log2((float(np.mean(Ry)) + 1e-4) / (float(np.mean(Ty)) + 1e-4))
    da = float(np.mean(M["Rc"][..., 1][mask] - M["Tc"][..., 1][mask]))
    db = float(np.mean(M["Rc"][..., 2][mask] - M["Tc"][..., 2][mask]))
    Tch = np.hypot(M["Tl"][..., 1][mask], M["Tl"][..., 2][mask]).mean()
    Rch = np.hypot(M["Rl"][..., 1][mask], M["Rl"][..., 2][mask]).mean()
    tl, rl = M["Tl"][..., 0][mask], M["Rl"][..., 0][mask]
    t_con = float(np.percentile(tl, 95) - np.percentile(tl, 5)) if tl.size > 20 else 0
    r_con = float(np.percentile(rl, 95) - np.percentile(rl, 5)) if rl.size > 20 else 0
    det = [float(np.mean(r[mask])) for r in M["ratios"]]
    return {"ev": round(ev, 2), "dL": round(float(np.mean(RL - TL)), 1), "da": round(da, 1), "db": round(db, 1),
            "chroma_ratio": round(float((Rch + 1) / (Tch + 1)), 2),
            "contrast_ratio": round((r_con + 1) / (t_con + 1), 2),
            "detail_oct": [round(d, 2) for d in det]}


def tone_words(t):
    w = []
    if abs(t["ev"]) >= 0.15:
        w.append(f"{'too bright' if t['ev'] > 0 else 'too dark'} by {abs(t['ev']):.2f} EV (scale luminance x{2 ** -t['ev']:.2f})")
    w += hue_words(t["da"], t["db"])
    if t["chroma_ratio"] < 0.85: w.append(f"undersaturated (chroma x{t['chroma_ratio']:.2f})")
    if t["chroma_ratio"] > 1.18: w.append(f"oversaturated (chroma x{t['chroma_ratio']:.2f})")
    if t["contrast_ratio"] < 0.8: w.append(f"flat (contrast x{t['contrast_ratio']:.2f})")
    if t["contrast_ratio"] > 1.25: w.append(f"too contrasty (contrast x{t['contrast_ratio']:.2f})")
    names = ["fine 1-2px", "small 2-4px", "medium 4-8px"]
    for n, d in zip(names, t["detail_oct"]):
        if d <= -0.5: w.append(f"lacks {n} detail ({d:+.1f} oct = x{2 ** d:.2f} energy; add texture/geometry/normal detail)")
        if d >= 0.5: w.append(f"too busy at {n} ({d:+.1f} oct = x{2 ** d:.2f}; smooth/simplify)")
    return w


# --------------------------------------------------------------------------------- displacement (no IDs needed)
def block_match(T, R, cols=TILE_COLS, rows=TILE_ROWS, f=4, search=10):
    """Per tile: where does the target's structure sit in the render? Returns move (dx,dy) in full-res px that the
    RENDER content must move to align, plus confidence. Gradient-magnitude NCC at 1/f scale."""
    gT = im.grad_mag(im.blur(im.downsample(im.srgb_to_lab(T)[..., 0], f), 1.0))
    gR = im.grad_mag(im.blur(im.downsample(im.srgb_to_lab(R)[..., 0], f), 1.0))
    h, w = gT.shape
    th, tw = h // rows, w // cols
    gT = gT[: th * rows, : tw * cols]
    P = search
    gRp = np.pad(gR, P, mode="edge")
    tiles = lambda a: a.reshape(rows, th, cols, tw).transpose(0, 2, 1, 3).reshape(rows, cols, -1)
    tT = tiles(gT)
    tT = tT - tT.mean(-1, keepdims=True)
    nT = np.sqrt((tT ** 2).sum(-1)) + 1e-6
    best = np.full((rows, cols), -2.0)
    bx = np.zeros((rows, cols)); by = np.zeros((rows, cols))
    allv = []
    for dy in range(-P, P + 1):
        for dx in range(-P, P + 1):
            win = gRp[P + dy: P + dy + th * rows, P + dx: P + dx + tw * cols]
            tR = tiles(win)
            tR = tR - tR.mean(-1, keepdims=True)
            ncc = (tT * tR).sum(-1) / (nT * (np.sqrt((tR ** 2).sum(-1)) + 1e-6))
            allv.append(ncc)
            upd = ncc > best
            best[upd] = ncc[upd]; bx[upd] = dx; by[upd] = dy
    allv = np.stack(allv)
    margin = best - np.median(allv, 0)
    texture = tiles(gT).std(-1)
    conf = (best > 0.35) & (margin > 0.15) & (texture > np.percentile(texture, 25)) \
        & (np.abs(bx) < P) & (np.abs(by) < P)
    # render content at p+shift corresponds to target content at p -> render must move by -shift
    return -bx * f, -by * f, best, conf


def fit_similarity(mx, my, conf, W, H):
    rows, cols = mx.shape
    ys, xs = np.nonzero(conf)
    if len(xs) < 6:
        return None
    cx = (xs + 0.5) * W / cols - W / 2
    cy = (ys + 0.5) * H / rows - H / 2
    u, v = mx[ys, xs], my[ys, xs]
    # model: u = tx + s*cx, v = ty + s*cy  (s = scale-1). IRLS with Huber-ish weights.
    wts = np.ones(len(xs))
    for _ in range(5):
        A = np.zeros((2 * len(xs), 3)); b = np.zeros(2 * len(xs))
        A[0::2, 0] = 1; A[0::2, 2] = cx; b[0::2] = u
        A[1::2, 1] = 1; A[1::2, 2] = cy; b[1::2] = v
        ww = np.repeat(wts, 2)
        sol, *_ = np.linalg.lstsq(A * ww[:, None], b * ww, rcond=None)
        res = np.hypot(u - (sol[0] + sol[2] * cx), v - (sol[1] + sol[2] * cy))
        wts = 1 / np.maximum(1, res / 8)
    inl = res < 16
    return {"tx": float(sol[0]), "ty": float(sol[1]), "scale": float(1 + sol[2]), "tiles": int(len(xs)),
            "inliers": int(inl.sum()), "residual_px": float(np.median(res))}


# ----------------------------------------------------------------------------------------- ID / depth passes
def decode_ids(path, size):
    a = np.asarray(Image.open(path).convert("RGB").resize(size, Image.NEAREST)).astype(np.int32)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    ok = (b > 200) & (g == (r ^ 0x5A))
    return np.where(ok, r, 0).astype(np.uint8)


def placement(tmask, rmask):
    if rmask.sum() < 20:
        return {"present": False}
    inter = (tmask & rmask).sum(); union = (tmask | rmask).sum()
    ty, tx = np.nonzero(tmask); ry, rx = np.nonzero(rmask)
    tb = [tx.min(), ty.min(), tx.max() + 1, ty.max() + 1]
    rb = [rx.min(), ry.min(), rx.max() + 1, ry.max() + 1]
    return {"present": True, "iou": round(float(inter / max(union, 1)), 3),
            "move_px": [round(float(tx.mean() - rx.mean()), 1), round(float(ty.mean() - ry.mean()), 1)],
            "size_ratio": round(float(math.sqrt(tmask.sum() / max(rmask.sum(), 1))), 3),
            "edges_move_px": {"left": int(tb[0] - rb[0]), "top": int(tb[1] - rb[1]), "right": int(tb[2] - rb[2]),
                              "bottom": int(tb[3] - rb[3])},
            "render_bbox": [int(v) for v in rb], "target_bbox": [int(v) for v in tb],
            "spill_pct": round(float((rmask & ~tmask).sum() / max(rmask.sum(), 1) * 100), 1),
            "missing_pct": round(float((tmask & ~rmask).sum() / max(tmask.sum(), 1) * 100), 1)}


def placement_words(p):
    if not p.get("present"):
        return ["NOT RENDERED (no pixels with this element's id)"]
    w = [f"IoU {p['iou']:.2f}"]
    mx, my = p["move_px"]
    if abs(mx) >= 3 or abs(my) >= 3:
        w.append(f"move {'right' if mx > 0 else 'left'} {abs(mx):.0f}px, {'down' if my > 0 else 'up'} {abs(my):.0f}px")
    if abs(p["size_ratio"] - 1) > 0.04:
        w.append(f"scale x{p['size_ratio']:.2f}")
    e = p["edges_move_px"]
    big = {k: v for k, v in e.items() if abs(v) >= 6}
    if big:
        w.append("edges " + ", ".join(f"{k} {v:+d}px" for k, v in big.items()))
    if p["spill_pct"] > 15: w.append(f"{p['spill_pct']:.0f}% of render pixels fall outside target silhouette")
    if p["missing_pct"] > 15: w.append(f"{p['missing_pct']:.0f}% of target silhouette not covered")
    return w


# ------------------------------------------------------------------------------------------------ outputs
def heat_rgb(e):
    x = np.clip(e / 1.0, 0, 1)
    r = np.clip(1.5 * x, 0, 1); g = np.clip(1.5 * x - 0.5, 0, 1); b = np.clip(0.6 - x, 0, 0.6) * 0.6
    return (np.stack([r, g, b], -1) * 255).astype(np.uint8)


def compare_image(T, R, e, labels, regions, top_ids, path, title):
    H, W = e.shape
    s = 0.5
    w, h = int(W * s), int(H * s)
    tgt = Image.fromarray((T * 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
    ren = Image.fromarray((R * 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
    heat = Image.fromarray(heat_rgb(e)).resize((w, h), Image.BILINEAR)
    blend = Image.blend(ren.convert("RGB"), heat, 0.55)
    # outline top elements on the blend
    from scipy import ndimage as ndi
    d = ImageDraw.Draw(blend)
    lab_small = np.asarray(Image.fromarray(labels).resize((w, h), Image.NEAREST))
    ov = np.asarray(blend).copy()
    for rid in top_ids:
        m = lab_small == rid
        edge = m & ~ndi.binary_erosion(m, iterations=2)
        ov[edge] = (80, 220, 255)
    blend = Image.fromarray(ov); d = ImageDraw.Draw(blend)
    for r in regions:
        if r["index"] in top_ids and r.get("centroid_px"):
            x, y = r["centroid_px"]
            d.text((x * s, y * s), r["id"], fill="white", font=font(13), stroke_width=2, stroke_fill="black", anchor="mm")
    diff = np.abs(T - R).mean(-1)
    diffi = Image.fromarray((np.clip(diff * 3, 0, 1) * 255).astype(np.uint8)).resize((w, h)).convert("RGB")
    canvas = Image.new("RGB", (w * 2, h * 2 + 28), (12, 12, 12))
    canvas.paste(tgt, (0, 28)); canvas.paste(ren, (w, 28)); canvas.paste(blend, (0, h + 28)); canvas.paste(diffi, (w, h + 28))
    dd = ImageDraw.Draw(canvas)
    dd.text((8, 6), title, fill="white", font=font(16))
    for (x, y, t) in [(6, 32, "TARGET"), (w + 6, 32, "RENDER"), (6, h + 32, "ERROR HEAT (top elements outlined)"), (w + 6, h + 32, "|DIFF| x3")]:
        dd.text((x, y), t, fill="white", font=font(13), stroke_width=2, stroke_fill="black")
    canvas.save(path, quality=88)


def make_pack(dl_out, rid, reg, T, R, M, labels, idlab):
    """Focus pack for one element: crops, zoomed side-by-side, sub-tile scores (for recursion)."""
    H, W = labels.shape
    tm = labels == reg["index"]
    if not tm.any():
        return None
    x0, y0, x1, y1 = reg["bbox"]
    pw, ph = max(48, int((x1 - x0) * 0.15)), max(48, int((y1 - y0) * 0.15))
    X0, Y0, X1, Y1 = max(0, x0 - pw), max(0, y0 - ph), min(W, x1 + pw), min(H, y1 + ph)
    pdir = os.path.join(dl_out, "packs", rid)
    os.makedirs(pdir, exist_ok=True)
    crop = lambda a: a[Y0:Y1, X0:X1]
    tI = Image.fromarray((crop(T) * 255).astype(np.uint8)); rI = Image.fromarray((crop(R) * 255).astype(np.uint8))
    hI = Image.fromarray(heat_rgb(crop(M["e"])))
    # mask outline on the heat crop
    from scipy import ndimage as ndi
    mm = crop(tm)
    edge = mm & ~ndi.binary_erosion(mm, iterations=2)
    ha = np.asarray(hI).copy(); ha[edge] = (80, 220, 255); hI = Image.fromarray(ha)
    tI.save(os.path.join(pdir, "target.png")); rI.save(os.path.join(pdir, "render.png")); hI.save(os.path.join(pdir, "heat.png"))
    cw, ch = tI.size
    zoom = max(1.0, min(3.0, 600 / max(ch, 1), 1800 / (3 * cw)))
    zw, zh = int(cw * zoom), int(ch * zoom)
    side = Image.new("RGB", (zw * 3 + 8, zh + 24), (12, 12, 12))
    for i, img in enumerate([tI, rI, hI]):
        side.paste(img.resize((zw, zh), Image.LANCZOS if zoom < 1.5 else Image.NEAREST), (i * (zw + 4), 24))
    dd = ImageDraw.Draw(side)
    for i, t in enumerate(["TARGET", "RENDER", "ERROR (element outlined)"]):
        dd.text((i * (zw + 4) + 6, 4), t, fill="white", font=font(14))
    side.save(os.path.join(pdir, "side.jpg"), quality=90)
    # sub-tiles: split the element's bbox into a grid; score each piece that overlaps the element
    bw, bh = x1 - x0, y1 - y0
    n = max(2, min(6, int(round(math.sqrt(bw * bh / (110 * 110))))))
    gx = max(1, round(n * math.sqrt(bw / max(bh, 1)))); gy = max(1, round(n * math.sqrt(bh / max(bw, 1))))
    subs = []
    for j in range(gy):
        for i in range(gx):
            sx0, sx1 = x0 + bw * i // gx, x0 + bw * (i + 1) // gx
            sy0, sy1 = y0 + bh * j // gy, y0 + bh * (j + 1) // gy
            m = np.zeros_like(tm); m[sy0:sy1, sx0:sx1] = True; m &= tm
            if m.sum() < 64:
                continue
            sc = subscores(M, m); ts = tone_stats(M, m)
            pts = float(M["e"][m].sum()) / M["e"].size * 100
            subs.append({"tile": f"r{j}c{i}", "box": [int(sx0), int(sy0), int(sx1), int(sy1)], "score": sc["score"],
                         "points_available": round(pts, 3), "sub": sc, "issues": tone_words(ts)})
    subs.sort(key=lambda s: -s["points_available"])
    json.dump({"element": rid, "crop_box": [X0, Y0, X1, Y1], "subtiles": subs}, open(os.path.join(pdir, "pack.json"), "w"), indent=1)
    return pdir, (X0, Y0, X1, Y1), subs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dl")
    ap.add_argument("capture", help="capture dir with beauty.png (+ ids.png, depth.bin, meta.json) or a PNG path")
    ap.add_argument("--label", default=None)
    ap.add_argument("--prev", default=None, help="previous report.json for deltas and accept/reject")
    ap.add_argument("--focus", default=None, help="element id(s), comma-separated, this change targeted (ratchet verdict)")
    ap.add_argument("--pack", default=None, help="comma list of element ids, or worst:N")
    ap.add_argument("--out", default=None)
    ap.add_argument("--no-ledger", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    dl = os.path.abspath(a.dl)
    cap = a.capture
    beauty = cap if cap.endswith(".png") else os.path.join(cap, "beauty.png")
    capdir = os.path.dirname(beauty)
    T = load_rgb(os.path.join(dl, "target.png"))
    H, W = T.shape[:2]
    R = load_rgb(beauty, (W, H))
    regions_doc = json.load(open(os.path.join(dl, "target", "regions.json")))
    regions = regions_doc["elements"]
    labels = np.asarray(Image.open(os.path.join(dl, "target", "labels.png")))
    label = a.label or time.strftime("%Y%m%d-%H%M%S")
    out = a.out or os.path.join(dl, "scores", label)
    os.makedirs(out, exist_ok=True)
    meta = {}
    if os.path.exists(os.path.join(capdir, "meta.json")):
        meta = json.load(open(os.path.join(capdir, "meta.json")))
    idlab = decode_ids(os.path.join(capdir, "ids.png"), (W, H)) if os.path.exists(os.path.join(capdir, "ids.png")) else None

    global TILE_ROWS
    TILE_ROWS = max(4, round(TILE_COLS * H / W))  # ~square tiles for any aspect ratio
    M = error_maps(T, R)
    glob = subscores(M)
    hud = np.zeros((H, W), bool)
    for r in regions:
        if r.get("kind") == "ui":
            hud |= labels == r["index"]
    scene_mask = ~hud
    gtone = tone_stats(M, scene_mask)

    # camera / layout from block matching
    mx, my, ncc, conf = block_match(T, R, cols=TILE_COLS, rows=TILE_ROWS)
    sim = fit_similarity(mx, my, conf, W, H)
    cam_t = regions_doc.get("camera", {})
    fovx_t, fovy_t = cam_t.get("fov_x_deg"), cam_t.get("fov_y_deg")
    cam_words = []
    if sim and sim["inliers"] >= 6:
        fov_y_cur = (meta.get("camera") or {}).get("fov_y_deg") or fovy_t
        fpx = (H / 2) / math.tan(math.radians(fov_y_cur) / 2) if fov_y_cur else None
        if fpx:
            yaw = math.degrees(math.atan(sim["tx"] / fpx)); pitch = math.degrees(math.atan(sim["ty"] / fpx))
            sim["yaw_deg_left"] = round(yaw, 2); sim["pitch_deg_up"] = round(pitch, 2)
            new_fov = math.degrees(2 * math.atan(math.tan(math.radians(fov_y_cur) / 2) / sim["scale"]))
            sim["fov_y_now"] = round(fov_y_cur, 2); sim["fov_y_suggested"] = round(new_fov, 2)
            if abs(sim["tx"]) > 2: cam_words.append(f"rotate camera {'LEFT' if yaw > 0 else 'RIGHT'} {abs(yaw):.2f} deg (content must move {sim['tx']:+.0f}px in x)")
            if abs(sim["ty"]) > 2: cam_words.append(f"pitch camera {'UP' if pitch > 0 else 'DOWN'} {abs(pitch):.2f} deg (content must move {sim['ty']:+.0f}px in y)")
            if abs(sim["scale"] - 1) > 0.01: cam_words.append(f"vertical FOV {fov_y_cur:.1f} -> {new_fov:.1f} deg (content scale x{sim['scale']:.3f})")
        cam_words.append(f"[{sim['inliers']}/{sim['tiles']} confident tiles agree, median residual {sim['residual_px']:.0f}px: "
                         f"{'trust it' if sim['inliers'] >= 15 and sim['residual_px'] < 10 else 'weak - layout differs locally; use per-element moves'}]")
    else:
        cam_words.append("not enough matching structure to estimate a camera correction (render too different); use element placement")

    # per element
    tot = M["e"].size
    rows = []
    for r in regions:
        m = labels == r["index"]
        if not m.any():
            continue
        sc = subscores(M, m)
        ts = tone_stats(M, m)
        pts = float(M["e"][m].sum()) / tot * 100
        rec = {"id": r["id"], "index": r["index"], "parent": r.get("parent"), "area_pct": r["area_pct"], **sc,
               "points_available": round(pts, 3), "tone": ts, "issues": tone_words(ts)}
        # local displacement from block matching tiles mostly covered by this element
        cy = np.clip(((np.arange(TILE_ROWS) + 0.5) * H / TILE_ROWS).astype(int), 0, H - 1)
        cx = np.clip(((np.arange(TILE_COLS) + 0.5) * W / TILE_COLS).astype(int), 0, W - 1)
        tl = labels[np.ix_(cy, cx)] == r["index"]
        sel = tl & conf
        if sel.sum() >= 1:
            rec["content_move_px"] = [round(float(np.median(mx[sel])), 0), round(float(np.median(my[sel])), 0)]
        if idlab is not None and r.get("kind") != "ui":  # UI overlays have no ID pass; judged by pixels only
            rec["placement"] = placement(m, idlab == r["index"])
            rec["issues"] = placement_words(rec["placement"]) + rec["issues"]
        elif "content_move_px" in rec and max(map(abs, rec["content_move_px"])) >= 6:
            dx, dy = rec["content_move_px"]
            rec["issues"].insert(0, f"content appears offset: move {dx:+.0f}px x, {dy:+.0f}px y (block-match, {int(sel.sum())} tiles)")
        rec["kind"] = r.get("kind", "scene")
        rows.append(rec)
    rows.sort(key=lambda x: -x["points_available"])

    # tiles
    th, tw = H / TILE_ROWS, W / TILE_COLS
    tiles = []
    for j in range(TILE_ROWS):
        for i in range(TILE_COLS):
            ys, xs = slice(int(j * th), int((j + 1) * th)), slice(int(i * tw), int((i + 1) * tw))
            e = M["e"][ys, xs]
            lab = labels[ys, xs]
            vals, cnts = np.unique(lab, return_counts=True)
            dom = int(vals[np.argmax(cnts)])
            comp = {"coarse": float((W_COARSE * M["e_c"][ys, xs]).mean()), "structure": float((W_STRUCT * M["e_s"][ys, xs]).mean()),
                    "detail": float((W_DETAIL * M["e_d"][ys, xs]).mean()), "pixel": float((W_PIXEL * M["e_p"][ys, xs]).mean())}
            tiles.append({"tile": f"r{j}c{i}", "box": [int(i * tw), int(j * th), int((i + 1) * tw), int((j + 1) * th)],
                          "score": round(100 * (1 - float(e.mean())), 1), "main_error": max(comp, key=comp.get),
                          "element": next((r["id"] for r in regions if r["index"] == dom), "unassigned"),
                          "move_px": [int(mx[j, i]), int(my[j, i])] if conf[j, i] else None})
    tiles_sorted = sorted(tiles, key=lambda t: t["score"])

    # previous / verdict
    prev = json.load(open(a.prev)) if a.prev else None
    if prev and prev.get("metric") != METRIC:
        # scored with an older metric: rescore its capture so the comparison is like for like
        pcap = prev.get("capture")
        if pcap and os.path.exists(os.path.join(pcap, "beauty.png")):
            Mq = error_maps(T, load_rgb(os.path.join(pcap, "beauty.png"), (W, H)))
            prev["global"] = subscores(Mq)
            for x in prev["elements"]:
                r = next((q for q in regions if q["id"] == x["id"]), None)
                if r is not None and (labels == r["index"]).any():
                    x.update(subscores(Mq, labels == r["index"]))
            prev["metric"] = METRIC
        else:
            print("WARNING: --prev was scored with an older metric and its capture is gone; deltas are not comparable")
    verdict = None
    if prev:
        dm = glob["score"] - prev["global"]["score"]
        if a.focus:
            # Group-aware ratchet. focus_delta = area-weighted change of the focus elements' scores. The "no harm"
            # guard is measured only where this change could act (focus masks in target, prev and current ID
            # passes, dilated), so parallel workers' changes elsewhere don't cause false rejections.
            fids = a.focus.split(",")
            pm_ = {x["id"]: x for x in prev["elements"]}; cm_ = {x["id"]: x for x in rows}
            num = den = 0.0
            for fid in fids:
                if fid in pm_ and fid in cm_:
                    w_ = max(cm_[fid]["area_pct"], 0.01); num += w_ * (cm_[fid]["score"] - pm_[fid]["score"]); den += w_
            df = num / den if den else 0.0
            from scipy import ndimage as ndi
            fidx = [r["index"] for r in regions if r["id"] in fids]
            region = np.isin(labels, fidx)
            if idlab is not None:
                region |= np.isin(idlab, fidx)
            pcap = prev.get("capture")
            local = None
            if pcap and os.path.exists(os.path.join(pcap, "beauty.png")):
                if os.path.exists(os.path.join(pcap, "ids.png")):
                    region |= np.isin(decode_ids(os.path.join(pcap, "ids.png"), (W, H)), fidx)
                region = ndi.binary_dilation(region, iterations=24)
                Mp = error_maps(T, load_rgb(os.path.join(pcap, "beauty.png"), (W, H)))
                local = float((Mp["e"][region].sum() - M["e"][region].sum()) / M["e"].size * 100)
            guard = local if local is not None else dm
            ok = df >= 0.25 and guard >= -0.15
            verdict = {"accept": bool(ok), "focus": a.focus, "focus_delta": round(df, 2), "match_delta": round(dm, 2),
                       "local_delta": None if local is None else round(local, 2),
                       "reason": ("focus improved without hurting its surroundings" if ok else
                                  ("focus did not improve by >=0.25" if df < 0.25 else
                                   "frame got worse around the focus (>0.15 points)"))}
        else:
            ok = dm > 0.05
            verdict = {"accept": bool(ok), "match_delta": round(dm, 2),
                       "reason": "frame match improved" if ok else "frame match did not improve by >0.05"}

    # ---- real-3D checks: depth agreement + novel views (needs depth.bin / views from capture.mjs)
    geo = {}
    rdepth = V.load_depth(capdir, W, H)
    if rdepth is not None and os.path.exists(os.path.join(dl, "target", "depth.npy")):
        tdepth = np.load(os.path.join(dl, "target", "depth.npy"))
        sc_ = V.depth_scale(rdepth, tdepth, (~hud) & (labels > 0))
        if sc_:
            geo["scale"] = round(sc_, 4)
            geo["depth"] = V.element_depths(rdepth, tdepth, sc_, labels, regions, idlab)
            geo["views"] = V.novel_view_checks(capdir, T, labels, tdepth, sc_, regions, error_maps, subscores, rows, glob, W, H, rdepth, idlab)
            vd = {e["id"] for v in geo["views"] for e in v["elements"] if e["view_dependent"]}
            for rec in rows:
                dpt = geo["depth"].get(rec["id"])
                if dpt:
                    rec["depth_ratio"], rec["depth_flag"] = dpt["ratio"], dpt["flag"]
                    if dpt["flag"]:
                        rec["issues"].insert(0, f"renders at x{dpt['ratio']:.2f} of the target's measured distance "
                                                f"({'too near: a card/backdrop in front of the camera, or misplaced' if dpt['ratio'] < 1 else 'too far'})")
                if rec["id"] in vd:
                    rec["view_dependent"] = True
                    rec["issues"].insert(0, "VIEW-DEPENDENT: matches only from the target camera; must be real geometry at the right depth")
    # ---- baked lighting: per element, how much brightness survives with every light and fog off
    geo["unlit_fraction"] = {}
    lon, loff = os.path.join(capdir, "lightson.png"), os.path.join(capdir, "lightsoff.png")
    if os.path.exists(lon) and os.path.exists(loff) and idlab is not None:
        Yon = im.luminance(load_rgb(lon, (W, H))); Yoff = im.luminance(load_rgb(loff, (W, H)))
        tdep = np.load(os.path.join(dl, "target", "depth.npy")) if os.path.exists(os.path.join(dl, "target", "depth.npy")) else None
        for rec in rows:
            r = next(x for x in regions if x["id"] == rec["id"])
            if r.get("kind") == "ui":
                continue
            tm = labels == r["index"]
            if tdep is not None and tm.any() and np.isfinite(tdep[tm]).mean() < 0.5:
                continue   # sky-like (no measured surface): skies, suns and light sources may emit
            m = (idlab == r["index"])
            if m.sum() < 200:
                continue
            frac = float(Yoff[m].sum() / max(Yon[m].sum(), 1e-6))
            geo["unlit_fraction"][rec["id"]] = round(frac, 3)
            if frac > UNLIT_FLAG:
                rec["baked_lighting"] = True
                rec["issues"].insert(0, f"BAKED LIGHTING: keeps {frac * 100:.0f}% of its brightness with every light off; "
                                        "its lighting is painted in. Use lit materials with de-lit albedo")
    if verdict and a.focus and verdict["accept"]:
        bad = [r["id"] for r in rows if r["id"] in a.focus.split(",") and (r.get("view_dependent") or r.get("baked_lighting"))]
        if bad:
            verdict.update({"accept": False, "reason": f"{', '.join(bad)} fails the real-3D checks (view-dependent or baked lighting)"})
    report = {"label": label, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "metric": METRIC, "global": glob, "tone": gtone,
              "camera": sim, "camera_words": cam_words, "elements": rows, "worst_tiles": tiles_sorted[:16],
              "verdict": verdict, "meta": meta, "has_ids": idlab is not None, "capture": os.path.abspath(capdir), "geometry": geo}
    json.dump(report, open(os.path.join(out, "report.json"), "w"), indent=1)
    Image.fromarray(heat_rgb(M["e"])).save(os.path.join(out, "heat.png"))
    top_ids = [r["index"] for r in rows[:6]]
    title = f"{label}   match {glob['score']:.2f}" + (f"  ({glob['score'] - prev['global']['score']:+.2f})" if prev else "")
    compare_image(T, R, M["e"], labels, regions, top_ids, os.path.join(out, "compare.jpg"), title)

    # packs
    packs = []
    if a.pack:
        ids = [r["id"] for r in rows[: int(a.pack.split(":")[1])]] if a.pack.startswith("worst:") else a.pack.split(",")
        rmap = {r["id"]: r for r in regions}
        for pid in ids:
            res = make_pack(out, pid, rmap[pid], T, R, M, labels, idlab)
            if res:
                packs.append((pid, res))

    # markdown
    pm = {x["id"]: x for x in prev["elements"]} if prev else {}
    L = []
    if verdict:
        L.append(f"**VERDICT: {'ACCEPT' if verdict['accept'] else 'REJECT'}** - {verdict['reason']} "
                 f"(frame {verdict['match_delta']:+.2f}" + (f", around focus {verdict['local_delta']:+.2f}" if verdict.get('local_delta') is not None else "")
                 + (f", {verdict['focus']} {verdict['focus_delta']:+.2f}" if a.focus else "") + ")\n")
    g = glob
    L.append(f"# score {label}: match {g['score']:.2f}" + (f" ({g['score'] - prev['global']['score']:+.2f})" if prev else ""))
    L.append(f"coarse {g['coarse']:.1f} (dE16 {g['dE_coarse']:.1f}) | structure {g['structure']:.1f} (ssim {g['ssim']:.2f}) | "
             f"detail {g['detail']:.1f} | pixel {g['pixel']:.1f} (dE {g['dE_pixel']:.1f})")
    L.append("\n## Whole frame")
    L.append("- tone (excl. UI): " + ("; ".join(tone_words(gtone)) or "within tolerance"))
    L.append("- camera: " + "; ".join(cam_words))
    if geo.get("views"):
        L.append(f"\n## Real-3D checks (depth scale x{geo['scale']:.3f} vs target metres)")
        for v in geo["views"]:
            flagged = [e for e in v["elements"] if e["view_dependent"]]
            L.append(f"- {v['view']}: frame {v['frame_view_score']:.1f} from the moved camera (drop {v['frame_drop']:+.1f}), judged: {', '.join(e['id'] for e in v['elements']) or 'none'}; "
                     + ("VIEW-DEPENDENT: " + ", ".join(f"{e['id']} (moves {e['motion_err_px']}px off where static geometry would, parallax {e['parallax_px']}px)" for e in flagged) if flagged else "no element view-dependent"))
        wrong = [f"{k} x{d['ratio']:.2f}" for k, d in geo["depth"].items() if d["flag"]]
        L.append("- depth: " + (", ".join(wrong) + " (render/target distance)" if wrong else "all elements within x0.66-1.5 of measured depth"))
        baked = [f"{k} {v * 100:.0f}%" for k, v in geo.get("unlit_fraction", {}).items() if v > UNLIT_FLAG]
        L.append("- lighting: " + ("BAKED (brightness kept with all lights off): " + ", ".join(baked) if baked else "all surfaces lit by scene lights"))
    L.append("\n## Elements, most points available first")
    L.append("Points available = how much `match` rises if this element became perfect. Work top-down. "
             "Scores: 100 = target, 0 = blank. slide = how far (px) its regions sit from their best alignment.\n")
    L.append("| element | area% | score | Δ | pts avail | coarse/struct/detail | slide | issues |")
    L.append("|---|---:|---:|---:|---:|---|---:|---|")
    for r in rows:
        d = f"{r['score'] - pm[r['id']]['score']:+.1f}" if r["id"] in pm else ""
        L.append(f"| {r['id']} | {r['area_pct']:.1f} | {r['score']:.1f} | {d} | {r['points_available']:.2f} | "
                 f"{r['coarse']:.0f}/{r['structure']:.0f}/{r['detail']:.0f} | {r.get('slide_px', 0):.0f}px | {'; '.join(r['issues'][:5]) or 'ok'} |")
    L.append(f"\n## Worst tiles ({TILE_COLS}x{TILE_ROWS} grid, ~{W // TILE_COLS}px each)")
    for t in tiles_sorted[:10]:
        L.append(f"- {t['tile']} box {t['box']} score {t['score']:.0f} [{t['element']}] main error: {t['main_error']}"
                 + (f", content move {t['move_px']}" if t["move_px"] else ""))
    if packs:
        L.append("\n## Focus packs")
        for pid, (pdir, box, subs) in packs:
            L.append(f"- {pid}: {os.path.relpath(pdir, os.path.dirname(dl))}/side.jpg (crop {list(box)}); "
                     f"{len(subs)} sub-tiles, worst: " + ", ".join(f"{s['tile']} {s['score']:.0f}" for s in subs[:3]))
    L.append(f"\nimages: {os.path.relpath(out, os.path.dirname(dl))}/compare.jpg  ({time.time() - t0:.1f}s)")
    open(os.path.join(out, "report.md"), "w").write("\n".join(L) + "\n")
    if not a.no_ledger:
        with open(os.path.join(dl, "ledger.jsonl"), "a") as f:
            f.write(json.dumps({"label": label, "time": report["time"], "metric": METRIC, "match": g["score"], "coarse": g["coarse"],
                                "structure": g["structure"], "detail": g["detail"], "pixel": g["pixel"],
                                "focus": a.focus, "verdict": verdict,
                                "view_dependent": [r["id"] for r in rows if r.get("view_dependent")],
                                "baked_lighting": [r["id"] for r in rows if r.get("baked_lighting")],
                                "elements": {r["id"]: r["score"] for r in rows}}) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
