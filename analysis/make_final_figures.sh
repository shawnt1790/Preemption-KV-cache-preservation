#!/usr/bin/env bash
# Builds every final figure from Person A's runs in one command.
# Run from the repo root:
#   bash analysis/make_final_figures.sh              # high-reuse runs (default)
#   bash analysis/make_final_figures.sh sharegpt     # another workload, see WORKLOAD below
#
# When the final runs land, only the NAMES section should need editing.
set -euo pipefail

# ---------------- NAMES: edit these to match Person A's run folders ----------------
R=results/runs                 # where the run folders are
REP=r1                         # which repeat to plot (tables use the average of all repeats)
WORKLOAD=${1:-}                # optional prefix, e.g. "sharegpt" -> folders "sharegpt-none0-r1"
OUT=figures/final${WORKLOAD:+/$WORKLOAD}

# folder name for each strategy at each notice length ("none" at 30 s is called "none")
name() {  # usage: name <strategy> <notice>
  local s=$1 n=$2 base
  case "$s:$n" in
    none:30)          base=none ;;
    write-through:30) base=write-through ;;
    *)                base=$s$n ;;
  esac
  echo "$R/${WORKLOAD:+$WORKLOAD-}$base-$REP"
}
STEADY_NONE=$R/steady-none-$REP
STEADY_WT=$R/steady-write-through-$REP
STEADY_HYBRID=$R/steady-hybrid-$REP
BANDWIDTH_MBPS=710             # measured store write bandwidth
HYBRID_N=8
# ------------------------------------------------------------------------------------

mkdir -p "$OUT"

# 1-3) TTFT across a preemption, one figure per notice length (skips missing notice lengths)
for n in 0 30 120; do
  args=()
  for pair in "No preservation:none" "Write-through:write-through" \
              "Reactive flush:reactive" "Hybrid:hybrid"; do
    label=${pair%%:*}; s=${pair##*:}
    d=$(name "$s" "$n")
    [ -d "$d" ] && args+=(--run "$label=$d/requests.csv,$d/events.json")
  done
  if [ ${#args[@]} -eq 0 ]; then
    echo "skip ttft_${n}s: no runs found for ${n} s notice"
    continue
  fi
  python analysis/plots.py ttft "${args[@]}" \
    --xmin -60 --xmax 240 --bin-s 10 --title "TTFT across a preemption, ${n} s notice" \
    --out "$OUT/ttft_${n}s.png"
done

# 4) Share of the hot cache preserved vs. notice length
H0=$(name hybrid 0)
T_NOTICE=$(python -c "import json; print(json.load(open('$H0/events.json'))['t_notice'])")
python analysis/plots.py preserved --log "$H0/requests.csv" --t-notice "$T_NOTICE" \
  --bandwidth-mbps $BANDWIDTH_MBPS --hybrid-n $HYBRID_N \
  --title "Share of the hot cache preserved vs. notice length" \
  --out "$OUT/preserved.png"

# 5) Steady-state overhead (60 s warm-up + 240 s window, same as the emulator)
python analysis/plots.py overhead --warmup-s 60 --measure-s 240 \
  --run "No preservation=$STEADY_NONE/requests.csv" \
  --run "Write-through=$STEADY_WT/requests.csv" \
  --run "Hybrid=$STEADY_HYBRID/requests.csv" \
  --out "$OUT/overhead.png"

# 6) Cost per 1M tokens vs. preemption rate (reads all repeats in $R)
python analysis/cost_model.py --runs "$R" --out "$OUT/cost.png"

echo "done: figures in $OUT/"