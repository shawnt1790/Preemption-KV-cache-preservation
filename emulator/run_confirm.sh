#!/bin/bash
# Confirmation runs before the final presentation (2026-12-01), same settings as the midterm runs:
#  1. Second seed of the 2 req/s diagnostic (none and hybrid at 0 s notice), which had 1 run each.
#  2. A third repeat of reactive at 0 s, whose 2-run median (12.1 s) sat 40% above none@0 (8.7 s)
#     even though both keep nothing.
# Usage (on kv-gpu, from the repo root): setsid nohup bash emulator/run_confirm.sh > ~/logs/confirm.log 2>&1 < /dev/null &
set -uo pipefail
cd "$(dirname "$0")/.."
source "$HOME/kv-env/bin/activate"

run() {
  local id=$1; shift
  if [ -f "results/runs/$id/summary.json" ]; then echo "skip $id"; return; fi
  echo "=== $(date +%H:%M:%S) $id"
  python emulator/preempt.py run "$@" --run-id "$id" || echo "FAILED $id"
}
run diag-none0-rate2-r2   --strategy none     --notice-s 0 --seed 2 --rate 2
run diag-hybrid0-rate2-r2 --strategy hybrid   --notice-s 0 --seed 2 --rate 2
run reactive0-r3          --strategy reactive --notice-s 0 --seed 3 --rate 4
echo "=== $(date +%H:%M:%S) confirm done"
