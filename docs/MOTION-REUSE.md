<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Approximate motion reuse

Motion reuse recognizes translated source pixels and copies their existing
RGB565 representation within VRAM. It avoids scaling, sharpening, dithering and
PCIe uploads for copied interiors. Filtering and screen-anchored dithering can
look different during movement. An independent delayed work item requests an
exact repaint after 150 ms without a successful motion copy; completion also
depends on worker and upload time. Application damage is not required to finish
this refinement.

This feature is on by default but stays inactive unless its requirements are
met. It needs XRGB8888 shadow sources, RGB565 scanout, `async_updates=1`,
`backbuffer_staging=1`, and space for two scanout buffers plus two small hidden
test surfaces. It supports unscaled modes and both 2464/2560-to-2048 wide
modes. SM750LE and unsuitable layouts retain ordinary rendering. No public
Drawing Engine ioctl, native RGB565 source support, Mesa driver or 3D demo is
included.

## How reuse works

The worker freezes one mailbox generation and compares it with the source
represented by the previous committed display. Cursor displacement and the
last successful displacement, each with adjacent candidates, bound the search
to at most eighteen fast-path vectors within 256 pixels per axis. Cursor movement alone
does not authorize a copy. Sampled matches select a vector; full source-pixel
comparisons then verify every accepted run, with a minimum of 64 pixels.

When cursor hints are unavailable or do not yield a useful plan, a source-only
fallback indexes 64-pixel RGB runs in the previous image. It samples old runs
every 32 columns and two rows, then searches paired changed rows at every
column. Paired rows preserve arbitrary vertical offsets despite the sparse
index. A fixed-size index, at most 64 query rows, eight links per bucket and
eight proposed vectors bound the search. Attempts are limited to once per
50 ms; a learned vector uses the existing fast path. Hash matches are verified
against RGB pixels before voting and again by the normal copy planner. XRGB
padding bytes are ignored because they do not contribute to displayed colour.
This supports Xorg/compositors which render their own cursor and leave the DRM
hardware-cursor plane unused.

Matching runs merge into at most 1024 rectangles. Reuse needs at least 8192
physical pixels, avoiding a full-buffer seed for tiny changes. The front
buffer seeds the backbuffer; verified matching interiors are copied from front
to back at their new physical coordinates. Remaining changes, uncovered areas
and filtering margins use ordinary conversion and uploads. Presentation uses
the existing vblank-synchronized flip. Copies never overlap within one surface.
Rational displacement retains its fractional remainder across successive moves.

The CPU output snapshot follows the actual copied and uploaded pixels. A dirty
flag conservatively treats the complete output as needing refinement, so copies
outside the latest damage and repeated approximate moves cannot escape repair.
Refinement converts the latest source without unchanged-source suppression.
Unrelated clock/widget changes do not postpone its deadline.

Each active mode runs a small offscreen engine check before reuse. The check
tests a final pixel, a complete 64x8 rectangle, and a subrectangle surrounded by
sentinels. It neither changes the visible frame nor measures throughput. A
failed check disables reuse. Recoverable engine failures revert to exact
uploads. A reset that cannot establish idle blocks uploads until successful
hardware reinitialization, rather than racing a possibly active engine.

Only rows inside the reported damage are copied, compared and searched. Damage
too small for a worthwhile copy goes straight to the ordinary upload path.

## Controls and observation

Supply `sm750hdmidrm.motion_reuse=0` at load to turn it off, or build with
`SM750_DRM_DEFAULT_MOTION_REUSE=0` to change the default. The parameter is
writable through `/sys/module/sm750hdmidrm/parameters/motion_reuse`; writing
`N` stops further reuse and leaves the independent exact refinement scheduled.

The PCI device's read-only `motion_stats` attribute reports:

- `requested`, `tested`, `failed`, `blocked`, and `approximate` state;
- `reused_pixels`, counting motion rectangles rather than front-to-back seeds;
- `uploaded_bytes`, counting requested CPU/DMA uploads, including mirrored
  recovery copies but excluding VRAM-to-VRAM copies;
- completed `refinements` and `fallbacks`;
- `content_searches` and `content_proposals`, showing whether the source-only
  fallback ran and found candidate vectors. These do not themselves prove a
  successful copy; `reused_pixels` records accepted copies.

For example, locate the device with PCI ID `126f:0750` and read its
`/sys/bus/pci/devices/PCI_ADDRESS/motion_stats` file. This needs no benchmark,
logging loop or synthetic desktop activity. These counters establish whether
reuse occurs; they do not by themselves establish a latency or frame-rate win.
