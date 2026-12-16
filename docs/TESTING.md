<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Testing and recovery

## Offline checks

`make check` builds the module for the running kernel and runs metadata, mode,
dither, softscale, sharpening, cursor, DMA, changed-region, Xorg and packaging
checks. DRM documentation calls a reported changed screen region "damage";
this means pixels needing refresh, not corruption or physical damage.
It does not install or load the resulting module.

`make check-all-kernels` repeats module builds for all supported installed
kernel-header trees and all three scanout defaults. The dithered RGB565 build
runs the full regression suite on each kernel; the other two defaults receive
module metadata and compiler-flag checks.

To include downloaded headers without installing a kernel, unpack both the
common and generic header packages into the same directory, then pass the
generic build directories explicitly:

```sh
CC=/path/to/gcc-15 JOBS=12 ./tests/build-all-kernels.sh \
    /path/to/unpacked/usr/src/linux-headers-VERSION-generic \
    /lib/modules/$(uname -r)/build
```

Use a compiler supported by the target headers. Run builds and packaging in an
isolated copy outside any source-only synced checkout; the scripts write build
outputs into that copy. Run `make KDIR=/path/to/headers check` there for the full
regression suite. No command above installs or loads the resulting module.

`./build-package.sh` creates the DKMS package and source archive. Run
`tests/audit-release.sh` afterward to produce the final audit report.

### 1.0.0 offline validation (2026-12-16)

Ubuntu 6.17.0-42 headers were built with all three scanout defaults. The full
regression suite, the package build and the release audit passed. Other kernels
were not rebuilt for this release.

On hardware, 1.0.0 has been run on Linux 6.17 at 2464x1080 with DMA on and off,
including timed window dragging and pointer movement.
The KDE Wayland fix and the separate red and blue adjustment have not been tested
on hardware.

### 0.6.0 offline validation (2026-12-16)

Ubuntu 6.17.0-42 and 7.0.0-42 headers were built with all three scanout
defaults, and the full regression suite passed on both for the dithered build.
The package build and release audit also passed. The other headers in the 0.5.9
matrix below were not rebuilt for this release.

On hardware, the new features have been used on Linux 6.17 at 1920x1080 and
2048x1080. They have not been run on 7.0.

### 0.5.9 offline validation (2026-10-28)

**Kernels >= 7.1 are untested.** The results below cover offline compilation
and regression checks, not boot or runtime validation on those kernels.

The offline matrix includes these header trees and all three scanout defaults:

| Kernel headers | Purpose |
|---|---|
| Ubuntu 6.17.0-42 | Minimum supported series |
| Mainline 6.18.0-061800 | Current upstream LTS baseline |
| Ubuntu 7.0.0-38 and 7.0.0-42 | Existing distro kernel interfaces |
| Mainline 7.1.0-070100 | Last atomic-state transaction interface |
| Mainline 7.2.0-070200 | Renamed `drm_atomic_commit` transaction interface |
| Mainline 7.3.0-070300rc3 | New CRTC/connector state-creation callbacks |
| Daily 7.3.0-070300daily20261028 | 7.4 merge-window CRTC/plane reset removal |

The daily snapshot still reports version 7.3 because 7.4-rc1 has not been
tagged. It exercises the merged 7.4 DRM changes, but is not a final 7.4 release.
Repeat the matrix when 7.4-rc1 and final 7.4 headers become available. These
checks do not establish display, DMA, suspend or hotplug behavior on hardware;
that still needs the hardware verification below.

## Motion reuse checks

The offline suite includes a source-pixel motion planner and executes the actual
motion worker against simulated framebuffer memory and time. Cases cover
settling without new application damage, runtime disable, generations arriving
mid-update, snapshot ownership, copy/flip failures and shutdown. A separate
register model executes the actual private DE programming and offscreen check,
including edge-pixel corruption and reset failure. Address/undefined-behavior
sanitizers cover both executable models. Run them outside a tracing sandbox
when its restrictions prevent LeakSanitizer from inspecting threads.

These are correctness tests, not GPU benchmarks. No test loads a module or
manipulates the active desktop. See [motion reuse](MOTION-REUSE.md) for how
it works and how to turn it off.

## Hardware verification

After a deliberate package installation and reboot, verify:

```sh
lspci -nnk -d 126f:0750
modinfo sm750hdmidrm
xrandr --current
journalctl -b -k | grep -i sm750
```

Check login, logout, mode changes, cursor movement, window movement, partial
clock-widget updates, suspend/resume and a cold boot. Test full-screen updates
in both RGB565 dither and XRGB8888 before calling a build validated.

## Recovery

Keep remote access or another display adapter. Remove experimental kernel
arguments and run `sudo update-grub` if a mode is unstable. To remove the
package from a remote shell:

```sh
sudo apt remove sm750hdmifb
sudo update-initramfs -u
sudo reboot
```

Removal restores only predecessor files previously renamed by this package.
No timer, rollback service or display-manager restart service is installed.
