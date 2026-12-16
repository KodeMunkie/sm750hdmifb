<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Release notes

## 1.0.0 — First production release

The driver is now considered production ready on the supported
`SE-DP750A-HDMI` board, using the modes its monitor advertises. Modes marked
experimental or dangerous in the README still carry the same risks.

This release is optimized for everyday desktop use. Pointer movement is much
smoother, and full-screen updates are faster by default at 2048-wide output. The
DMA and batch size defaults were chosen from timings on real hardware.

- **Optimized screen updates:** repaint the whole screen only when much of it has
  changed. Desktops sometimes report a full-screen change when only the pointer
  moved, and each of those used to resend every pixel and hold up the next
  updates. In testing, pointer updates rose from 22 to 75 a second, matching the
  75 Hz screen.
- Turn DMA uploads off by default, as the CPU was faster for full-screen updates;
  see [below](#why-these-defaults). If your kernel command line or
  `/etc/modprobe.d/` sets `enable_dma=1`, remove it to use the new default.
- Add `dither_red_gain` and `dither_blue_gain` alongside `dither_green_gain`, so
  each colour can be adjusted separately. All three default to 100, meaning no
  change. Earlier versions reduced green to 94 by default; set
  `dither_green_gain=94` to keep that look.
- Stop advertising framebuffer modifiers, which could make KDE Plasma's Wayland
  session fail to create framebuffers and freeze the display. This has not been
  tested with KDE here.
- Stop listing the hardware cursor as a feature in the README and package
  description, as it does not currently work; see [below](#why-these-defaults).

### Also included: new in 0.6.0

If you are upgrading from 0.5.9 or earlier, these features are new to you too.
They arrived in 0.6.0 and are all on by default in 1.0.0:

- **Triple buffering** prepares the next full frame while the last one waits for
  the screen refresh.
- **Motion reuse** moves pixels already on the card when windows move or scroll,
  then repaints them exactly.
- **Changed pixels only:** every update is compared with the previous one, and
  only the differences are sent.
- **No forced `ShadowFB`:** the driver no longer makes Xorg keep an extra copy of
  every update.

The [0.6.0 notes](#060--triple-buffering-and-motion-reuse) have the details.

### Why these defaults

"Measured" means timed on the tested board. "By design" means it follows from how
the card or driver works, without a separate benchmark.

| Default | Why | Basis |
|---|---|---|
| `scanout_format=rgb565-bbdither` | The card's PCIe 1.1 x1 link is too slow for responsive full-screen 32-bit colour. 16-bit colour halves the data sent, and dithering keeps much of the apparent colour detail. | By design |
| `enable_dma=0` | The CPU was faster for full-screen updates, and about equal for dragging and pointer movement. | Measured; see below |
| `dma_batch_rows=16` | Only used if you turn DMA on. Tied for fastest with 32 and 64 rows. | Measured; see below |
| `shadow_dma_min_bytes=4096` | One full 2048-wide row. With DMA on, smaller updates skip the cost of setting it up. | By design |
| `triple_buffer=1` | The driver can start the next full frame without waiting for the screen to refresh. | By design; see below |
| `backbuffer_staging=1` | Full frames are prepared out of sight and shown at a screen refresh, which avoids showing half-drawn ones. | By design |
| `async_updates=1` | Applications do not wait for the slow upload, and out-of-date frames are dropped instead of queued. | By design |
| `motion_reuse=1` | Moving windows and scrolling reuse pixels already on the card instead of sending them again. | By design; a CPU saving has not been shown |
| `disable_hardware_cursor=0` | Makes no difference at present, as the hardware cursor does not work. | See below |
| `dither_*_gain=100` | Leaves colours unchanged, as the right adjustment depends on the monitor and on taste. | By design |
| `edid_only=1` | Offers only the modes the monitor says it supports. | Safety |
| `softscale_wide=0`, `sharpen=0` | Wide modes need a monitor that can stretch the picture, and sharpening is meant for those modes. | Safety and picture quality |

All timings below are from a 2464x1080 desktop at 75 Hz, scaled to 2048x1080
output, with the CPU at full speed.

**DMA.** The CPU took about 40% less time to send a full screen. For everyday
movement, the two were close enough to call a tie:

| | DMA on (16 rows) | DMA off |
|---|---|---|
| Full-screen upload, typical | 90.6 ms | **54.6 ms** |
| Dragging a window, updates per second | 58 | 59 |
| Dragging a window, typical delay | 9.0 ms | 7.4 ms |
| Dragging a window, worst delay | 126 ms | 89 ms |
| Moving the pointer, updates per second | 75 | 75 |
| Moving the pointer, worst delay | 12 ms | 12 ms |

The upload figures come from about 390 frames with DMA on and 490 with it off. The
movement figures come from one run per setting, with 30 seconds of dragging and 30
of pointer movement.

CPU uploads depend on CPU speed: with the CPU held at 1.2 GHz, they took about
104 ms. DMA was not timed at that speed, so it may be worth trying on a slow or
power-saving CPU. It is kept as an option for that reason, and for boards where
DMA interrupts work.

**Batch size.** This only matters with DMA on. Each size was timed in four rounds
over two sessions, for full-screen uploads:

| Rows per batch | Typical upload |
|---|---|
| 4 | 93.8 ms |
| 8 | 91.5 ms |
| **16 (default)** | **90.6 ms** |
| 32 | 90.2 ms |
| 64 | 90.9 ms |
| 96 | 92.5 ms |
| 128 | 94.0 ms |

Sizes from 16 to 64 are effectively tied: the same size varied more between rounds
than these sizes differ from each other. Very small and very large batches were
slightly slower. 16 was already the default, so it stays. See the
[DMA batch comparison](STAGING-BENCHMARK.md) for the method.

**Triple buffering.** With two buffers, the driver must wait for the screen to
refresh before it can start the next full frame. A third buffer removes that wait.
The costs are more of the card's memory and, under constant load, up to one
refresh of extra delay. It felt slightly smoother on the tested board. It is
skipped if three buffers do not fit. Set `triple_buffer=0` if full-screen changes
feel delayed.

**Hardware cursor.** The card can draw the pointer itself, but this does not work
with the driver at present. The driver tells Linux that the smallest image it
accepts is 320x200, so Linux rejects the 64x64 pointer image and the desktop draws
the pointer instead. It has been left that way for this release because:

- The card's pointer can only use three colours, so ordinary pointers would lose
  their smooth edges and shading.
- It has never been seen working on real hardware, so enabling it would add an
  untested feature to a production release.

The cost is that each pointer movement is a screen update, so the pointer can still
lag while the driver is busy with a large change. Ordinary pointer movement now
keeps up with the screen, as described above.

**Kernels >= 7.1 are untested.** This release was built and checked offline
against the kernels listed for it in [Testing and recovery](TESTING.md).

## 0.6.0 — Triple buffering and motion reuse

- Prepare the next full frame in a third buffer while the last one waits for
  the screen refresh. `triple_buffer` is on by default and can be changed while
  the driver is running.
- Add motion reuse, which moves already-uploaded pixels inside the
  card's memory when windows move or scroll, then repaints them exactly. It is
  on by default in the RGB565 modes; see [motion reuse](MOTION-REUSE.md).
- Always compare each update with the previous one and send only the pixels that
  changed. This uses about 16 MiB of system memory.
- Stop forcing Xorg's `ShadowFB` on. In the shadow scanout modes, including the
  default, it only added an extra copy of every update. Remove
  `Option "ShadowFB" "true"` from any Xorg configuration you wrote yourself.
- Use the documented DMA1 interrupt bit. Interrupts still do not reach the CPU
  on the tested board, so the driver polls there as before. If they do arrive,
  rows narrower than 2048 pixels can also use DMA.
- Add performance tuning advice to the README.

Upgrading from 0.5.9 needs no configuration changes. On the tested board,
1920x1080 and 2048x1080 have worked well. Update rates and CPU use have
not been benchmarked against 0.5.9.

**Kernels >= 7.1 are untested.** This release was built and checked offline
against the kernels listed for it in [Testing and recovery](TESTING.md).

## 0.5.9 — Newer kernel support

- Add compatibility with newer Linux kernel interfaces through the current
  7.4 development code, including the 7.2 atomic transaction rename and the
  state-creation callbacks needed after removal of the old CRTC reset API.
- Preserve compatibility with the existing Linux 6.17 and 7.0 interfaces.
- **Kernels >= 7.1 are untested.** Offline build and regression checks passed
  against 7.1, 7.2, 7.3-rc3 and a 7.4 merge-window snapshot; these results do
  not establish boot or runtime behavior. Final 7.4 requires another build
  check when it is released.

The offline validation matrix and hardware verification steps are documented
in [Testing and recovery](TESTING.md).
