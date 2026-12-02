"""Minimal fal.ai queue client (stdlib only). Used by the harness for target analysis.

    from falrun import fal_run, data_uri
    out = fal_run("microsoft/moge-3", {"image_url": data_uri("target.png")})

Reads FAL_KEY or FAL_API_KEY. Never prints the key or image payloads.
"""
import base64, json, mimetypes, os, sys, time, urllib.request, urllib.error

QUEUE = "https://queue.fal.run"


def _key():
    k = os.environ.get("FAL_KEY") or os.environ.get("FAL_API_KEY")
    if not k:
        sys.exit("FAL_KEY / FAL_API_KEY is not set")
    return k


def _req(url, body=None, method=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    r.add_header("Authorization", f"Key {_key()}")
    if data:
        r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read()[:600].decode("utf8", "replace")
        raise RuntimeError(f"fal HTTP {e.code} for {url.split('?')[0]}: {detail}") from None


def data_uri(path, max_side=None, fmt=None):
    """Encode a local image as a data URI. Optionally downscale / re-encode (JPEG keeps uploads small)."""
    if max_side or fmt:
        from PIL import Image
        import io
        im = Image.open(path).convert("RGB")
        if max_side and max(im.size) > max_side:
            im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        f = fmt or "PNG"
        im.save(buf, f, quality=95) if f == "JPEG" else im.save(buf, f)
        mime = "image/jpeg" if f == "JPEG" else "image/png"
        return f"data:{mime};base64," + base64.b64encode(buf.getvalue()).decode()
    mime = mimetypes.guess_type(path)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(open(path, "rb").read()).decode()


def fal_run(endpoint, payload, poll=2.0, timeout=900, label=None):
    sub = _req(f"{QUEUE}/{endpoint}", payload)
    status_url, response_url = sub["status_url"], sub["response_url"]
    t0 = time.time()
    while True:
        st = _req(status_url)
        s = st.get("status")
        if s == "COMPLETED":
            break
        if time.time() - t0 > timeout:
            raise RuntimeError(f"{endpoint}: timed out after {timeout}s (request {sub.get('request_id')})")
        time.sleep(poll)
    out = _req(response_url)
    if label:
        print(f"  fal {label or endpoint}: {time.time()-t0:.1f}s", file=sys.stderr)
    return out


def download(url, dest):
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    if url.startswith("data:"):
        open(dest, "wb").write(base64.b64decode(url.split(",", 1)[1]))
        return dest
    with urllib.request.urlopen(url, timeout=300) as r, open(dest, "wb") as f:
        f.write(r.read())
    return dest
