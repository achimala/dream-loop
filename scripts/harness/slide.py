"""Score v2 core: slide-tolerant, blank-normalized error maps (numpy + scipy).

A 3D rebuild is never registered to the target to the pixel: cameras, rigs and placements are a few pixels off. The
v1 score charged that as heavily as wrong content (the target itself shifted 12 px scored below a redraw with
different details), and blank images scored ~35. v2 fixes both:
- Slide tolerance: every region may slide up to SLIDE_PX to its best local alignment (chosen per 24 px window at the
  working resolution) before its error is measured; the slide itself costs a small placement penalty, so placement
  still counts, just in proportion.
- Normalization: errors are divided by the error of a blank image filled with the target's mean colour, so blank = 0
  and the target = 100 (unrelated pictures land near or below 0).
"""
import numpy as np
from scipy import ndimage as ndi
import imgmath as im

W = {"coarse": 0.35, "structure": 0.30, "detail": 0.20, "pixel": 0.15}
SLIDE_PX = 16          # full-res px a region may slide
STEP_PX = 4            # full-res px between tried slides
WINDOW_PX = 24         # full-res gaussian sigma of the region that picks one slide
PLACE_W = 0.045        # error added at the full slide (half that at half the slide)
WORK = 2               # work at 1/WORK resolution


def _prep(lab):
    """Per-image maps that slide rigidly with the image (computed once)."""
    c = im.blur(lab, 8 / WORK)
    Ls = im.blur(lab[..., 0], 2 / WORK)
    sg = 6 / WORK
    mu = im.blur(Ls, sg)
    var = im.blur(Ls * Ls, sg) - mu * mu
    bands = im.band_energy(lab[..., 0], 2, 1.0 / WORK)
    px = im.blur(lab, 1.0 / WORK)
    return dict(c=c, Ls=Ls, mu=mu, var=var, bands=bands, px=px)


def _down(rgb):
    H, W_ = rgb.shape[:2]
    return im.downsample(rgb, WORK) if WORK > 1 else rgb


def components(Tp, Rp, dy, dx, pad):
    """Error components (0..1 maps) of the render slid by (dy, dx) work-res px."""
    h, w = Tp["Ls"].shape
    def s(a):
        a = np.pad(a, ((pad, pad), (pad, pad)) + ((0, 0),) * (a.ndim - 2), mode="edge")
        return a[pad - dy: pad - dy + h, pad - dx: pad - dx + w]
    dE_c = np.linalg.norm(Tp["c"] - s(Rp["c"]), axis=-1)
    LsR = s(Rp["Ls"]); muR = s(Rp["mu"]); varR = s(Rp["var"])
    sg = 6 / WORK
    cov = im.blur(Tp["Ls"] * LsR, sg) - Tp["mu"] * muR
    C1, C2 = 1.0, 9.0
    ssim = ((2 * Tp["mu"] * muR + C1) * (2 * cov + C2)) / ((Tp["mu"] ** 2 + muR ** 2 + C1) * (Tp["var"] + varR + C2))
    det = np.mean([np.abs(np.log2((s(r) + .6) / (t + .6))) for r, t in zip(Rp["bands"], Tp["bands"])], 0)
    dE_p = np.linalg.norm(Tp["px"] - s(Rp["px"]), axis=-1)
    return {"coarse": 1 - np.exp(-dE_c / 12), "structure": np.clip(1 - ssim, 0, 1),
            "detail": 1 - np.exp(-det / 0.7), "pixel": 1 - np.exp(-dE_p / 25)}


def slide_maps(Tp, Rp):
    """Best local slide per window. Returns component maps at the chosen slides, the placement penalty and slide map."""
    R = SLIDE_PX // WORK; st = max(1, STEP_PX // WORK); win = WINDOW_PX / WORK
    best = None
    for dy in range(-R, R + 1, st):
        for dx in range(-R, R + 1, st):
            d = np.hypot(dy, dx)
            if d > R: continue
            m = components(Tp, Rp, dy, dx, R)
            pen = PLACE_W * d / R
            e = sum(W[k] * m[k] for k in W) + pen
            es = ndi.gaussian_filter(e, win)
            if best is None:
                best = {"es": es, "m": m, "pen": np.full(e.shape, pen, np.float32), "d": np.full(e.shape, d * WORK, np.float32)}
                continue
            sel = es < best["es"]
            best["es"] = np.where(sel, es, best["es"])
            best["pen"] = np.where(sel, pen, best["pen"]); best["d"] = np.where(sel, d * WORK, best["d"])
            for k in W: best["m"][k] = np.where(sel, m[k], best["m"][k])
    return best


def up(a, shape):
    """Work-res map -> full-res map (nearest)."""
    H, W_ = shape
    a = np.repeat(np.repeat(a, WORK, 0), WORK, 1)
    a = np.pad(a, ((0, max(0, H - a.shape[0])), (0, max(0, W_ - a.shape[1]))), mode="edge")
    return a[:H, :W_]


def v2_maps(T, R):
    """Full-res maps: e (frame-normalized per-pixel error, so match = 100*(1-mean(e))), per-component raw maps, their
    blank-image counterparts (for per-element normalization), placement penalty and slide distance."""
    H, W_ = T.shape[:2]
    Tl = im.srgb_to_lab(_down(T)); Rl = im.srgb_to_lab(_down(R))
    flat = np.broadcast_to(T.reshape(-1, 3).mean(0), T.shape)
    Tp, Rp, Fp = _prep(Tl), _prep(Rl), _prep(im.srgb_to_lab(_down(flat)))
    b = slide_maps(Tp, Rp)
    f = components(Tp, Fp, 0, 0, 1)    # a flat image has nothing to slide
    raw = sum(W[k] * b["m"][k] for k in W) + b["pen"]
    flat_e = sum(W[k] * f[k] for k in W)
    E0 = float(flat_e.mean())
    out = {"e": up(raw / E0, (H, W_)), "raw": up(raw, (H, W_)), "flat": up(flat_e, (H, W_)), "E0": E0,
           "slide": up(b["d"], (H, W_)), "place": up(b["pen"], (H, W_))}
    for k in W:
        out["c_" + k] = up(b["m"][k], (H, W_)); out["f_" + k] = up(f[k], (H, W_))
    return out
