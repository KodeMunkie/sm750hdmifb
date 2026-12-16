<!-- SPDX-License-Identifier: GPL-2.0-only -->
# SM750 HDMI DRM Driver

**Get a smoother, sharper desktop from the cheap single-HDMI `SE-DP750A-HDMI`
PCIe card on Linux, including on ultrawide monitors.**

<a href="docs/images/desktop-2560x1080-physical.jpg"><img src="docs/images/desktop-2560x1080-physical.jpg" alt="A Linux desktop from the SM750 card filling a 2560x1080 ultrawide monitor" width="100%"></a>

*A 2560x1080 ultrawide monitor running from this card at 75 Hz.*

## What you get

- **Ultrawide support.** The card can only output 2048 pixels across. The driver
  can squeeze a wider desktop to fit, and your monitor stretches it back out.
- **Smoother window dragging and scrolling.** Anything already on screen is moved
  inside the card instead of being sent again.
- **Less waiting on a slow card.** Only the parts of the screen that changed are
  sent.
- **Good colour using half the data.** A fine dot pattern, called dithering,
  hides most of the colour lost by sending 16-bit colour instead of 32-bit.
- **Smoother full-screen video.** The next frame is prepared while the current
  one waits to be shown.
- **Little to set up.** It uses the modes your monitor advertises, and DKMS
  rebuilds it when you install a new kernel.

These are all on by default except ultrawide support, which you
[turn on yourself](#ultrawide-scaling).

### How ultrawide works

| 1. Your desktop | 2. Squeezed to fit the card | 3. Stretched by the monitor |
|:---:|:---:|:---:|
| <a href="docs/images/desktop-2464x1080-logical.png"><img src="docs/images/desktop-2464x1080-logical.png" alt="The original 2464x1080 desktop" width="250"></a> | <a href="docs/images/desktop-2048x1080-scanout.png"><img src="docs/images/desktop-2048x1080-scanout.png" alt="The same desktop squeezed to 2048x1080" width="208"></a> | <a href="docs/images/desktop-2560x1080-physical.jpg"><img src="docs/images/desktop-2560x1080-physical.jpg" alt="The monitor stretching the picture across its 2560x1080 panel" width="250"></a> |
| 2464x1080 | 2048x1080 | 2560x1080 |

The middle picture is meant to look squashed. Your monitor needs a setting that
stretches the picture to fill the screen, often called **Full Wide** or
**Stretch**. Click a picture to see it full size.

### Good to know

- **It only supports this one card.** [Check yours](#is-my-card-supported) before
  installing.
- **There is no 3D acceleration.** Your CPU draws everything, so games are not a
  good fit and full-screen video can drop frames.
- **The hardware cursor does not work.** Your desktop draws the mouse pointer
  itself instead, so it looks normal but may lag when the computer is busy.
  [Why](#hardware-cursor).

> **Production ready** for the one SM750 board described below, using the modes
> its monitor advertises. Optional modes are still experimental: they can exceed
> published GPU or monitor clock limits and may produce no signal, distortion,
> or an unstable display. Keep SSH or another recovery route available when
> trying non-EDID modes.

## Is my card supported?

The tested board is sold or marked as `SE-DP750A-HDMI` and has all of these:

- Silicon Motion `SM750G10-AC`, revision A1
- PCI ID `126f:0750`
- Silicon Image/Lattice `SiI9024ACNU` HDMI transmitter
- 16 MiB display memory
- One HDMI output

The PCI ID alone is not enough. Other SM750 cards may use VGA, a different
transmitter, or different GPIO wiring and are not currently supported.

## Install

Ubuntu 24.04 and Linux Mint 22 users can build a DKMS package locally:

```sh
sudo apt update
sudo apt install build-essential dkms linux-headers-$(uname -r) libdrm-dev git
git clone https://github.com/KodeMunkie/sm750hdmifb.git
cd sm750hdmifb
make check
./build-package.sh
sudo apt install ./dist/sm750hdmifb_1.0.0_all.deb
sudo reboot
```

The reboot matters: it lets the package blacklist Linux's old `sm750fb` driver
before it can claim the card. The package is named `sm750hdmifb`; the kernel
module is `sm750hdmidrm.ko` so it cannot be confused with `sm750fb.ko`.

### Kernel compatibility

**Kernels >= 7.1 are untested.** Offline compilation checks are available,
but boot and runtime behavior have not been validated on those kernels.
See the [release notes](docs/RELEASE-NOTES.md).

The driver is intended for **Linux 6.17 and newer**. DKMS deliberately refuses
older kernels because the required DRM interfaces are not supported by this
project. The source has compatibility paths for Linux 6.17 through the 6.x
series and for Linux 7.0 onward, including the atomic transaction rename in
7.2 and the state-creation callbacks introduced in 7.3 before removal of the
old CRTC reset API in 7.4. The 0.5.9 compatibility matrix covered Ubuntu 6.17
and 7.0 headers, mainline 6.18, 7.1 and 7.2 headers, 7.3-rc3 headers, and the
2026-10-28 mainline daily headers from the 7.4 merge window. All three scanout
defaults are built; these are offline checks, not hardware boot tests.
See [Testing and recovery](docs/TESTING.md) for the exact validation scope.

All supported kernels use the driver's private vblank timer to avoid a restart
deadlock in the DRM core timer helper. See [vblank timer locking and tests](docs/VBLANK.md).

There is no fixed upper version cap, but future kernels can change internal DRM
APIs. Linux 7.4 is still in development, so its final release must be checked
again. Because this is an out-of-tree driver, a new kernel version may require a
source update even though it falls within the intended `6.17+` range.

Prebuilt packages, when available, are published under
[GitHub Releases](https://github.com/KodeMunkie/sm750hdmifb/releases).
Building locally is recommended because DKMS compiles against the installed
kernel headers.

## Normal use

By default the driver:

- Uses monitor EDID modes
- Uses dithered 16-bit RGB565 scanout
- Coalesces updates on a worker
- Sends only the pixels that changed since the last update
- Prepares full-screen updates off-screen with
  [triple buffering](#triple-buffering)
- Uploads with the CPU, which is faster for full-screen changes than
  [this card's DMA](#dma-and-interrupts)

The release notes explain
[why these defaults were chosen](docs/RELEASE-NOTES.md#why-these-defaults).

Applications still render in 32-bit colour. Immediately before upload, the
driver converts changed screen regions to RGB565 and applies KodeMunkie's
ordered dither, with optional red, green and blue adjustment. This is the default because
the SM750 framebuffer is reached over a PCIe 1.1 x1 link. At the higher
resolutions that link cannot provide responsive full-screen 32-bit updates:
XRGB8888 sends four bytes per output pixel, while RGB565 sends two. Dithered
RGB565 therefore halves device-bound pixel traffic while preserving much of
the apparent colour detail.

Common kernel or GRUB options are:

The table omits the common `sm750hdmidrm.` prefix to keep it readable. For
example, enter `sharpen=1` as `sm750hdmidrm.sharpen=1` in GRUB.

| Option and default | When to specify it | Effect and tradeoff |
|---|---|---|
| `scanout_format=rgb565-bbdither`<br>Default: `rgb565-bbdither` | No need; this is the recommended default | Dithered 16-bit scanout |
| `scanout_format=xrgb8888`<br>Default: `rgb565-bbdither` | Only for 32-bit scanout | Disables RGB565, dither and colour adjustment; doubles upload traffic and can lag at high resolutions |
| `scanout_format=rgb565`<br>Default: `rgb565-bbdither` | Only for plain RGB565 | Disables the dither and colour adjustment, reducing colour quality |
| `dither_red_gain=0..100`<br>Default: `100` | If the picture looks too red | Percentage of red to keep while dithering; lower values reduce it |
| `dither_green_gain=0..100`<br>Default: `100` | If the picture looks too green; try `94` | Percentage of green to keep while dithering; lower values reduce it |
| `dither_blue_gain=0..100`<br>Default: `100` | If the picture looks too blue | Percentage of blue to keep while dithering; lower values reduce it |
| `enable_dma=1`<br>Default: `0` | To try DMA on a slow or power-saving CPU | Uploads through the card's DMA engine, which is usually slower. Falls back to the CPU if DMA fails; see [DMA and interrupts](#dma-and-interrupts) |
| `disable_hardware_cursor=1`<br>Default: `0` | No need; the [hardware cursor](#hardware-cursor) does not currently work | No visible difference at present |
| `edid_only=0`<br>Default: `1` | Required for the driver catalogue and ultrawide modes | **DANGEROUS: STOPS EDID RESTRICTING MODES AND CLOCKS THE MONITOR MAY NOT SUPPORT** |
| `softscale_wide=1`<br>Default: `0` | Required for 2464x1080 and 2560x1080; also set `edid_only=0` | **DANGEROUS / EXPERIMENTAL: ENABLES WIDE COMPRESSION AND REQUIRES MONITOR STRETCHING** |
| `sharpen=1`<br>Default: `0` | Recommended with ultrawide modes | Adds fixed 8% contrast sharpening after compression |
| `triple_buffer=0`<br>Default: `1` | If full-screen changes feel delayed | Waits for each full frame to appear before preparing the next; see [Triple buffering](#triple-buffering) |
| `motion_reuse=0`<br>Default: `1` | If moving windows or scrolling look wrong | Stops moving pixels already on the card; see [Motion reuse](#motion-reuse) |
| `async_updates=1`<br>Default: `1` | No need; enabled by default | Keeps only the latest pending update instead of queuing stale frames |

Add options to the existing `GRUB_CMDLINE_LINUX_DEFAULT` value in
`/etc/default/grub`, then apply them with:

```sh
sudo update-grub
sudo reboot
```

Every option and its default is listed in
[Module parameters](docs/PARAMETERS.md).

## Ultrawide scaling

The device is normally described as supporting up to 1920 pixels horizontally.
With `edid_only=0`, the driver also exposes these real 2048-wide hardware
modes:

| Desktop and HDMI mode | Refresh rates | Output and risk |
|---|---|---|
| `2048x864` | 59.94, 60, 70, 72, 75 Hz | Native or monitor-scaled. **EXPERIMENTAL: NOT RESTRICTED BY EDID** |
| `2048x1024` | 59.94, 60, 70, 72 Hz | Native or monitor-scaled. **EXPERIMENTAL: NOT RESTRICTED BY EDID** |
| `2048x1080` | 50, 59.94, 60, 70, 72, 75 Hz | Native or monitor-scaled. **EXPERIMENTAL: HIGH REFRESH MAY EXCEED SPECIFICATION** |
| `2048x1152` | 59.94, 60 Hz | Native or monitor-scaled. **EXPERIMENTAL: NOT RESTRICTED BY EDID** |

`softscale_wide=1` adds two wider logical desktops. Both require a physical
2560x1080 ultrawide monitor with **FULL WIDESCREEN STRETCH ENABLED** in its
on-screen menu:

| Logical desktop | Physical monitor | Width ratio | HDMI and monitor path |
|---|---|---|---|
| `2464x1080` | `2560x1080` | `77:64`<br>16.9% compression | `2048x1080 -> 2560x1080` stretch |
| `2560x1080` | `2560x1080` | `5:4`<br>20% compression | `2048x1080 -> 2560x1080` stretch |

| Mode | Refresh rates | Guidance |
|---|---|---|
| `2464x1080` | 50, 59.94, 60, 70, 72, 75 Hz | **RECOMMENDED:** more detail and better responsiveness; enable `sharpen=1` |
| `2560x1080` | 50, 59.94, 60, 70, 72, 75 Hz | Less detail and lower performance because more width is compressed; see [the reasoning](#why-2464x1080-is-recommended) |

For both modes, the HDMI signal is stretched from `2048x1080` to the physical
`2560x1080` pixels of a 2K ultrawide monitor.

**2048 pixels is the highest real width this card can produce in hardware.**
The SM750 primary graphics plane has an 11-bit right-edge field, so its physical
scanout width cannot exceed 2048 pixels. This is a hardware constraint;
reducing the height does not release more horizontal bits. The 2464 and 2560
modes create wider workspaces in software, but the card still outputs only a
2048-pixel-wide signal.

An ultrawide monitor with its full-width or full-widescreen stretch option
enabled is required for the intended result. The complete path is:

```text
logical desktop -> driver compression -> 2048x1080 HDMI -> monitor stretch to 2560x1080 physical pixels
```

The monitor's stretch setting spatially expands the compressed 2048-pixel HDMI
image across all 2560 physical panel pixels. It is not recovering lost source
data, but it restores the intended ultrawide screen coverage and approximately
restores the intended aspect ratio. What looks "correct" is subjective because
the 2464 mode deliberately retains a small aspect difference.

### Why 2464x1080 is recommended

For `2560x1080`, the driver performs an optimized 5:4 reduction from 2560 to
2048 pixels, a 20% horizontal compression. A 2560-wide monitor then expands the
2048-pixel signal by 25% back across its panel. This provides a true
2560x1080-sized workspace, but some fine horizontal detail is necessarily
combined during the first step and more source pixels must be rendered and
processed.

For a physical 2560x1080 monitor, `2464x1080` is the recommended,
higher-performance and often sharper mode. It starts with
3.75% fewer desktop pixels and compresses width by only 16.9% before sending the
same 2048x1080 signal. The monitor still expands that signal across 2560 panel
pixels, so less source detail was discarded by the driver, but the final image
is about 3.9% wider than its logical geometry. This slight aspect distortion is
generally difficult to notice and is the tradeoff for improved responsiveness
and perceived sharpness. Enabling `sm750hdmidrm.sharpen=1` is recommended.

Both wide modes can apply a small fixed 8% contrast sharpen after compression.
It restores some edge definition lost to filtering; it does not recreate
discarded pixels. The dither and colour adjustment are applied during the final
RGB565 conversion before the 2048-wide scanout is uploaded.

This tested profile enables the driver mode catalogue and wide scaling:

> **DANGER: THIS PROFILE DISABLES EDID MODE RESTRICTIONS AND EXPOSES
> EXPERIMENTAL OR ABOVE-SPECIFICATION CLOCKS. A LISTED MODE MAY BLANK OR
> DESTABILIZE THE DISPLAY OR EXCEED A GPU, TRANSMITTER OR MONITOR LIMIT.**

```text
sm750hdmidrm.edid_only=0 sm750hdmidrm.softscale_wide=1 sm750hdmidrm.sharpen=1 sm750hdmidrm.scanout_format=rgb565-bbdither
```

Some catalogue refresh rates run the SM750 DVO path or the monitor outside
published limits. A mode being listed does not guarantee that every monitor,
cable, KVM, or adapter will accept it. See
[Modes and clock risks](docs/MODES.md) before experimenting.

## Custom desktop dither

`rgb565-bbdither` uses an 8x8 ordered dither conceived and tuned by KodeMunkie
specifically for desktop use on this card. Red, green and blue can each be
[turned down](#normal-use) to correct a colour tint. The pattern is anchored to
screen coordinates, so small updates do not make the pattern crawl or leave mismatched patches.

## Performance tuning

There is no 3D acceleration, so the CPU draws the desktop, and every changed
pixel then crosses a PCIe 1.1 x1 link. On the tested board uploads peaked at
about 99 MB/s, or roughly 24 complete 1920x1080 RGB565 frames per second.
Full-screen video can therefore drop frames whatever the settings. A lower
resolution helps most: 1280x720 needs less than half the data per frame.

The desktop settings below are suggestions to try. Their effect on this card
has not been measured.

### Limit software rendering threads

Compositors such as Cinnamon fall back to Mesa's llvmpipe renderer, which
starts many threads on a CPU with many cores. They can compete with other work
and cause stutter. To use four, add this to `~/.xsessionrc`, then log out and
back in:

```sh
export LP_NUM_THREADS=4
```

This applies to every software-rendered OpenGL program in the session. Try 2 or
8 if 4 is worse, or delete the line to undo it.

### Avoid holding the CPU at its lowest speed

The driver uses the CPU to prepare and send the picture, so CPU speed matters. On
the tested board, a full-screen update took about 55 ms at normal speed and 104 ms
with the CPU held at 1.2 GHz. With some CPU drivers, the `powersave` governor does
this. To see which governor is in use:

```sh
cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor
```

If it says `powersave` and the desktop feels slow, try `ondemand` or `schedutil` if
your system offers them. They save power when idle but speed up under load.

### Let full-screen windows skip the compositor

In Cinnamon this avoids compositing each frame of a full-screen video, possibly
at the cost of tearing. It takes effect without logging out:

```sh
gsettings set org.cinnamon.muffin unredirect-fullscreen-windows true
```

Set it to `false` to undo it.

### Leave Xorg's ShadowFB unset

The default RGB565 modes already give Xorg a buffer in system memory, so
`ShadowFB` only adds another copy of each update. The driver now tells Xorg
whether it is useful, and the supplied configuration no longer forces it on.
Remove any `Option "ShadowFB" "true"` line from your own Xorg configuration. To
check, look for `ShadowFB: preferred NO, enabled NO`:

```sh
grep ShadowFB /var/log/Xorg.0.log
```

### Triple buffering

When the whole screen changes, as in full-screen video, the driver sends a frame
to be shown at the next refresh. Instead of waiting for that, it prepares the
following frame in a third buffer. This is on by default. Full-screen video
looked smoother with it on the tested board, but it has not been measured, and
it can add up to one refresh of delay while the screen changes constantly. Switch
it off while a video plays to compare:

```sh
echo 0 | sudo tee /sys/module/sm750hdmidrm/parameters/triple_buffer
```

Use `1` to turn it back on. To keep it off after a reboot, add
`sm750hdmidrm.triple_buffer=0` to the kernel command line. Three RGB565 buffers
fit in the card's 16 MiB at every supported mode; otherwise the driver keeps
using two.

### Motion reuse

When a window moves or a page scrolls, most of its pixels are already in the
card's memory. The driver moves them there instead of sending them again, which
leaves more of the PCIe link for everything else. Moved areas can look slightly
different until they are repainted exactly, about 150 ms after the movement
stops. This is on by default in the RGB565 modes.

It can be switched off while the driver is running:

```sh
echo 0 | sudo tee /sys/module/sm750hdmidrm/parameters/motion_reuse
```

To keep it off, add `sm750hdmidrm.motion_reuse=0` to the kernel command line.
See [motion reuse](docs/MOTION-REUSE.md) for details.

### DMA and interrupts

DMA is off by default because the CPU was faster on the tested board. A full
2048x1080 frame took about 55 ms with the CPU and 90 ms with DMA. Dragging
windows and moving the pointer were about the same either way. See
[why these defaults were chosen](docs/RELEASE-NOTES.md#why-these-defaults).

DMA may still help on a slow CPU, or one held at a low speed to save power, but
this has not been tested. To try it, add `sm750hdmidrm.enable_dma=1` to the kernel
command line.

DMA saves the most CPU time if the card can interrupt the CPU when a transfer
ends. Otherwise the driver has to check repeatedly, which keeps a CPU core busy
during transfers. With DMA enabled, the driver tests this each time it loads:

```sh
journalctl -k -b | grep -E 'DMA1|upload rates'
```

- `interrupt-driven completion enabled`: interrupts work. Complete rows narrower
  than 2048 pixels also use DMA if a short off-screen test finds it at least as
  fast as CPU uploads.
- `DMA1 IRQ was not delivered`: the driver polls at 2048-wide output and uses CPU
  uploads at narrower widths. This is what happens on the tested board.

On the tested board the card raises its interrupt, but neither INTx nor MSI
reaches the CPU. The cause is unknown and may depend on the motherboard.

### Hardware cursor

Most graphics cards draw the mouse pointer separately, on top of the desktop.
This card can too, but it does not currently work with this driver. The driver
tells Linux that the smallest image it accepts is 320x200, so Linux rejects the
64x64 pointer image. Desktops then draw the pointer as part of the screen, so
each movement is another screen update.

`disable_hardware_cursor=1` therefore makes no visible difference at present.
A working hardware cursor could move without waiting for screen updates, but it
can only use three colours and has never been tested on real hardware. It has
therefore been left as it is for 1.0.0.

## Troubleshooting

Check binding and recent driver messages:

```sh
lspci -nnk -d 126f:0750
journalctl -k -b | grep -iE 'sm750|sii902'
```

If an experimental mode gives no signal, boot an older kernel entry or remove
the added `sm750hdmidrm.*` GRUB options from recovery access. Testing and live
reload guidance is in [Testing and recovery](docs/TESTING.md).

## Developers

- [Hardware and capability comparison](docs/HARDWARE.md)
- [Module parameters](docs/PARAMETERS.md)
- [Modes and clock risks](docs/MODES.md)
- [Provenance and licensing audit](docs/PROVENANCE.md)
- [Testing and recovery](docs/TESTING.md)
- [Motion reuse](docs/MOTION-REUSE.md)
- [Manual CI build](https://github.com/KodeMunkie/sm750hdmifb/actions/workflows/build.yml)

The official SM750 specification is known to be wrong for at least one
hardware-observed partial-update boundary. Empirically verified workarounds are
documented in the source and must not be removed solely because an ideal model
or specification says they are unnecessary.

## Licence and disclosure

The project is **GPL-2.0-only**. DDK-derived files came from Linux's GPL-2.0
staging `sm750fb` driver. No proprietary Silicon Motion driver, binary object,
firmware blob, or closed library is included or linked. See the
[provenance audit](docs/PROVENANCE.md) for details.

This project was created through extensive AI-assisted or "vibe coding". I have
specified and physically tested the behaviour and designed the custom dither,
but do not claim enough Linux DRM, KMS, DKMS, or kernel-framework expertise to
independently guarantee every implementation detail. The source is published
for review and improvement, not as a claim of upstream kernel quality. Expert
review is welcome.

**YOU USE THIS DRIVER AND EVERY NON-EDID OR ABOVE-SPECIFICATION
MODE ENTIRELY AT YOUR OWN RISK. YOU ARE RESPONSIBLE FOR RECOVERY ACCESS,
BACKUPS, MODE SELECTION AND HARDWARE COMPATIBILITY. THE AUTHORS AND
CONTRIBUTORS ARE NOT RESPONSIBLE FOR LOSS OF DISPLAY, DATA, TIME, HARDWARE,
INCOME OR ANY OTHER DIRECT OR INDIRECT LOSS.**

The software is provided without warranty. See [LICENSE](LICENSE).
