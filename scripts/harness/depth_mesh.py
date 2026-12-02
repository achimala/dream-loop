# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow", "scipy"]
# ///
"""Blockout geometry measured from the target: depth-shell meshes for terrain-like elements + the camera rig.

    uv run depth_mesh.py <project>/.dream-loop --out <project>/assets/geometry --elements <id>,<id>,...
                         [--step 4] [--level-ref <id>] [--max-depth-jump 0.06]

--extend continues a surface behind the things in front of it (ground behind a character, a cliff behind trees),
so moved cameras see surface instead of holes.
Writes <out>/<element>.glb (positions + normals, no texture: the target's pixels are never exported) and
<out>/rig.json (camera fov, pitch/roll that make the world gravity-aligned, eye height). Geometry is in world
metres with the camera at the origin. Use these as the base of terrain, cliffs and rock shells so the layout is
right from the first frame; then dress them with authored materials, scattered assets and real models.
--level-ref names an element that is level in reality (a lake or river surface, flat floor) to recover camera
pitch/roll from its plane. Without it the camera is assumed level (pitch/roll 0): tune them later.
"""
import argparse, json, math, os, struct
import numpy as np
from PIL import Image
from scipy import ndimage as ndi


def write_glb(path, pos, nrm, idx):
    pos = pos.astype(np.float32); nrm = nrm.astype(np.float32); idx = idx.astype(np.uint32)
    bp, bn, bi = pos.tobytes(), nrm.tobytes(), idx.tobytes()
    pad = lambda b: b + b"\0" * ((4 - len(b) % 4) % 4)
    bin_ = pad(bp) + pad(bn) + pad(bi)
    o1 = len(pad(bp)); o2 = o1 + len(pad(bn))
    gltf = {
        "asset": {"version": "2.0", "generator": "dream-loop depth_mesh"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": os.path.basename(path)[:-4]}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2}]}],
        "buffers": [{"byteLength": len(bin_)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(bp), "target": 34962},
                        {"buffer": 0, "byteOffset": o1, "byteLength": len(bn), "target": 34962},
                        {"buffer": 0, "byteOffset": o2, "byteLength": len(bi), "target": 34963}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": len(pos), "type": "VEC3",
                       "min": pos.min(0).tolist(), "max": pos.max(0).tolist()},
                      {"bufferView": 1, "componentType": 5126, "count": len(nrm), "type": "VEC3"},
                      {"bufferView": 2, "componentType": 5125, "count": int(idx.size), "type": "SCALAR"}],
    }
    js = json.dumps(gltf).encode()
    js += b" " * ((4 - len(js) % 4) % 4)
    total = 12 + 8 + len(js) + 8 + len(bin_)
    with open(path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A)); f.write(js)
        f.write(struct.pack("<II", len(bin_), 0x004E4942)); f.write(bin_)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dl")
    ap.add_argument("--out", required=True)
    ap.add_argument("--elements", required=True)
    ap.add_argument("--step", type=int, default=4)
    ap.add_argument("--level-ref", default=None)
    ap.add_argument("--max-depth-jump", type=float, default=0.06, help="relative depth jump that cuts a triangle")
    ap.add_argument("--seam", type=int, default=2, help="grid cells each surface continues behind nearer neighbours "
                    "(at its own extrapolated depth), so occlusion edges show surface instead of cracks; 0 = off")
    ap.add_argument("--extend", default="", help="continue surfaces behind occluders, e.g. 'ground:person,rock;cliff:tree' "
                    "(element:occluder,occluder;...): the element's measured depth is interpolated across the occluders' pixels "
                    "so moving the camera reveals surface, not holes")
    a = ap.parse_args()
    dl = os.path.abspath(a.dl)
    os.makedirs(a.out, exist_ok=True)
    regions = json.load(open(os.path.join(dl, "target", "regions.json")))
    cam = regions["camera"]
    K = np.array(cam["intrinsics_normalized"])
    depth = np.load(os.path.join(dl, "target", "depth.npy"))
    labels = np.asarray(Image.open(os.path.join(dl, "target", "labels.png")))
    H, W = depth.shape
    ids = {e["id"]: e["index"] for e in regions["elements"]}
    sky_like = {e["id"] for e in regions["elements"] if e.get("kind") == "ui" or (e.get("depth_m") or {}).get("valid_pct", 100) < 50}

    u = (np.arange(W) + 0.5) / W; v = (np.arange(H) + 0.5) / H
    X = ((u[None, :] - K[0, 2]) / K[0, 0]) * depth
    Y = ((v[:, None] - K[1, 2]) / K[1, 1]) * depth
    P = np.stack([X, -Y, -depth], -1)  # three.js camera space (x right, y up, -z forward)

    # gravity from a level reference element: fit a plane, its normal is world up
    pitch = roll = 0.0
    if a.level_ref and a.level_ref in ids:
        m = (labels == ids[a.level_ref]) & np.isfinite(depth)
        pts = P[m]
        if len(pts) > 200:
            c = pts.mean(0)
            _, _, vt = np.linalg.svd(pts - c, full_matrices=False)
            n = vt[2]
            if n[1] < 0: n = -n
            pitch = -math.degrees(math.atan2(n[2], n[1]))  # camera rotation.x; negative = looking down
            roll = math.degrees(math.atan2(n[0], n[1]))
    # world = Rx(pitch) Rz(roll) * camera-space   (three.js Euler 'XYZ' order: camera.rotation.set(pitch,0,roll))
    pr, rr = math.radians(pitch), math.radians(roll)
    Rx = np.array([[1, 0, 0], [0, math.cos(pr), -math.sin(pr)], [0, math.sin(pr), math.cos(pr)]])
    Rz = np.array([[math.cos(rr), -math.sin(rr), 0], [math.sin(rr), math.cos(rr), 0], [0, 0, 1]])
    R = Rx @ Rz
    Pw = P @ R.T

    ext = {}
    for part in filter(None, a.extend.split(";")):
        e, occ = part.split(":")
        ext[e.strip()] = [o.strip() for o in occ.split(",") if o.strip()]

    def extended_depth(eid, gy, gx):
        """Element depth on the grid, interpolated (in log depth) across its occluders' pixels."""
        from scipy.interpolate import griddata
        d = depth[np.ix_(gy, gx)].astype(np.float64)
        lab = labels[np.ix_(gy, gx)]
        known = (lab == ids[eid]) & np.isfinite(d)
        fillm = np.isin(lab, [ids[o] for o in ext.get(eid, []) if o in ids])
        if not known.any() or not fillm.any():
            return d, np.zeros_like(known)
        # only behind the element's own extent: per column, between its top and bottom rows (interpolated across
        # columns the occluder covers completely), so a ground surface doesn't rise up behind a standing figure
        cols = np.nonzero(known.any(0))[0]
        rows = np.arange(known.shape[0])[:, None]
        top = np.where(known, rows, 10 ** 9).min(0).astype(float); bot = np.where(known, rows, -1).max(0).astype(float)
        allc = np.arange(known.shape[1])
        top = np.interp(allc, cols, top[cols]); bot = np.interp(allc, cols, bot[cols])
        fillm &= (rows >= np.floor(top)[None, :]) & (rows <= np.ceil(bot)[None, :])
        ky, kx = np.nonzero(known); qy, qx = np.nonzero(fillm)
        v = griddata((ky, kx), np.log(d[known]), (qy, qx), method="linear")
        miss = ~np.isfinite(v)
        if miss.any():
            v[miss] = griddata((ky, kx), np.log(d[known]), (qy[miss], qx[miss]), method="nearest")
        d2 = d.copy(); d2[qy, qx] = np.exp(v)
        return d2, fillm

    rig = {"fov_y_deg": cam["fov_y_deg"], "fov_x_deg": cam["fov_x_deg"], "aspect": W / H,
           "camera_position": [0, 0, 0], "camera_rotation_xyz_deg": [round(pitch, 3), 0, round(roll, 3)],
           "note": "camera.rotation.set(pitch*DEG, 0, roll*DEG) with order 'XYZ' reproduces the measured view; world +y is up.",
           "level_ref": a.level_ref, "elements": {}}
    s = a.step
    for eid in a.elements.split(","):
        if eid not in ids:
            print(f"skip {eid}: not in regions"); continue
        # Each grid cell belongs to exactly one element (label at the cell centre), so neighbouring shells
        # share edges without overlapping (no z-fighting) and without gaps.
        gy = np.arange(0, H, s); gx = np.arange(0, W, s)
        d = depth[np.ix_(gy, gx)]
        pts = Pw[np.ix_(gy, gx)]
        h, w = d.shape
        cy = np.minimum(gy[:-1] + s // 2, H - 1); cx = np.minimum(gx[:-1] + s // 2, W - 1)
        cell = labels[np.ix_(cy, cx)] == ids[eid]
        if eid in ext:  # surface continued behind its occluders: rebuild grid points from the interpolated depth
            d, filled = extended_depth(eid, gy, gx)
            uu = (gx + 0.5) / W; vv = (gy + 0.5) / H
            Xg = ((uu[None, :] - K[0, 2]) / K[0, 0]) * d; Yg = ((vv[:, None] - K[1, 2]) / K[1, 1]) * d
            pts = np.stack([Xg, -Yg, -d], -1) @ R.T
            occ_cells = np.isin(labels[np.ix_(cy, cx)], [ids[o] for o in ext[eid] if o in ids])
            cell = cell | occ_cells
        if a.seam > 0 and eid not in ext:
            # continue the surface a few cells behind nearer neighbours: extrapolate its own depth (nearest own
            # corner) into a ring around it, keep ring cells whose real content is nearer (in front of it)
            own_pt = np.zeros((h, w), bool)
            own_pt[:-1, :-1] |= cell; own_pt[1:, :-1] |= cell; own_pt[:-1, 1:] |= cell; own_pt[1:, 1:] |= cell
            own_pt &= np.isfinite(d)
            if own_pt.any():
                idx = ndi.distance_transform_edt(~own_pt, return_distances=False, return_indices=True)
                dfill = d[idx[0], idx[1]]
                ring = ndi.binary_dilation(cell, iterations=a.seam) & ~cell
                dc = np.nanmean(np.stack([d[:-1, :-1], d[1:, :-1], d[:-1, 1:], d[1:, 1:]]), 0)
                fc = np.nanmean(np.stack([dfill[:-1, :-1], dfill[1:, :-1], dfill[:-1, 1:], dfill[1:, 1:]]), 0)
                ring &= ~(dc >= fc * 0.97)          # only where something nearer covers it (not where it is open sky/far)
                ring &= ~np.isin(labels[np.ix_(cy, cx)], [ids[x] for x in ids if x in sky_like])
                if ring.any():
                    d = np.where(own_pt, d, dfill)
                    uu = (gx + 0.5) / W; vv = (gy + 0.5) / H
                    Xg = ((uu[None, :] - K[0, 2]) / K[0, 0]) * d; Yg = ((vv[:, None] - K[1, 2]) / K[1, 1]) * d
                    pts = np.stack([Xg, -Yg, -d], -1) @ R.T
                    cell = cell | ring
        fin = np.isfinite(d)
        c00, c10, c01, c11 = fin[:-1, :-1], fin[1:, :-1], fin[:-1, 1:], fin[1:, 1:]
        d00, d10, d01, d11 = d[:-1, :-1], d[1:, :-1], d[:-1, 1:], d[1:, 1:]
        vid = np.arange(h * w).reshape(h, w)
        tris = []
        for (A, B, C), (dA, dB, dC), (fA, fB, fC) in [((vid[:-1, :-1], vid[1:, :-1], vid[:-1, 1:]), (d00, d10, d01), (c00, c10, c01)),
                                                      ((vid[:-1, 1:], vid[1:, :-1], vid[1:, 1:]), (d01, d10, d11), (c01, c10, c11))]:
            ok = cell & fA & fB & fC
            dmax = np.fmax(np.fmax(dA, dB), dC); dmin = np.fmin(np.fmin(dA, dB), dC)
            ok &= (dmax - dmin) / np.maximum(dmin, 1e-3) < a.max_depth_jump * max(1, s / 2)
            tris.append(np.stack([A[ok], B[ok], C[ok]], -1))
        tri = np.concatenate(tris)
        mm = np.ones((h, w), bool)
        V = pts[mm]
        # normals
        N = np.zeros_like(V)
        fn = np.cross(V[tri[:, 1]] - V[tri[:, 0]], V[tri[:, 2]] - V[tri[:, 0]])
        for k in range(3):
            np.add.at(N, tri[:, k], fn)
        N /= np.maximum(np.linalg.norm(N, axis=1, keepdims=True), 1e-9)
        # drop unused verts
        used = np.zeros(len(V), bool); used[tri.ravel()] = True
        remap = -np.ones(len(V), np.int64); remap[used] = np.arange(used.sum())
        V, N, tri = V[used], N[used], remap[tri]
        path = os.path.join(a.out, f"{eid}.glb")
        write_glb(path, V, N, tri)
        bb = [V.min(0).round(1).tolist(), V.max(0).round(1).tolist()]
        rig["elements"][eid] = {"glb": f"{eid}.glb", "verts": int(len(V)), "tris": int(len(tri)), "bbox_m": bb,
                                **({"extended_behind": ext[eid]} if eid in ext else {})}
        print(f"  {eid:<18} {len(V):>7} verts {len(tri):>7} tris  bbox {bb}")
    json.dump(rig, open(os.path.join(a.out, "rig.json"), "w"), indent=1)
    print(f"camera pitch {pitch:.2f} deg, roll {roll:.2f} deg (from {a.level_ref}); wrote {a.out}/rig.json")


if __name__ == "__main__":
    main()
