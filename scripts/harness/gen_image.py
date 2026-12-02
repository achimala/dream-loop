# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow"]
# ///
"""Image generation / editing through fal (textures, skies, decals, clean asset sheets for image-to-3D).

    uv run gen_image.py "prompt" --out assets/tex/rock.png [--ref img.png ...] [--aspect 1:1] [--res 1K|2K|4K]
                        [--crop x0,y0,x1,y1]   # with --ref target.png: send only that crop of the reference
                        [--model google/nano-banana-2.1]

With --ref the edit endpoint is used (reference images guide the result). Cropping the target to the element you
are texturing is the normal way to get a texture or asset image that matches it. The result is a new image; never
copy target pixels into the build directly.
"""
import argparse, io, os, sys, base64
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from falrun import fal_run, data_uri, download  # noqa: E402
from PIL import Image


SUPPORTED = ["21:9", "16:9", "3:2", "4:3", "5:4", "1:1", "4:5", "3:4", "2:3", "9:16", "4:1", "1:4", "8:1", "1:8"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("prompt")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ref", action="append", default=[])
    ap.add_argument("--crop", default=None, help="x0,y0,x1,y1 crop applied to the first --ref")
    ap.add_argument("--aspect", default="auto", help="any W:H (e.g. 2:1 for equirectangular panoramas); unsupported "
                    "ratios are generated at the nearest supported one and center-cropped to exactly W:H")
    ap.add_argument("--res", default="1K")
    ap.add_argument("--model", default="google/nano-banana-2.1")
    ap.add_argument("--n", type=int, default=1)
    a = ap.parse_args()
    refs = []
    for i, r in enumerate(a.ref):
        if i == 0 and a.crop:
            x0, y0, x1, y1 = map(int, a.crop.split(","))
            im = Image.open(r).convert("RGB").crop((x0, y0, x1, y1))
            buf = io.BytesIO(); im.save(buf, "PNG")
            refs.append("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())
        else:
            refs.append(data_uri(r, max_side=2048))
    payload = {"prompt": a.prompt, "num_images": a.n, "resolution": a.res, "output_format": "png"}
    want = None
    if a.aspect != "auto" or not refs:
        asp = a.aspect if a.aspect != "auto" else "1:1"
        w_, h_ = (float(x) for x in asp.split(":"))
        want = w_ / h_
        import math
        payload["aspect_ratio"] = min(SUPPORTED, key=lambda r: abs(math.log((lambda p: float(p[0]) / float(p[1]))(r.split(":")) / want)))
    endpoint = a.model + ("/edit" if refs and not a.model.endswith("/edit") else "")
    if refs:
        payload["image_urls"] = refs
    out = fal_run(endpoint, payload, label=endpoint)
    imgs = out.get("images") or []
    if not imgs:
        sys.exit(f"no image returned: {str(out)[:300]}")
    base, ext = os.path.splitext(a.out)
    for i, im in enumerate(imgs):
        dest = a.out if i == 0 else f"{base}-{i}{ext}"
        download(im["url"], dest)
        if want:
            img = Image.open(dest); W_, H_ = img.size
            if abs(W_ / H_ - want) > 0.01:  # center-crop to the exact requested ratio
                if W_ / H_ > want:
                    nw = int(round(H_ * want)); x0 = (W_ - nw) // 2; img = img.crop((x0, 0, x0 + nw, H_))
                else:
                    nh = int(round(W_ / want)); y0 = (H_ - nh) // 2; img = img.crop((0, y0, W_, y0 + nh))
                img.save(dest)
        print(dest)


if __name__ == "__main__":
    main()
