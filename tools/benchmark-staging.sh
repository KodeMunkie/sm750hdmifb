#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# With DMA on, compare batch sizes. With DMA off, time CPU uploads instead.
set -euo pipefail
test "$EUID" -eq 0
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
parameters=/sys/module/sm750hdmidrm/parameters
test -w "$parameters/dma_batch_rows"
test "$(cat "$parameters/backbuffer_staging")" = Y
desktop_display=${1:-:0}
desktop_auth=${2:-$HOME/.Xauthority}
test -r "$desktop_auth"
desktop_user=${3:-$(stat -c %U "$desktop_auth")}
if [[ $(cat "$parameters/enable_dma") = Y && $(cat "$parameters/disable_dma") = N ]]; then
 phases=(4 8 16 32 64 96 128 128 96 64 32 16 8 4)
else
 phases=(cpu cpu cpu cpu)
fi
output=$(mktemp -d "${TMPDIR:-/tmp}/sm750-batch-benchmark-XXXXXX")
chmod 0755 "$output"
old_timing=$(cat "$parameters/staging_timing")
old_rows=$(cat "$parameters/dma_batch_rows")
old_motion=$(cat "$parameters/motion_reuse")
# A slow CPU clock can double upload times, so time everything at full speed.
governors=(/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor)
old_governor=
if [[ -w ${governors[0]} ]]; then
 old_governor=$(cat "${governors[0]}")
fi
set_governor() {
 local file
 for file in "${governors[@]}"; do
  printf '%s\n' "$1" >"$file"
 done
}
cleanup() {
 if [[ -n $old_governor ]]; then
  set_governor "$old_governor"
 fi
 printf '%s\n' "$old_rows" >"$parameters/dma_batch_rows"
 printf '%s\n' "$old_motion" >"$parameters/motion_reuse"
 printf '%s\n' "$old_timing" >"$parameters/staging_timing"
 chmod -R a+rX "$output"
}
trap cleanup EXIT
# The alternating checkerboard looks like movement, which would be copied on the
# card instead of uploaded.
printf 'N\n' >"$parameters/motion_reuse"
if [[ -n $old_governor ]]; then
 set_governor performance
fi
printf 'Y\n' >"$parameters/staging_timing"
phase=0
for rows in "${phases[@]}"; do
 phase=$((phase + 1))
 if [[ $rows != cpu ]]; then
  printf '%s\n' "$rows" >"$parameters/dma_batch_rows"
 fi
 sleep 1
 # journalctl accepts an epoch timestamp with a dot, independent of locale.
 since=@$(date +%s.%6N)
 echo "Phase $phase/${#phases[@]}: $rows. Press any key in the pattern window to abort."
 echo "phase $phase $rows load $(cat /proc/loadavg)" >>"$output/load.txt"
 runuser -u "$desktop_user" -- env DISPLAY="$desktop_display" XAUTHORITY="$desktop_auth" \
  "$project/tools/staging-pattern"
 sleep 1
 journalctl -k --since "$since" --no-pager >"$output/phase-${phase}-${rows}.log"
 if [[ -n $old_governor ]] && grep -qvx performance "${governors[@]}"; then
  echo 'Something else changed the CPU governor; aborting comparison.' >&2
  exit 1
 fi
 if grep -Eq 'flip timed out|DMA1 shadow upload timed out' "$output/phase-${phase}-${rows}.log"; then
  echo 'Driver timeout encountered; aborting comparison.' >&2
  exit 1
 fi
done
python3 "$project/tools/staging-results.py" "$output" | tee "$output/results.txt"
echo "Capture directory: $output"
