#!/usr/bin/env python3
"""Cost model: $ per 1M output tokens vs. preemption rate, per strategy (Person B).

Idea
----
A spot GPU is cheaper per hour, but every preemption costs you time:
  D  downtime: kill -> replacement ready, nothing is served (same for all strategies)
  R  slow recovery: after restart, requests miss the TTFT SLO until the cache is warm
     again. Measured per strategy from the runs; this is what preservation saves.
Preservation strategies also pay for storage (c, $/hour).

Only "good" tokens count (requests that meet the TTFT SLO), so

    cost per 1M tokens = 1e6 * (p + c) / ( X * [ 3600*(1 - o) - r*(D + R) ] )

  p  GPU price, $/hour (spot or on-demand)
  c  storage price, $/hour, for the bytes the strategy keeps in the store
  X  output tokens/s in steady state
  o  steady-state throughput overhead (measured ~0: LMCache writes asynchronously)
  r  preemptions per hour (the x-axis)

Inputs measured from the runs in results/runs/<config>-r1, -r2:
  D, R per strategy and notice length; X from steady-none-r1; storage bytes from steady-*-r1.

Storage pricing assumption: you pay per GB-hour for the bytes you actually keep
(Memorystore Basic rate used as the price). Write-through keeps everything all the time,
hybrid keeps its hot set all the time, reactive keeps data only from notice until the
replacement has reloaded it (minutes per preemption).

Usage
  python analysis/cost_model.py --runs results/runs --out figures/final/cost.png

Writes cost.png (two panels: 0 s and 30 s notice) and cost.csv (inputs + table).
Requires: pip install matplotlib numpy
"""
import argparse
import csv
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

# ---------- prices (us-central1, checked 2026-11-22) ----------
GPU_SPOT = 0.5108        # g2-standard-8 (1x L4), $/hour, spot
GPU_ON_DEMAND = 0.8536   # g2-standard-8 (1x L4), $/hour, on-demand
STORE_GB_HOUR = 0.023    # Memorystore for Redis Basic, 11-35 GiB tier, $/GiB-hour

STRATEGIES = ["No preservation", "Write-through", "Reactive flush", "Hybrid"]
COLORS = {"No preservation": "#2a78d6", "Write-through": "#eb6834",
          "Reactive flush": "#1baf7a", "Hybrid": "#eda100", "On-demand": "#52514e"}
INK, INK_2, GRID, SURFACE = "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"

# run folder prefix for each (strategy, notice)
CONFIGS = {
    0:  {"No preservation": "none0", "Write-through": "write-through0",
         "Reactive flush": "reactive0", "Hybrid": "hybrid0"},
    30: {"No preservation": "none", "Write-through": "write-through",
         "Reactive flush": "reactive30", "Hybrid": "hybrid30"},
}
STEADY = {"No preservation": "steady-none-r1", "Write-through": "steady-write-through-r1",
          "Hybrid": "steady-hybrid-r1"}


def load(run_dir):
    with open(os.path.join(run_dir, "summary.json")) as f:
        summary = json.load(f)
    with open(os.path.join(run_dir, "events.json")) as f:
        events = json.load(f)
    rows = []
    with open(os.path.join(run_dir, "requests.csv")) as f:
        for r in csv.DictReader(f):
            if r["status"] == "ok" and r["ttft_s"]:
                rows.append((float(r["send_wall"]), float(r["ttft_s"])))
    return summary, events, rows


def slow_recovery_s(events, rows, rate, slo_s, window_s):
    """Seconds of service lost to slow TTFT after the replacement is ready.

    Count requests sent in [t_ready, t_ready + window] that miss the SLO, subtract the
    miss rate seen before the notice (normal tail latency), and divide by the request
    rate to turn 'extra missed requests' into 'seconds of lost service'."""
    # baseline = the 120 s just before the notice (the run's start is a cold warm-up)
    before = [t for s, t in rows if events["t_notice"] - 120 <= s < events["t_notice"]]
    base_miss = sum(t > slo_s for t in before) / max(len(before), 1)
    after = [t for s, t in rows if events["t_ready"] <= s < events["t_ready"] + window_s]
    extra = sum(t > slo_s for t in after) - base_miss * len(after)
    return max(extra, 0.0) / rate


def measure(runs, slo_s, window_s):
    """Average D and R over the repeats of each config."""
    out = {}
    for notice, cfg in CONFIGS.items():
        for strat, prefix in cfg.items():
            Ds, Rs = [], []
            for rep in ("r1", "r2"):
                d = os.path.join(runs, f"{prefix}-{rep}")
                if not os.path.isdir(d):
                    continue
                s, ev, rows = load(d)
                Ds.append(s.get("downtime_s", ev["t_ready"] - ev["t_kill"]))
                Rs.append(slow_recovery_s(ev, rows, s.get("rate", 4.0), slo_s, window_s))
            if Ds:
                out[(notice, strat)] = (float(np.mean(Ds)), float(np.mean(Rs)), len(Ds))
    return out


def storage_per_hour(strat, steady_bytes, flush_bytes, r, hold_s):
    gib = 1024 ** 3
    if strat == "Write-through":
        return steady_bytes["Write-through"] / gib * STORE_GB_HOUR
    if strat == "Hybrid":
        # hot set always kept + extra flushed bytes held for hold_s per preemption
        always = steady_bytes["Hybrid"] / gib * STORE_GB_HOUR
        return always + r * (flush_bytes / gib) * STORE_GB_HOUR * hold_s / 3600
    if strat == "Reactive flush":
        return r * (flush_bytes / gib) * STORE_GB_HOUR * hold_s / 3600
    return 0.0


def cost_per_m(p, c, X, r, D, R, o=0.0):
    good_s = 3600 * (1 - o) - r * (D + R)
    return np.where(good_s > 0, 1e6 * (p + c) / (X * np.maximum(good_s, 1e-9)), np.nan)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", default="results/runs")
    ap.add_argument("--out", default="figures/final/cost.png")
    ap.add_argument("--slo-s", type=float, default=1.0, help="TTFT SLO in seconds")
    ap.add_argument("--window-s", type=float, default=180, help="post-restart window to scan")
    ap.add_argument("--max-rate", type=float, default=6.0, help="max preemptions/hour on x-axis")
    args = ap.parse_args()

    meas = measure(args.runs, args.slo_s, args.window_s)
    # Restart time does not depend on the strategy, so use one pooled D for all of them
    # (per-config averages differ only by run-to-run noise).
    D_all = float(np.mean([v[0] for v in meas.values()]))
    meas = {k: (D_all, R, n) for k, (D, R, n) in meas.items()}

    with open(os.path.join(args.runs, STEADY["No preservation"], "summary.json")) as f:
        X = json.load(f)["throughput_tok_s"]
    steady_bytes = {}
    for strat, d in STEADY.items():
        with open(os.path.join(args.runs, d, "summary.json")) as f:
            steady_bytes[strat] = json.load(f)["storage_bytes"]
    with open(os.path.join(args.runs, "none-r1", "summary.json")) as f:
        flush_bytes = json.load(f)["storage_at_notice_bytes"]  # whole working set

    rates = np.linspace(0, args.max_rate, 121)
    plt.rcParams.update({
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
        "axes.edgecolor": GRID, "axes.labelcolor": INK_2, "xtick.color": INK_2,
        "ytick.color": INK_2, "text.color": INK, "axes.grid": True, "grid.color": GRID,
        "axes.spines.top": False, "axes.spines.right": False, "font.size": 11,
        "axes.titlesize": 13, "axes.titleweight": "bold", "axes.titlelocation": "left"})
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.8), sharey=True)

    table = []
    od = 1e6 * GPU_ON_DEMAND / (X * 3600)
    for ax, notice in zip(axes, (0, 30)):
        ax.axhline(od, color=COLORS["On-demand"], ls="--", lw=1.5, label="On-demand (no preemption)")
        for strat in STRATEGIES:
            if (notice, strat) not in meas:
                continue
            D, R, n = meas[(notice, strat)]
            hold_s = D + R + 60  # data held from notice until reloaded
            c = np.array([storage_per_hour(strat, steady_bytes, flush_bytes, r, hold_s)
                          for r in rates])
            y = cost_per_m(GPU_SPOT, c, X, rates, D, R)
            ax.plot(rates, y, color=COLORS[strat], lw=2.2, label=strat)
            for r in (0, 1, 2, 4):
                cr = storage_per_hour(strat, steady_bytes, flush_bytes, r, hold_s)
                table.append({"notice_s": notice, "strategy": strat, "runs": n,
                              "downtime_D_s": round(D, 1), "slow_recovery_R_s": round(R, 1),
                              "preemptions_per_h": r, "storage_usd_h": round(cr, 4),
                              "usd_per_1M_tokens": round(float(cost_per_m(
                                  GPU_SPOT, cr, X, r, D, R)), 4)})
        ax.set_title(f"{notice} s notice")
        ax.set_xlabel("Preemptions per hour")
    axes[0].set_ylabel("$ per 1M output tokens (SLO-meeting)")
    axes[0].legend(frameon=False, fontsize=9, loc="upper left")
    fig.text(0.01, -0.02, f"Spot ${GPU_SPOT}/h, on-demand ${GPU_ON_DEMAND}/h (g2-standard-8, "
             f"us-central1); store ${STORE_GB_HOUR}/GiB-h; X = {X:.0f} tok/s; "
             f"TTFT SLO {args.slo_s:g} s.", fontsize=9, color=INK_2)
    fig.tight_layout()
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    fig.savefig(args.out, dpi=200, bbox_inches="tight")

    csv_path = os.path.splitext(args.out)[0] + ".csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0].keys()))
        w.writeheader()
        w.writerows(table)
    table.append({"on_demand_usd_per_1M_tokens": round(od, 4)})
    print(f"X = {X:.1f} tok/s, on-demand = ${od:.3f}/1M tokens")
    for t in table[:-1]:
        print(t)
    print(f"wrote {args.out} and {csv_path}")


if __name__ == "__main__":
    main()