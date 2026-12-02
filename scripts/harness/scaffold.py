# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Generate the starting build from the target analysis: a measured, lit, tunable three.js project in one command.

    uv run scaffold.py <project> [--level-ref <flat element>] [--no-npm]

Needs <project>/.dream-loop analyzed (analyze_target.py). Writes:
- assets/geometry/<id>.glb + rig.json: depth shells for every solid element (depth_mesh.py) and the camera rig;
- src/main.js: renderer, camera from the rig, sun + sky light + fog + exposure as params, the runtime contract, a
  render loop calling each element's update(t) with dream.time();
- src/elements/<id>.js: one module per element (build / params / apply / update). Solids load their shell with a lit
  material (albedo from the element's mean colour, tunable); the largest sky-like element builds a sky dome whose
  gradient comes from the target sky by elevation; other sky-like elements are world-placed discs;
- index.html with UI elements as placeholder boxes at their measured rectangles, scripts/serve.mjs, package.json.
Every element lives in its own file and main.js loads them from src/elements/index.js, so parallel workers can
rebuild different elements without touching shared files. Replace an element by rewriting its module.
"""
import argparse, json, math, os, shutil, subprocess, sys
import numpy as np
from PIL import Image

H = os.path.dirname(os.path.abspath(__file__))


def srgb_hex_to_rgb(h):
    h = h.lstrip("#"); return [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]


def rot_x(a):
    c, s = math.cos(a), math.sin(a); return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def rot_z(a):
    c, s = math.cos(a), math.sin(a); return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def sky_gradient(dl, regions, sky_idx, fovy, pitch, roll):
    T = np.asarray(Image.open(os.path.join(dl, "target.png")).convert("RGB")).astype(np.float32) / 255
    labels = np.asarray(Image.open(os.path.join(dl, "target", "labels.png")))
    H_, W_ = labels.shape
    fy = (H_ / 2) / math.tan(math.radians(fovy) / 2)
    ys, xs = np.nonzero(labels == sky_idx)
    if len(ys) < 50:
        return [[-10, [0.6, 0.65, 0.75]], [90, [0.35, 0.45, 0.65]]]
    d = np.stack([(xs - W_ / 2) / fy, -(ys - H_ / 2) / fy, -np.ones_like(xs, float)], -1)
    R = rot_x(math.radians(pitch)) @ rot_z(math.radians(roll))   # three.js Euler XYZ: R = Rx * Ry * Rz (yaw 0)
    w = d @ R.T
    el = np.degrees(np.arcsin(w[:, 1] / np.linalg.norm(w, axis=1)))
    stops = []
    for lo in range(-10, 90, 3):
        m = (el >= lo) & (el < lo + 3)
        if m.sum() > 30:
            stops.append([lo + 1.5, T[ys[m], xs[m]].mean(0).round(4).tolist()])
    return stops or [[0, T[ys, xs].mean(0).tolist()]]


def write_backstop(dl, reg, geo, pitch, roll, skip_idx, step=8, push=1.04):
    sys.path.insert(0, H)
    from depth_mesh import write_glb
    depth = np.load(os.path.join(dl, "target", "depth.npy")).astype(np.float64)
    labels = np.asarray(Image.open(os.path.join(dl, "target", "labels.png")))
    Hh, Ww = labels.shape
    fy = (Hh / 2) / math.tan(math.radians(reg["camera"]["fov_y_deg"]) / 2)
    gy = np.arange(0, Hh, step); gx = np.arange(0, Ww, step)
    d = depth[np.ix_(gy, gx)] * push
    ok = np.isfinite(d) & ~np.isin(labels[np.ix_(gy, gx)], list(skip_idx))
    X = ((gx[None, :] + 0.5) - Ww / 2) / fy * d; Y = -((gy[:, None] + 0.5) - Hh / 2) / fy * d
    P = np.stack([X, np.broadcast_to(Y, d.shape), -d], -1) @ (rot_x(math.radians(pitch)) @ rot_z(math.radians(roll))).T
    h, w = d.shape; vid = np.arange(h * w).reshape(h, w)
    tris = []
    for A, B, C in [(vid[:-1, :-1], vid[1:, :-1], vid[:-1, 1:]), (vid[:-1, 1:], vid[1:, :-1], vid[1:, 1:])]:
        okc = ok.ravel()[A] & ok.ravel()[B] & ok.ravel()[C]
        tris.append(np.stack([A[okc], B[okc], C[okc]], -1))
    tri = np.concatenate(tris); V = np.nan_to_num(P.reshape(-1, 3))
    N = np.zeros_like(V); fn = np.cross(V[tri[:, 1]] - V[tri[:, 0]], V[tri[:, 2]] - V[tri[:, 0]])
    for k in range(3): np.add.at(N, tri[:, k], fn)
    N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-9)
    used = np.zeros(len(V), bool); used[tri.ravel()] = True
    remap = -np.ones(len(V), np.int64); remap[used] = np.arange(used.sum())
    write_glb(os.path.join(geo, "_backstop.glb"), V[used], N[used], remap[tri])


MAIN = r"""import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { installDream } from './dream-runtime.js';
import ELEMENTS from './elements/index.js';

const rig = await (await fetch('assets/geometry/rig.json')).json();
const regions = await (await fetch('src/regions.json')).json();
const DEG = Math.PI / 180;
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(1);
renderer.setSize(innerWidth, innerHeight);
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
document.getElementById('viewport').appendChild(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(rig.fov_y_deg, innerWidth / innerHeight, 0.05, 30000);
camera.rotation.order = 'XYZ';
const sun = new THREE.DirectionalLight(0xffffff, 3);
sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048);
Object.assign(sun.shadow.camera, { left: -80, right: 80, top: 80, bottom: -80, near: 1, far: 1200 });
const hemi = new THREE.HemisphereLight(0xbfd4ff, 0x4a3b2a, 1);
scene.add(sun, sun.target, hemi);
scene.fog = new THREE.FogExp2(0x9aa5b5, 0.0004);
addEventListener('resize', () => { renderer.setSize(innerWidth, innerHeight); camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); });

let dream = null;
const gltf = new GLTFLoader();
const ctx = {
  THREE, scene, camera, renderer, rig, regions, sun, hemi,
  loadGLB: (url) => new Promise((res, rej) => gltf.load(url, (g) => res(g.scene), undefined, rej)),
  // world-space ray / point through a target pixel (x right, y down, in target pixels), camera at the origin
  pixelRay(x, y) {
    const f = (regions.height / 2) / Math.tan(rig.fov_y_deg * DEG / 2);
    const d = new THREE.Vector3((x - regions.width / 2) / f, -(y - regions.height / 2) / f, -1).normalize();
    return d.applyEuler(new THREE.Euler(rig.camera_rotation_xyz_deg[0] * DEG, 0, rig.camera_rotation_xyz_deg[2] * DEG, 'XYZ'));
  },
  // point at a target pixel and depth (metres along the view axis, as in regions.json / depth.npy)
  pixelPoint(x, y, depth) {
    const f = (regions.height / 2) / Math.tan(rig.fov_y_deg * DEG / 2);
    const p = new THREE.Vector3((x - regions.width / 2) / f * depth, -(y - regions.height / 2) / f * depth, -depth);
    return p.applyEuler(new THREE.Euler(rig.camera_rotation_xyz_deg[0] * DEG, 0, rig.camera_rotation_xyz_deg[2] * DEG, 'XYZ'));
  },
  time: () => (dream ? dream.time() : 0),
};
// backstop: one coarse uncut mesh of the whole measured scene, slightly behind everything, so occlusion cracks between
// shells show surface instead of sky. Untagged; elements replace their shells, this stays behind them.
const backMat = new THREE.MeshStandardMaterial({ color: 0x555555, roughness: 1 });
try { const b = await ctx.loadGLB('assets/geometry/_backstop.glb'); b.traverse((o) => { if (o.isMesh) o.material = backMat; }); scene.add(b); } catch {}
const mods = await Promise.all(ELEMENTS.map((id) => import(`./elements/${id}.js`).then((m) => ({ id, m }))));
const roots = [];
for (const { id, m } of mods) { const r = await m.build(ctx); if (r) { scene.add(r); roots.push([id, r]); } }

const params = {
  'camera.fov': { value: rig.fov_y_deg, min: rig.fov_y_deg * 0.85, max: rig.fov_y_deg * 1.15 },
  'camera.pitch': { value: rig.camera_rotation_xyz_deg[0], min: rig.camera_rotation_xyz_deg[0] - 6, max: rig.camera_rotation_xyz_deg[0] + 6 },
  'camera.yaw': { value: 0, min: -6, max: 6 },
  'camera.roll': { value: rig.camera_rotation_xyz_deg[2], min: rig.camera_rotation_xyz_deg[2] - 4, max: rig.camera_rotation_xyz_deg[2] + 4 },
  'sun.az': { value: SUN_AZ, min: -180, max: 180 }, 'sun.el': { value: SUN_EL, min: -5, max: 85 },
  'sun.intensity': { value: 3, min: 0, max: 12 }, 'sun.r': { value: 1, min: 0.3, max: 1 }, 'sun.g': { value: 0.92, min: 0.3, max: 1 }, 'sun.b': { value: 0.8, min: 0.2, max: 1 },
  'hemi.intensity': { value: 1, min: 0, max: 5 },
  'hemi.sr': { value: 0.75, min: 0, max: 1 }, 'hemi.sg': { value: 0.83, min: 0, max: 1 }, 'hemi.sb': { value: 1, min: 0, max: 1 },
  'hemi.gr': { value: 0.3, min: 0, max: 1 }, 'hemi.gg': { value: 0.24, min: 0, max: 1 }, 'hemi.gb': { value: 0.17, min: 0, max: 1 },
  'fog.density': { value: FOG_DENSITY, min: 0, max: FOG_DENSITY * 6 + 1e-4 },
  'fog.r': { value: FOG_RGB[0], min: 0, max: 1 }, 'fog.g': { value: FOG_RGB[1], min: 0, max: 1 }, 'fog.b': { value: FOG_RGB[2], min: 0, max: 1 },
  'exposure': { value: 1, min: 0.2, max: 3 },
};
for (const { m } of mods) Object.assign(params, m.params || {});
dream = installDream({
  THREE, renderer, scene, camera, params, hud: document.getElementById('hud'),
  render: () => renderer.render(scene, camera),
  apply: (p) => {
    camera.fov = p['camera.fov']; camera.rotation.set(p['camera.pitch'] * DEG, p['camera.yaw'] * DEG, p['camera.roll'] * DEG); camera.updateProjectionMatrix();
    const az = p['sun.az'] * DEG, el = p['sun.el'] * DEG;
    sun.position.set(Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el)).multiplyScalar(400);
    sun.intensity = p['sun.intensity']; sun.color.setRGB(p['sun.r'], p['sun.g'], p['sun.b'], THREE.SRGBColorSpace);
    hemi.intensity = p['hemi.intensity'];
    hemi.color.setRGB(p['hemi.sr'], p['hemi.sg'], p['hemi.sb'], THREE.SRGBColorSpace); hemi.groundColor.setRGB(p['hemi.gr'], p['hemi.gg'], p['hemi.gb'], THREE.SRGBColorSpace);
    scene.fog.density = p['fog.density']; scene.fog.color.setRGB(p['fog.r'], p['fog.g'], p['fog.b'], THREE.SRGBColorSpace);
    renderer.toneMappingExposure = p['exposure']; backMat.color.setRGB(p['fog.r'], p['fog.g'], p['fog.b'], THREE.SRGBColorSpace);
    for (const { m } of mods) m.apply?.(p, ctx);
  },
});
for (const [id, r] of roots) dream.element(id, r);
renderer.setAnimationLoop(() => { const t = dream.time(); for (const { m } of mods) m.update?.(t, ctx); renderer.render(scene, camera); });
dream.markReady();
"""

SHELL = r"""// {id}: {desc}
// Starting point: the measured depth shell with a lit material. Replace with real geometry, materials and assets.
export const params = {{
  '{id}.albedo.r': {{ value: {r}, min: 0, max: 1 }}, '{id}.albedo.g': {{ value: {g}, min: 0, max: 1 }}, '{id}.albedo.b': {{ value: {b}, min: 0, max: 1 }},
  '{id}.rough': {{ value: 0.85, min: 0.2, max: 1 }},
}};
let mat;
export async function build(ctx) {{
  const root = await ctx.loadGLB('assets/geometry/{id}.glb');
  mat = new ctx.THREE.MeshStandardMaterial({{ roughness: 0.85, metalness: 0 }});
  root.traverse((o) => {{ if (o.isMesh) {{ o.material = mat; o.castShadow = true; o.receiveShadow = true; }} }});
  return root;
}}
export function apply(p, ctx) {{
  mat.color.setRGB(p['{id}.albedo.r'], p['{id}.albedo.g'], p['{id}.albedo.b'], ctx.THREE.SRGBColorSpace);
  mat.roughness = p['{id}.rough'];
}}
export function update(t, ctx) {{}}
"""

SKY = r"""// {id}: {desc}
// Sky dome (emissive is fine for sky): the target's sky colours by elevation, continued around the whole sphere.
const STOPS = {stops};
export const params = {{ '{id}.gain': {{ value: 1, min: 0.3, max: 2.5 }} }};
let mat;
export function build(ctx) {{
  const {{ THREE }} = ctx;
  const n = 256, data = new Uint8Array(n * 4);
  for (let i = 0; i < n; i++) {{
    const el = -15 + (i / (n - 1)) * 105;
    let a = STOPS[0], b = STOPS[STOPS.length - 1];
    for (let k = 0; k < STOPS.length - 1; k++) if (STOPS[k][0] <= el && STOPS[k + 1][0] >= el) {{ a = STOPS[k]; b = STOPS[k + 1]; }}
    const t = b[0] === a[0] ? 0 : Math.min(1, Math.max(0, (el - a[0]) / (b[0] - a[0])));
    for (let c = 0; c < 3; c++) data[i * 4 + c] = Math.round(255 * (a[1][c] + (b[1][c] - a[1][c]) * t));
    data[i * 4 + 3] = 255;
  }}
  const tex = new THREE.DataTexture(data, 1, n); tex.colorSpace = THREE.SRGBColorSpace; tex.needsUpdate = true;
  mat = new THREE.ShaderMaterial({{
    uniforms: {{ grad: {{ value: tex }}, gain: {{ value: 1 }} }}, side: THREE.BackSide, depthWrite: false, fog: false,
    vertexShader: 'varying vec3 vDir; void main(){{ vDir = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); gl_Position.z = gl_Position.w; }}',
    fragmentShader: 'uniform sampler2D grad; uniform float gain; varying vec3 vDir; void main(){{ float el = degrees(asin(clamp(vDir.y, -1.0, 1.0))); vec3 c = texture2D(grad, vec2(0.5, clamp((el + 15.0) / 105.0, 0.0, 1.0))).rgb; gl_FragColor = vec4(c * gain, 1.0);\n#include <colorspace_fragment>\n}}',
    toneMapped: false,
  }});
  const dome = new THREE.Mesh(new THREE.SphereGeometry(20000, 48, 24), mat);
  dome.frustumCulled = false; dome.renderOrder = -1;
  domeRef = dome;
  const root = new THREE.Group(); root.add(dome);
  return root;
}}
let domeRef;
export function apply(p) {{ mat.uniforms.gain.value = p['{id}.gain']; }}
export function update(t, ctx) {{ domeRef.position.copy(ctx.camera.position); }}   // centred on the camera, never rotated with it
"""

DISC = r"""// {id}: {desc}
// Far object in the sky (no measured depth): a disc placed in the world in its measured direction.
export const params = {{
  '{id}.albedo.r': {{ value: {r}, min: 0, max: 1 }}, '{id}.albedo.g': {{ value: {g}, min: 0, max: 1 }}, '{id}.albedo.b': {{ value: {b}, min: 0, max: 1 }},
  '{id}.size': {{ value: 1, min: 0.5, max: 2 }},
}};
let mat, disc;
export function build(ctx) {{
  const {{ THREE }} = ctx;
  mat = new THREE.MeshBasicMaterial({{ fog: false }});
  disc = new THREE.Mesh(new THREE.CircleGeometry(1, 48), mat);
  const dir = ctx.pixelRay({cx}, {cy}), D = 15000;
  disc.position.copy(dir.multiplyScalar(D)); disc.lookAt(0, 0, 0);
  disc.userData.base = {rad_frac} * D;
  disc.scale.setScalar(disc.userData.base);
  return disc;
}}
export function apply(p, ctx) {{ mat.color.setRGB(p['{id}.albedo.r'], p['{id}.albedo.g'], p['{id}.albedo.b'], ctx.THREE.SRGBColorSpace); disc.scale.setScalar(disc.userData.base * p['{id}.size']); }}
export function update(t, ctx) {{}}
"""

HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>dream-loop scene</title>
<script type="importmap">{{"imports":{{"three":"./node_modules/three/build/three.module.js","three/addons/":"./node_modules/three/examples/jsm/"}}}}</script>
<style>html,body{{margin:0;height:100%;overflow:hidden;background:#000}}#viewport,#viewport canvas{{position:fixed;inset:0;width:100%;height:100%;display:block}}
#hud{{position:fixed;inset:0;pointer-events:none}}#hud .ui{{position:absolute;border-radius:6px;opacity:.85}}</style></head>
<body><div id="viewport"></div><div id="hud">{hud}</div>
<script type="module" src="./src/main.js"></script></body></html>
"""

SERVE = r"""import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import { createServer } from 'node:http';
import { extname, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
const root = fileURLToPath(new URL('../', import.meta.url)).replace(/\/$/, '');
const port = Number(process.env.PORT || 4180);
const types = { '.css': 'text/css', '.glb': 'model/gltf-binary', '.html': 'text/html', '.jpg': 'image/jpeg', '.js': 'text/javascript', '.json': 'application/json', '.png': 'image/png', '.webp': 'image/webp' };
createServer(async (q, s) => {
  const p = decodeURIComponent(new URL(q.url, 'http://x').pathname); const f = resolve(root, '.' + (p === '/' ? '/index.html' : p));
  if (!f.startsWith(root + sep) || f.includes(`${sep}.dream-loop`)) return s.writeHead(404).end();
  try { if (!(await stat(f)).isFile()) throw 0; s.writeHead(200, { 'content-type': types[extname(f)] || 'application/octet-stream' }); createReadStream(f).pipe(s); }
  catch { s.writeHead(404).end(); }
}).listen(port, () => console.log(`http://localhost:${port}`));
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project"); ap.add_argument("--level-ref"); ap.add_argument("--no-npm", action="store_true")
    a = ap.parse_args()
    root = os.path.abspath(a.project); dl = os.path.join(root, ".dream-loop")
    reg = json.load(open(os.path.join(dl, "target", "regions.json")))
    els = reg["elements"]
    sky_like = [e for e in els if e.get("kind") != "ui" and (e.get("depth_m") or {}).get("valid_pct", 0) < 50]
    solids = [e for e in els if e.get("kind") != "ui" and e not in sky_like]
    ui = [e for e in els if e.get("kind") == "ui"]
    geo = os.path.join(root, "assets", "geometry"); os.makedirs(geo, exist_ok=True)
    if solids:
        cmd = ["uv", "run", os.path.join(H, "depth_mesh.py"), dl, "--out", geo, "--elements", ",".join(e["id"] for e in solids)]
        if a.level_ref: cmd += ["--level-ref", a.level_ref]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit("depth_mesh failed:\n" + r.stderr[-2000:])
    rig = json.load(open(os.path.join(geo, "rig.json")))
    pitch, roll = rig["camera_rotation_xyz_deg"][0], rig["camera_rotation_xyz_deg"][2]
    write_backstop(dl, reg, geo, pitch, roll, {e["index"] for e in sky_like} | {e["index"] for e in ui})
    src = os.path.join(root, "src"); edir = os.path.join(src, "elements"); os.makedirs(edir, exist_ok=True)
    shutil.copy(os.path.join(H, "dream-runtime.js"), os.path.join(src, "dream-runtime.js"))
    slim = {"width": reg["width"], "height": reg["height"], "camera": reg["camera"],
            "elements": [{k: e.get(k) for k in ("id", "kind", "description", "bbox", "centroid_px", "mean_srgb_hex", "depth_m", "camera_space_xyz", "area_pct")} for e in els]}
    json.dump(slim, open(os.path.join(src, "regions.json"), "w"), indent=1)
    order = []
    main_sky = max(sky_like, key=lambda e: e["area_pct"]) if sky_like else None
    fog_rgb = srgb_hex_to_rgb(main_sky["mean_srgb_hex"]) if main_sky else [0.6, 0.65, 0.72]
    if main_sky:
        stops = sky_gradient(dl, els, main_sky["index"], reg["camera"]["fov_y_deg"], pitch, roll)
        open(os.path.join(edir, f"{main_sky['id']}.js"), "w").write(SKY.format(id=main_sky["id"], desc=main_sky.get("description", ""), stops=json.dumps(stops)))
        order.append(main_sky["id"])
    for e in sky_like:
        if e is main_sky: continue
        r_, g_, b_ = srgb_hex_to_rgb(e["mean_srgb_hex"]); x0, y0, x1, y1 = e["bbox"]
        rad = 0.5 * max(x1 - x0, y1 - y0) / ((reg["height"] / 2) / math.tan(math.radians(reg["camera"]["fov_y_deg"]) / 2))
        open(os.path.join(edir, f"{e['id']}.js"), "w").write(DISC.format(id=e["id"], desc=e.get("description", ""), r=round(r_, 3), g=round(g_, 3), b=round(b_, 3),
                                                                         cx=e["centroid_px"][0], cy=e["centroid_px"][1], rad_frac=round(rad, 4)))
        order.append(e["id"])
    for e in solids:
        if not os.path.exists(os.path.join(geo, f"{e['id']}.glb")): continue
        r_, g_, b_ = srgb_hex_to_rgb(e["mean_srgb_hex"])
        open(os.path.join(edir, f"{e['id']}.js"), "w").write(SHELL.format(id=e["id"], desc=e.get("description", ""), r=round(r_, 3), g=round(g_, 3), b=round(b_, 3)))
        order.append(e["id"])
    open(os.path.join(edir, "index.js"), "w").write("// element modules, loaded in this order (later ones draw over earlier ones only by depth)\nexport default " + json.dumps(order) + ";\n")
    # sun direction guess: brightest sky pixel if it is near-white, else behind-left of the camera
    sun_az, sun_el = -30.0, 25.0
    if main_sky:
        T = np.asarray(Image.open(os.path.join(dl, "target.png")).convert("L")).astype(np.float32)
        lab = np.asarray(Image.open(os.path.join(dl, "target", "labels.png")))
        m = lab == main_sky["index"]
        if m.any() and T[m].max() > 235:
            ys, xs = np.nonzero(m & (T > T[m].max() - 6)); cy, cx = ys.mean(), xs.mean()
            fy = (reg["height"] / 2) / math.tan(math.radians(reg["camera"]["fov_y_deg"]) / 2)
            d = np.array([(cx - reg["width"] / 2) / fy, -(cy - reg["height"] / 2) / fy, -1.0])
            w = (rot_x(math.radians(pitch)) @ rot_z(math.radians(roll))) @ d; w /= np.linalg.norm(w)
            sun_el = float(np.degrees(np.arcsin(w[1]))); sun_az = float(np.degrees(np.arctan2(w[0], -w[2])))
    far = np.median([e["depth_m"]["median"] for e in solids if e.get("depth_m")] or [100])
    fog_density = round(0.6 / max(far * 8, 1), 6)
    main = MAIN.replace("SUN_AZ", f"{sun_az:.1f}").replace("SUN_EL", f"{sun_el:.1f}").replace("FOG_DENSITY", str(fog_density)).replace("FOG_RGB", json.dumps([round(c, 3) for c in fog_rgb]))
    open(os.path.join(src, "main.js"), "w").write(main)
    hud = "".join(f'<div class="ui" data-element="{e["id"]}" style="left:{100 * e["bbox"][0] / reg["width"]:.2f}%;top:{100 * e["bbox"][1] / reg["height"]:.2f}%;'
                  f'width:{100 * (e["bbox"][2] - e["bbox"][0]) / reg["width"]:.2f}%;height:{100 * (e["bbox"][3] - e["bbox"][1]) / reg["height"]:.2f}%;background:{e["mean_srgb_hex"]}"></div>'
                  for e in ui)
    open(os.path.join(root, "index.html"), "w").write(HTML.format(hud=hud))
    os.makedirs(os.path.join(root, "scripts"), exist_ok=True)
    open(os.path.join(root, "scripts", "serve.mjs"), "w").write(SERVE)
    if not os.path.exists(os.path.join(root, "package.json")):
        json.dump({"name": os.path.basename(root), "private": True, "type": "module", "scripts": {"start": "node scripts/serve.mjs"},
                   "dependencies": {"three": "0.180.0"}}, open(os.path.join(root, "package.json"), "w"), indent=1)
    if not a.no_npm and not os.path.exists(os.path.join(root, "node_modules", "three")):
        subprocess.run(["npm", "install", "--silent", "--no-audit", "--no-fund"], cwd=root, check=True)
    print(f"scaffolded {len(order)} element modules ({len(solids)} solid shells, {len(sky_like)} sky-like) and {len(ui)} HUD placeholders.")
    print(f"next: node {os.path.join(H, 'try.mjs')} --root . --init, then tune globals and colours: node {os.path.join(H, 'tune.mjs')} --root . --params 'sun.*,hemi.*,fog.*,exposure,camera.*'")


if __name__ == "__main__":
    main()
