"""Real-3D checks for score.py: depth agreement and novel-view consistency.

A build may only match the target by being the target scene: real geometry at the right depth, lit by real lights.
Anything that only works from the target camera (a picture of the target warped onto cards or backdrops in front of
the camera, wrong-depth stand-ins) is caught here:

1. Depth: the runtime's depth pass is compared with the target's measured depth (MoGe), after one global scale.
   Elements rendering much nearer or farther than the target says are flagged.
2. Novel views: capture.mjs also renders two moved cameras. The target is reprojected into each moved camera using
   its measured depth, and the render is scored against that. Real geometry keeps its score; view-dependent fakes
   collapse. Elements whose score drops far more than the frame's are flagged VIEW-DEPENDENT.
"""
import json, math, os
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

VIEW_DROP_FLAG = 12.0     # element score drop (points) beyond the frame's own drop that marks it view-dependent
MOTION_FLAG = 0.35        # tracked patches land > this x parallax (and > 3 px) from where static geometry would put them
DEPTH_FLAG = 0.6          # |log2(render/target depth)| beyond this flags an element (x0.66 .. x1.5)


def load_depth(capdir, W, H):
    p = os.path.join(capdir, "depth.bin")
    if not os.path.exists(p):
        return None
    meta = {}
    mp = os.path.join(capdir, "meta.json")
    if os.path.exists(mp):
        meta = json.load(open(mp))
    dims = meta.get("depth") or {}
    w, h = dims.get("w", W), dims.get("h", H)
    d = np.fromfile(p, np.float32)
    if d.size != w * h:
        return None
    d = d.reshape(h, w)
    if (w, h) != (W, H):
        d = np.asarray(Image.fromarray(d, mode="F").resize((W, H), Image.NEAREST))
    return d


def depth_scale(rd, td, mask):
    m = mask & np.isfinite(td) & (rd > 0) & (rd < 1e7)
    if m.sum() < 500:
        return None
    lim = np.percentile(td[m], 90)
    m &= td <= lim
    return float(np.exp(np.median(np.log(rd[m] / td[m]))))


def element_depths(rd, td, s, labels, regions, idlab=None):
    """Median render/target depth ratio per element, over pixels where the element is in the target mask, drawn in
    the render (ID pass) and has measured target depth. Elements that are mostly depthless in the target (sky) skip."""
    out = {}
    for r in regions:
        if r.get("kind") == "ui":
            continue
        tm = labels == r["index"]
        fin = np.isfinite(td)
        if tm.sum() == 0 or (tm & fin).sum() < 0.5 * tm.sum():
            continue
        m = tm & fin & (rd > 0) & (rd < 1e7)
        if idlab is not None:
            m &= idlab == r["index"]
        if m.sum() < 80:
            continue
        ratio = float(np.exp(np.median(np.log(rd[m] / (s * td[m])))))
        out[r["id"]] = {"ratio": round(ratio, 3), "flag": abs(math.log2(ratio)) > DEPTH_FLAG}
    return out


def _rot(q, v):
    x, y, z, w = q
    u = np.array([x, y, z], np.float64)
    t = 2 * np.cross(u, v)
    return v + w * t + np.cross(u, t)


def reproject(T, labels, td, s, cam0, cam1, W, H):
    """Warp the target (and its labels) into camera 1 using its measured depth seen from camera 0. Returns warped
    image, warped labels, valid mask. Sky (no depth) reprojects by rotation only."""
    tY0 = math.tan(math.radians(cam0["fov_y_deg"]) / 2); tX0 = tY0 * cam0["aspect"]
    tY1 = math.tan(math.radians(cam1["fov_y_deg"]) / 2); tX1 = tY1 * cam1["aspect"]
    u = (np.arange(W) + 0.5) / W * 2 - 1
    v = 1 - (np.arange(H) + 0.5) / H * 2
    fin = np.isfinite(td)
    z = np.where(fin, td * s, 1.0)
    P = np.stack([np.broadcast_to(u[None, :] * tX0, (H, W)) * z, np.broadcast_to(v[:, None] * tY0, (H, W)) * z, -z], -1).reshape(-1, 3)
    world = _rot(cam0["quaternion"], P)
    p0, p1 = np.array(cam0["position"]), np.array(cam1["position"])
    finf = fin.reshape(-1)
    world[finf] += p0
    rel = world.copy()
    rel[finf] -= p1
    q1 = cam1["quaternion"]
    Pn = _rot([-q1[0], -q1[1], -q1[2], q1[3]], rel)
    front = Pn[:, 2] < -1e-6
    xn = Pn[:, 0] / np.maximum(-Pn[:, 2], 1e-9) / tX1
    yn = Pn[:, 1] / np.maximum(-Pn[:, 2], 1e-9) / tY1
    px = np.floor((xn + 1) / 2 * W).astype(np.int64)
    py = np.floor((1 - yn) / 2 * H).astype(np.int64)
    dep = np.where(finf, -Pn[:, 2], np.inf)
    ok = front & (px >= -1) & (px < W) & (py >= -1) & (py < H)
    idx = np.nonzero(ok)[0]
    idx = idx[np.argsort(-dep[idx], kind="stable")]  # far first, near last (near wins)
    outI = np.zeros((H, W, 3), np.float32); outL = np.zeros((H, W), np.uint8); written = np.zeros((H, W), bool)
    src = T.reshape(-1, 3); lab = labels.reshape(-1)
    for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):  # 2x2 splat to close forward-warp cracks
        xx, yy = px[idx] + dx, py[idx] + dy
        m = (xx >= 0) & (xx < W) & (yy >= 0) & (yy < H)
        outI[yy[m], xx[m]] = src[idx[m]]; outL[yy[m], xx[m]] = lab[idx[m]]; written[yy[m], xx[m]] = True
    valid = ndi.binary_erosion(written, iterations=3)
    # fill holes from nearest written pixel so blurs don't drag black in; stats use `valid` only
    _, (iy, ix) = ndi.distance_transform_edt(~written, return_indices=True)
    outI = outI[iy, ix]; outL = outL[iy, ix]
    return outI, outL, valid


def novel_view_checks(capdir, T, labels, td, s, regions, error_maps, subscores, base_rows, base_global, W, H, rdepth=None, idlab=None):
    vroot = os.path.join(capdir, "views")
    base_meta = json.load(open(os.path.join(capdir, "meta.json")))
    cam0 = base_meta.get("camera")
    if not (cam0 and os.path.isdir(vroot) and s):
        return []
    ui = np.zeros((H, W), bool)
    for r in regions:
        if r.get("kind") == "ui":
            ui |= labels == r["index"]
    base_by = {r["id"]: r for r in base_rows}
    out = []
    for name in sorted(os.listdir(vroot)):
        vd = os.path.join(vroot, name)
        if not os.path.exists(os.path.join(vd, "beauty.png")):
            continue
        vmeta = json.load(open(os.path.join(vd, "meta.json")))
        cam1 = vmeta["camera"]
        off = vmeta.get("offset") or {}
        step = math.hypot(off.get("dx", 0), off.get("dy", 0))
        fpx = (H / 2) / math.tan(math.radians(cam0["fov_y_deg"]) / 2)
        Tw, Lw, valid = reproject(T, labels, td, s, cam0, cam1, W, H)
        valid &= ~ui
        R = np.asarray(Image.open(os.path.join(vd, "beauty.png")).convert("RGB").resize((W, H))).astype(np.float32) / 255
        # Motion consistency: warp the base ID pass with the render's own depth into this camera. Static 3D geometry
        # lands exactly where the moved view draws it. Cards locked to the camera, billboards faking a view, or
        # view-dependent tricks don't.
        motion = {}
        Rb = np.asarray(Image.open(os.path.join(capdir, "beauty.png")).convert("RGB").resize((W, H))).astype(np.float32) / 255
        if rdepth is not None and idlab is not None:
            for r in regions:
                if r.get("kind") == "ui":
                    continue
                tm = track_motion(Rb, R, idlab, rdepth, cam0, cam1, r["index"], W, H, exclude=ui)
                if tm:
                    motion[r["id"]] = tm
        M = error_maps(Tw, R)
        g = subscores(M, valid)
        frame_drop = base_global["score"] - g["score"]
        els = []
        for r in regions:
            if r.get("kind") == "ui" or r["id"] not in base_by:
                continue
            m = valid & (Lw == r["index"])
            if m.sum() < 300:
                continue
            par = None
            if rdepth is not None:
                em = (idlab == r["index"]) if idlab is not None else (labels == r["index"])
                dd = rdepth[em & (rdepth > 0) & (rdepth < 1e7)]
                if dd.size > 50:
                    par = fpx * step / float(np.median(dd))
            if par is None or par < 3 or par > 80:   # too little parallax to tell, or too much to reproject reliably
                continue
            sc = subscores(M, m)["score"]
            drop = base_by[r["id"]]["score"] - sc
            excess = drop - frame_drop
            tm = motion.get(r["id"])
            me = tm[0] if tm else None
            els.append({"id": r["id"], "parallax_px": round(par, 1), "base": base_by[r["id"]]["score"], "view": round(sc, 2), "drop": round(drop, 2),
                        "excess": round(excess, 2), "motion_err_px": None if me is None else round(me, 1),
                        "tracked": tm[2] if tm else 0,
                        "view_dependent": bool(me is not None and me > max(3.0, MOTION_FLAG * tm[1]))})
        out.append({"view": name, "offset": json.load(open(os.path.join(vd, "meta.json"))).get("offset"),
                    "valid_pct": round(float(valid.mean()) * 100, 1), "frame_view_score": g["score"],
                    "frame_drop": round(frame_drop, 2), "elements": els})
    return out


COPY_FLAG = 0.45   # fine-band NCC above this, over real texture, means pixels line up with the target 1:1


def copy_suspects(Tl, Rl, labels, regions, band_energy):
    """Generated or extracted textures can match the target's detail statistically, never in phase. Fine detail (1-4 px)
    lining up with the target pixel-for-pixel over an area only happens when target pixels were copied, projected or
    warped into the build. Returns {element: ncc} for every scene element with enough texture."""
    import imgmath as im
    bT = im.blur(Tl, 0.7) - im.blur(Tl, 2.0)
    bR = im.blur(Rl, 0.7) - im.blur(Rl, 2.0)
    out = {}
    for r in regions:
        if r.get("kind") == "ui":
            continue
        m = labels == r["index"]
        if m.sum() < 400:
            continue
        a, b = bT[m], bR[m]
        if a.std() < 0.6:   # too smooth to tell (sky gradients etc.)
            continue
        ncc = float(((a - a.mean()) * (b - b.mean())).mean() / (a.std() * b.std() + 1e-6))
        out[r["id"]] = round(ncc, 3)
    return out


def _ncc_search(img, patch, cx, cy, R):
    """Best normalized-cross-correlation position of `patch` (odd size) in `img` within radius R of (cx, cy)."""
    from scipy.signal import fftconvolve
    h, w = patch.shape; H, W = img.shape
    x0, y0 = max(0, cx - R - w // 2), max(0, cy - R - h // 2)
    x1, y1 = min(W, cx + R + w // 2 + 1), min(H, cy + R + h // 2 + 1)
    win = img[y0:y1, x0:x1]
    if win.shape[0] < h or win.shape[1] < w:
        return None
    p = patch - patch.mean(); pn = np.sqrt((p ** 2).sum()) + 1e-6
    num = fftconvolve(win, p[::-1, ::-1], mode="valid")
    ones = np.ones_like(patch)
    s1 = fftconvolve(win, ones, mode="valid"); s2 = fftconvolve(win * win, ones, mode="valid")
    var = np.maximum(s2 - s1 * s1 / patch.size, 1e-6)
    ncc = num / (pn * np.sqrt(var))
    j, i = np.unravel_index(np.argmax(ncc), ncc.shape)
    best = float(ncc[j, i])
    rest = ncc.copy(); rest[max(0, j - 5):j + 6, max(0, i - 5):i + 6] = -1
    second = float(rest.max()) if rest.size else -1
    return x0 + i + w // 2, y0 + j + h // 2, best, best - second  # position, score, uniqueness margin


def track_motion(Rb, Rv, idlab, rdepth, cam0, cam1, el_index, W, H, n=24, ps=15, rng=None, exclude=None):
    """Track textured patches of one element from the base render into the moved render and compare with where static
    geometry would move them (from the render's own depth). Returns (median error px, median predicted px, n tracked)."""
    rng = rng or np.random.default_rng(0)
    gray_b = Rb.mean(-1); gray_v = Rv.mean(-1)
    m = (idlab == el_index) & (rdepth > 0) & (rdepth < 1e7)
    m = ndi.binary_erosion(m, iterations=ps // 2 + 2)
    if exclude is not None:  # screen-fixed UI overlays would look like non-moving content
        m &= ~ndi.binary_dilation(exclude, iterations=ps)
    ys, xs = np.nonzero(m)
    if len(xs) < 50:
        return None
    pick = rng.choice(len(xs), size=min(n * 4, len(xs)), replace=False)
    tY0 = math.tan(math.radians(cam0["fov_y_deg"]) / 2); tX0 = tY0 * cam0["aspect"]
    tY1 = math.tan(math.radians(cam1["fov_y_deg"]) / 2); tX1 = tY1 * cam1["aspect"]
    q1 = cam1["quaternion"]; qi = [-q1[0], -q1[1], -q1[2], q1[3]]
    errs, preds = [], []
    hp = ps // 2
    for k in pick:
        x, y = int(xs[k]), int(ys[k])
        patch = gray_b[y - hp:y + hp + 1, x - hp:x + hp + 1]
        if patch.shape != (ps, ps) or patch.std() < 0.035:  # needs real texture to track
            continue
        gy_, gx_ = np.gradient(patch)
        if min(np.abs(gx_).mean(), np.abs(gy_).mean()) < 0.006:  # 1-D structure (edge/stripe) slides along itself
            continue
        z = float(rdepth[y, x])
        P = np.array([((x + 0.5) / W * 2 - 1) * tX0 * z, (1 - (y + 0.5) / H * 2) * tY0 * z, -z])
        wpt = _rot(cam0["quaternion"], P) + np.array(cam0["position"]) - np.array(cam1["position"])
        Pn = _rot(qi, wpt)
        if Pn[2] >= -1e-6:
            continue
        px = ((Pn[0] / -Pn[2]) / tX1 + 1) / 2 * W - 0.5
        py = (1 - (Pn[1] / -Pn[2]) / tY1) / 2 * H - 0.5
        pred = math.hypot(px - x, py - y)
        if not (hp < px < W - hp - 1 and hp < py < H - hp - 1):
            continue
        R = int(pred + 12)
        found = _ncc_search(gray_v, patch, x, y, R)
        if not found or found[2] < 0.75 or found[3] < 0.08:  # weak or ambiguous match
            continue
        errs.append(math.hypot(found[0] - px, found[1] - py)); preds.append(pred)
        if len(errs) >= n:
            break
    if len(errs) < 5:
        return None
    return float(np.median(errs)), float(np.median(preds)), len(errs)
