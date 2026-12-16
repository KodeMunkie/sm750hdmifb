<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Release notes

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
