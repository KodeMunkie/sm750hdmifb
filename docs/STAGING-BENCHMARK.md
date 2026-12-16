# DMA batch comparison

Build with `make check staging-benchmark` and load the candidate module after a
normal desktop logout. Only the current kernel needs to change. The default is
sixteen rows, with two coherent buffers each reserving room for 128 rows.

DMA is off by default, so load the module with `enable_dma=1` to compare batch
sizes. With DMA off, the same script times CPU uploads in four phases instead.

From a graphical desktop terminal in the repository root run:

```sh
pkexec /bin/bash tools/benchmark-staging.sh "$DISPLAY" "$HOME/.Xauthority"
```

The ordinary X11 window requests fullscreen through the window manager. It
alternates the same two checkerboard images 44 times per phase, paced at 250 ms.
Press any key in that window to abort. The fourteen phases compare 4, 8, 16, 32,
64, 96 and 128 rows, then repeat in reverse to reduce ordering effects. Allow
about three and a half minutes and leave the benchmark window visible.

The script turns motion reuse off and runs the CPU at full speed while it works,
then restores your settings. It stops if something else changes the CPU governor.

To compare DMA with the CPU, run it once with each setting, then give both capture
directories to `tools/staging-results.py`.

`upload_us` measures conversion, snapshot updates, CPU staging copies, DMA
submission and completion, starting before conversion and ending after the
final DMA drain. `flip_us` measures presentation separately, including acquiring
the mode lock and waiting for the pending-flip bit to clear. Neither metric is
the application's latency or the desktop compositor's rendering time.

Only exact full-frame staged updates emit timing records. The analyser requires
at least 30 successful full-frame DMA samples in every phase, discards the first
four warmup samples and reports median/p95 upload times. A compositor that
reports split partial damage can make the result UNVERIFIED; do not infer an
optimal batch size from an incomplete run. Check that both directions agree and
repeat before treating a small median difference as a performance win. Kernel
logging is enabled only for the measurement and happens after the sampled times.

The dated capture directory under `/tmp` (or `$TMPDIR`) retains each phase log
and the summary. No default configuration is changed based on the result.

This comparison targets the 2048-pixel RGB565 physical scanout (4096-byte rows),
including the 2464/2560 logical softscale modes. The analyser checks that each
frame's batch count matches the selected size, including its shorter final
batch. Other scanout widths can bypass row batching and will be rejected.

## Results

The 1.0.0 results and the reasons for the defaults are in the
[release notes](RELEASE-NOTES.md#why-these-defaults). Sizes from 16 to 64 rows were
effectively tied at about 90 ms, against 54.6 ms for CPU uploads.

Earlier versions were timed without recording the CPU speed. In those runs, mean
upload plus flip time was 96.465 ms at 16 rows and 96.530 ms at eight.
