"""Shared image math for the harness (numpy + scipy)."""
import numpy as np
from scipy import ndimage as ndi


def srgb_to_linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


_M = np.array([[0.4124564, 0.3575761, 0.1804375],
               [0.2126729, 0.7151522, 0.0721750],
               [0.0193339, 0.1191920, 0.9503041]], np.float32)
_WHITE = np.array([0.95047, 1.0, 1.08883], np.float32)


def srgb_to_lab(rgb):
    """rgb: float array in [0,1], (..., 3) -> CIELAB (D65)."""
    lin = srgb_to_linear(rgb.astype(np.float32))
    xyz = lin @ _M.T / _WHITE
    e = 216 / 24389
    f = np.where(xyz > e, np.cbrt(xyz), (24389 / 27 * xyz + 16) / 116)
    L = 116 * f[..., 1] - 16
    a = 500 * (f[..., 0] - f[..., 1])
    b = 200 * (f[..., 1] - f[..., 2])
    return np.stack([L, a, b], -1).astype(np.float32)


def luminance(rgb):
    lin = srgb_to_linear(rgb.astype(np.float32))
    return lin @ _M[1]


def blur(x, sigma):
    if sigma <= 0:
        return x
    if x.ndim == 3:
        return np.stack([ndi.gaussian_filter(x[..., c], sigma, mode="reflect") for c in range(x.shape[-1])], -1)
    return ndi.gaussian_filter(x, sigma, mode="reflect")


def band_energy(L, levels=3, base=1.0):
    """Local energy of Laplacian bands. Band k ~ detail at scale 2^k*base px. Returns list of HxW maps (L* units)."""
    out = []
    prev = blur(L, base * 0.5)
    for k in range(levels):
        s = base * (2 ** k)
        nxt = blur(L, s)
        band = prev - nxt
        out.append(blur(np.abs(band), 4 * s))
        prev = nxt
    return out


def ssim_map(a, b, sigma=6.0, L=100.0):
    C1, C2 = (0.01 * L) ** 2, (0.03 * L) ** 2
    mu_a, mu_b = blur(a, sigma), blur(b, sigma)
    saa = blur(a * a, sigma) - mu_a ** 2
    sbb = blur(b * b, sigma) - mu_b ** 2
    sab = blur(a * b, sigma) - mu_a * mu_b
    return ((2 * mu_a * mu_b + C1) * (2 * sab + C2)) / ((mu_a ** 2 + mu_b ** 2 + C1) * (saa + sbb + C2))


def grad_mag(L):
    gx = ndi.sobel(L, 1)
    gy = ndi.sobel(L, 0)
    return np.hypot(gx, gy)


def downsample(x, f):
    """Box-average downsample by integer factor f (crops remainder)."""
    if f == 1:
        return x
    H, W = x.shape[:2]
    h, w = H // f, W // f
    x = x[: h * f, : w * f]
    if x.ndim == 3:
        return x.reshape(h, f, w, f, x.shape[2]).mean((1, 3))
    return x.reshape(h, f, w, f).mean((1, 3))
