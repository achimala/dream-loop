# /// script
# requires-python = ">=3.11"
# ///
"""Project map: where every element lives, so nobody spends turns searching the code.

    uv run map.py <project> [--report <report.json>]      -> <project>/.dream-loop/map.md (also printed)

For each target element: its score and points available (from the report), the source lines that register it with
the runtime (dream.element / tag calls with its id), the files that mention it, its params and its assets. Then every
source file with its size and top-level functions/exports. Regenerate after adding files. Read this instead of
grepping the tree.
"""
import argparse, json, os, re

SRC_EXT = (".js", ".mjs", ".ts", ".glsl", ".frag", ".vert", ".html", ".css")
SKIP = {"node_modules", "dist", ".git", ".dream-loop", "vendor", "build"}


def walk(root):
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in SKIP and not x.startswith(".")]
        for f in fs:
            yield os.path.join(d, f)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("project"); ap.add_argument("--report")
    a = ap.parse_args()
    root = os.path.abspath(a.project); dl = os.path.join(root, ".dream-loop")
    els = json.load(open(os.path.join(dl, "elements.json")))["elements"]
    ids = [e["id"] for e in els]
    rows = {}
    if a.report and os.path.exists(a.report):
        rows = {e["id"]: e for e in json.load(open(a.report))["elements"]}
    files = [p for p in walk(root) if p.endswith(SRC_EXT) and "dream-runtime" not in p]
    text = {p: open(p, errors="ignore").read() for p in files}
    reg = {i: [] for i in ids}; mention = {i: set() for i in ids}
    for p, t in text.items():
        rel = os.path.relpath(p, root)
        for n, line in enumerate(t.split("\n"), 1):
            for i in ids:
                if re.search(rf"['\"`]{re.escape(i)}['\"`]", line):
                    mention[i].add(rel)
                    if re.search(r"element\(|tag\(|section\(|register", line):
                        reg[i].append(f"{rel}:{n}")
    params = {}
    for pf in [os.path.join(root, "params.json")] + [os.path.join(root, "params", f) for f in (os.listdir(os.path.join(root, "params")) if os.path.isdir(os.path.join(root, "params")) else [])]:
        if pf.endswith(".json") and os.path.exists(pf):
            try:
                for k in json.load(open(pf)):
                    params.setdefault(k.split(".")[0], []).append(k)
            except Exception:
                pass
    assets = {}
    for p in walk(root):
        rel = os.path.relpath(p, root)
        if rel.startswith(("assets", "public")):
            for i in ids:
                if re.search(rf"(^|[/_.-]){re.escape(i)}([/_.-]|$)", rel):
                    assets.setdefault(i, []).append(rel)
    L = [f"# Project map ({os.path.basename(root)})", "Read this instead of searching. Regenerate: uv run $H/map.py . --report <latest report.json>\n",
         "## Elements (most points available first)"]
    order = sorted(ids, key=lambda i: -(rows.get(i, {}).get("points_available") or 0))
    for i in order:
        r = rows.get(i, {}); e = next(x for x in els if x["id"] == i)
        head = f"- **{i}**" + (f" (score {r['score']:.1f}, {r['points_available']:.2f} pts)" if r else "") + (f" [ui]" if e.get("kind") == "ui" else "")
        L.append(head + (f": {e.get('description', '')[:110]}" if e.get("description") else ""))
        if reg[i]: L.append(f"  - registered: {', '.join(reg[i][:4])}")
        others = sorted(mention[i] - {x.split(':')[0] for x in reg[i]})
        if others: L.append(f"  - mentioned in: {', '.join(others[:6])}")
        if params.get(i): L.append(f"  - params ({len(params[i])}): {', '.join(sorted(set(params[i]))[:8])}{' ...' if len(set(params[i])) > 8 else ''}")
        if assets.get(i): L.append(f"  - assets: {', '.join(assets[i][:5])}{' ...' if len(assets[i]) > 5 else ''}")
        if not reg[i] and not mention[i]: L.append("  - NOT BUILT (no code mentions it)")
    L.append("\n## Source files")
    for p in sorted(files, key=lambda x: os.path.relpath(x, root)):
        t = text[p]; rel = os.path.relpath(p, root)
        names = re.findall(r"^export\s+(?:async\s+)?(?:function\*?|const|let|class)\s+(\w+)", t, re.M) or re.findall(r"^(?:async\s+)?function\s+(\w+)", t, re.M)
        L.append(f"- {rel} ({t.count(chr(10)) + 1} lines){': ' + ', '.join(names[:10]) if names else ''}{' ...' if len(names) > 10 else ''}")
    out = "\n".join(L) + "\n"
    open(os.path.join(dl, "map.md"), "w").write(out); print(out)


if __name__ == "__main__":
    main()
