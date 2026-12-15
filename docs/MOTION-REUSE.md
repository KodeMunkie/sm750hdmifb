<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Approximate motion reuse

The optional `motion_reuse=1` path recognizes translated source pixels and
copies their existing RGB565 representation within VRAM. It avoids scaling,
sharpening, dithering and PCIe uploads for copied interiors. Filtering and
screen-anchored dithering can look different during movement. An independent
delayed work item requests an exact repaint after 150 ms without a successful
motion copy; completion also depends on worker and upload time. Application
damage is not required to finish this refinement.

This feature is off by default. It needs XRGB8888 shadow sources, RGB565
scanout, `async_updates=1`, `double_shadow=1`, `backbuffer_staging=1`, and space
for two scanout buffers plus two small hidden test surfaces. It supports
unscaled modes and both 2464/2560-to-2048 wide modes. SM750LE and unsuitable
layouts retain ordinary rendering. No public Drawing Engine ioctl, native
RGB565 source support, Mesa driver or 3D demo is introduced by this branch.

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

## Controls and observation

Supply `sm750hdmidrm.motion_reuse=1` at load, or build with
`SM750_DRM_DEFAULT_MOTION_REUSE=1` for an explicitly enabled local candidate.
The ordinary package build remains disabled by default. The parameter is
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

## One logout deployment

Build and run `make check` in an isolated source copy outside synced source
directories. The installer takes an already validated module; it never builds
or runs a desktop benchmark. Its interface is:

```sh
pkexec python3 tools/install-on-logout.py --arm /absolute/path/to/candidate.ko \
  --uid "$(id -u)" --session "$XDG_SESSION_ID" --sha256 CANDIDATE_SHA256
```

It verifies the running kernel and candidate hash, preserves all loaded module
parameters, installs only that kernel's module and updates its initramfs.
The enabled local build avoids adding a boot parameter unsupported by other
installed kernels. Future DKMS rebuilds use their own source/defaults; this is
a current-kernel deployment, not a replacement of every DKMS source tree.

A root-owned snapshot and explicit original module backup live under
`/var/lib/sm750-motion-reuse`. Artifact registrations go to the original
desktop user's persistent Codex temporary-artifact registry. One systemd
worker, `sm750-motion-reuse-logout.service`, waits for the original desktop to
end. An inactive session in logind’s `closing` state counts as logged out, even
when background processes keep its session scope alive. If a replacement user
session is already present it defers activation. Shutdown/startup states also
defer activation rather than restarting the display manager.
Otherwise it reloads at the greeter and verifies the candidate identity,
enabled option and hidden engine check. Failed activation restores the
explicit original backup. A new user session prevents disruptive rollback.

Log out when convenient and wait for the login screen to return. The snapshot's
`status.json` and the service journal record activation or rollback. Retain the
snapshot while the deployed candidate depends on its backup.

If an older waiting installer needs replacement, `--rearm ROOT_SNAPSHOT --uid UID
--session DESKTOP_SESSION` retains its verified candidate and original backup,
snapshots the corrected installer and waits for the specified desktop to end.
`--logged-out` additionally requires no active graphical user session and can
use an existing logout window. Rearming stops only the matching pending
installer service. It does not stop the display manager until the activation
worker has independently verified that the desktop is gone.

## Work log: 31 October 2026

- Created independent `feature/approximate-motion-reuse` from main 0.5.9.
- Added bounded source-verified motion detection, disjoint VRAM copying,
  immutable source generations, snapshot tracking and independent refinement.
- Kept CPU parallelism, worker slicing, SIMD and transport tuning separate.
- Added actual-worker and register-model tests with simulated time and injected
  failures. These validate code paths, not the physical chip or performance.
- Offline compatibility checks passed for nine kernel/scanout combinations
  across installed 6.17 and 7.0 headers, including full regression runs for
  each dithered build.
- Deployment remains gated on offline checks; hardware behavior is verified
  only when the user deliberately logs out and activation runs.

- Follow-up: a logged-out session remained `closing` due to background tasks,
  so the original installer never reached activation. Corrected detection to
  accept inactive closing sessions, ignore them when checking for replacement
  desktops, and refuse display reload during shutdown. Thirteen installer
  regression cases cover these conditions and safe rearming with the original
  root-owned backup. Driver code and the validated candidate are unchanged.

## Fix log: 2 November 2026

The active 1920x1080 desktop used a software cursor: DRM showed the cursor plane
unbound, and an eight-second passive trace saw 172 eligible frames with no
cursor position and no previous motion vector. The detector therefore had no
way to bootstrap its first copy. This was not a resolution restriction.

Added the bounded source-only fallback and RGB-only matching above. Regression
tests now use actual 1280/1366/1920 physical pitches separately from the 2048-pixel
snapshot stride, alongside 2048 native and both wide modes. Software-cursor
cases keep the DRM position fixed at zero, move source content in both axes,
vary XRGB padding, verify reuse and verify the exact settled image. Synthetic
hash collisions are explicitly rejected as proof of pixel equality.

The same review also separated visible output width from padded VRAM pitch:
1366-pixel rows use a 1368-pixel memory stride. Reuse now copies and compares
only visible pixels while preserving that stride. The current 1920-pixel mode
has no such padding; its observed failure was the missing cursor hint.

## Cost fix: 12 December 2026

The worker previously copied and compared the entire source image for every
update, before the ordinary path ran, even for a one-cell text cursor. At
2464x1080 that is roughly 10.6 MB copied while holding `async_lock` (which also
stalls Xorg's DirtyFB ioctl), about 21 MB compared and a 2.2 MB memset per
update. On the live desktop reuse had not fired once, so all of that was
overhead.

The motion pass now receives the worker's damage rectangles:

- Damage whose area, scaled to output pixels, is below `SM750_MOTION_MIN_PIXELS`
  returns to the ordinary path immediately, without copying or comparing
  anything, unless an approximate frame is awaiting refinement.
- Otherwise only damaged rows are copied, compared, searched, uploaded and
  written back to the source snapshot. Rows outside the damage already equal
  the snapshot, the same invariant the ordinary path relies on. Each planner
  function skips them, and because they cannot contribute damage, scores,
  votes or plan rows, results are unchanged. Refinement still covers every row.
- Exact repair after a failure now repaints from the complete mailbox source,
  as ordinary updates do, because the motion copy holds only damaged rows.

The planner test checks that masked and unmasked results are identical with
unmasked rows poisoned. The worker test checks that small damage never touches
the motion copy, and that cursor-hinted and source-only moves reported as
partial damage reuse pixels without reading rows outside that damage. These are
offline checks, not hardware measurements.
