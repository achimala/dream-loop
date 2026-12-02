# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib"]
# ///
"""Chart ledgers: best frame match over time.

    uv run progress.py <project>/.dream-loop [--out progress.png]                one run: frame + every element
    uv run progress.py <a>/.dream-loop <b>/.dream-loop --labels A,B --out x.png  several runs overlaid (compare skill versions)
"""
import argparse, json, os, sys
from datetime import datetime
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def load(dl):
    rows = [json.loads(l) for l in open(os.path.join(dl, "ledger.jsonl")) if l.strip()]
    rows = [r for r in rows if not r["label"].startswith("synth")]
    t0 = datetime.fromisoformat(rows[0]["time"])
    for r in rows:
        r["_min"] = (datetime.fromisoformat(r["time"]) - t0).total_seconds() / 60
    return rows


def style(ax):
    ax.set_facecolor("#161616"); ax.tick_params(colors="#bbb"); ax.grid(color="#2a2a2a")
    for s in ax.spines.values():
        s.set_color("#333")


def running_best(xs, ys):
    best, bx, by = -1, [], []
    for x, y in zip(xs, ys):
        best = max(best, y); bx.append(x); by.append(best)
    return bx, by


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dl", nargs="+")
    ap.add_argument("--labels", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--plateau", action="store_true", help="print whether the best match rose >= --min-gain in the last "
                    "--window minutes; exit 0 = still converging, 3 = plateau (stop)")
    ap.add_argument("--window", type=float, default=10); ap.add_argument("--min-gain", type=float, default=0.5)
    a = ap.parse_args()
    runs = [load(d) for d in a.dl]
    if a.plateau:
        rows = runs[0]; end = rows[-1]["_min"]
        best = max(r["match"] for r in rows)
        before = [r["match"] for r in rows if r["_min"] <= end - a.window]
        if not before:
            print(f"converging: under {a.window:.0f} minutes of history (best {best:.2f})"); sys.exit(0)
        gain = best - max(before)
        if gain < a.min_gain:
            print(f"PLATEAU: best {best:.2f}, +{gain:.2f} in the last {a.window:.0f} min (< {a.min_gain}). Stop."); sys.exit(3)
        print(f"converging: best {best:.2f}, +{gain:.2f} in the last {a.window:.0f} min"); sys.exit(0)
    if len(runs) > 1:
        labels = a.labels.split(",") if a.labels else [os.path.basename(os.path.dirname(os.path.abspath(d))) for d in a.dl]
        fig, ax = plt.subplots(figsize=(11, 6)); fig.patch.set_facecolor("#111"); style(ax)
        for rows, lab, c in zip(runs, labels, ["#f0b429", "#4a90d9", "#5cc98a", "#e05d5d", "#b07de8"]):
            xs = [r["_min"] for r in rows]; ys = [r["match"] for r in rows]
            ax.scatter(xs, ys, s=8, c=c, alpha=0.35)
            bx, by = running_best(xs, ys)
            ax.plot(bx, by, color=c, lw=2.2, label=f"{lab} (best {max(ys):.1f})")
        ax.set_xlabel("minutes", color="#ddd"); ax.set_ylabel("frame match (0-100)", color="#ddd")
        ax.set_title("dream-loop runs: best frame match over time", color="#eee")
        ax.legend(facecolor="#222", labelcolor="#ddd", loc="lower right")
        out = a.out or "progress-compare.png"
    else:
        rows = runs[0]
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 9), sharex=True, gridspec_kw={"height_ratios": [1, 1.4]})
        fig.patch.set_facecolor("#111"); style(ax1); style(ax2)
        xs = [r["_min"] for r in rows]; ys = [r["match"] for r in rows]
        ax1.scatter(xs, ys, s=10, c="#4a90d9", alpha=0.5, label="every capture")
        bx, by = running_best(xs, ys)
        ax1.plot(bx, by, color="#f0b429", lw=2, label="best frame match")
        ax1.set_ylabel("match (0-100)", color="#ddd"); ax1.legend(facecolor="#222", labelcolor="#ddd", loc="lower right")
        ax1.set_title("dream-loop objective score", color="#eee")
        els = sorted({e for r in rows for e in r.get("elements", {})})
        cmap = plt.get_cmap("tab20")
        for i, e in enumerate(els):
            pts = [(r["_min"], r["elements"][e]) for r in rows if e in r.get("elements", {})]
            if pts:
                px, py = running_best(*zip(*pts))
                ax2.plot(px, py, lw=1.4, color=cmap(i % 20))
                ax2.text(px[-1] + 0.3, py[-1], e, color=cmap(i % 20), fontsize=7, va="center")
        ax2.set_ylabel("element score (running best)", color="#ddd"); ax2.set_xlabel("minutes", color="#ddd")
        out = a.out or os.path.join(a.dl[0], "progress.png")
    fig.tight_layout(); fig.savefig(out, dpi=130, facecolor=fig.get_facecolor())
    print(out)


if __name__ == "__main__":
    main()
