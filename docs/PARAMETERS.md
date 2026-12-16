<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Module parameters

Most parameters are read when `sm750hdmidrm` loads. Entries explicitly marked
writable can also be changed through the module parameter files in sysfs.
Use `sm750hdmidrm.name=value` on the kernel command line or an `options
sm750hdmidrm ...` line in `/etc/modprobe.d/`. Runtime parameters override
build-time defaults. The release notes explain
[why these defaults were chosen](RELEASE-NOTES.md#why-these-defaults).

## Everyday options

| Parameter | Default | Purpose |
|---|---:|---|
| `scanout_format` | `rgb565-bbdither` | `xrgb8888`, `rgb565`, or dithered `rgb565-bbdither`. The deprecated `rgb565-dither` alias remains accepted. |
| `dither_red_gain` | `100` | Percentage of red to keep, from 0 to 100, for `rgb565-bbdither`. |
| `dither_green_gain` | `100` | Percentage of green to keep, from 0 to 100, for `rgb565-bbdither`. The default was 94 before 1.0.0. |
| `dither_blue_gain` | `100` | Percentage of blue to keep, from 0 to 100, for `rgb565-bbdither`. |
| `edid_only` | `1` | Use valid EDID modes instead of the driver catalogue. |
| `softscale_wide` | `0` | Add logical 2464/2560x1080 modes when `edid_only=0`. |
| `sharpen` | `0` | Apply fixed 8% sharpening after horizontal soft scaling. |
| `disable_hardware_cursor` | `0` | Set to `1` to remove the 64x64 hardware cursor plane. The plane does not currently work, so the pointer is drawn in software either way. |
| `motion_reuse` | `1` | Writable through sysfs. Approximate verified movement using internal VRAM copies, followed by exact refinement after 150 ms of no successful motion copy. Has no effect without RGB565, async updates and a backbuffer; see [motion reuse](MOTION-REUSE.md). |
| `async_updates` | `1` | Copy reported changed regions into a latest-frame mailbox and perform scaling, dithering and VRAM upload on a dedicated worker. Set to `0` to restore synchronous updates for diagnosis. |
| `enable_dma` | `0` | By default, uploads use write-combined CPU copies. Set to `1` to upload complete 2048-wide rows in batches through DMA1, which was slower for full-screen updates on the tested board. Narrower rows still use the CPU unless DMA interrupts arrive and DMA is at least as fast. |
| `dma_batch_rows` | `16` | Only used with `enable_dma=1`. Writable through sysfs. Sampled once per update, clamped to 1–128 rows. Two staging buffers reserve 512 KiB each to support runtime comparisons. |
| `staging_timing` | `0` | Writable through sysfs. Log full-frame conversion/upload time and subsequent flip wait separately. Enable only during measurement. |
| `disable_dma` | `0` | Deprecated safety veto. If set, CPU uploads are forced even when `enable_dma=1`. |
| `backbuffer_staging` | `1` | Render an exact full-frame update into off-screen VRAM, then present it with the display controller's vblank-synchronised address flip. If at most an eighth of the rows really changed, only the changes are sent, straight to the visible buffer. It is automatically unavailable when two scanout buffers do not fit. |
| `triple_buffer` | `1` | Writable through sysfs; takes effect on the next complete frame. Prepare that frame in a third buffer while the previous one waits for vblank. May raise the full-screen update rate, at the cost of up to one refresh of delay under constant load. Set to `0` to wait for each frame to appear before starting the next. Has no effect when three buffers do not fit or `async_updates=0`. |
| `shadow_dma_min_bytes` | `4096` | Smallest aligned upload span sent through DMA1. The one-RGB565-scanline default avoids DMA setup overhead for small interactive updates. Valid range is checked at probe. |
| `preferred_width` | `0` | Preferred exposed mode width; use with height and refresh. |
| `preferred_height` | `0` | Preferred exposed mode height. |
| `preferred_refresh` | `0` | Preferred integer refresh rate in hertz. |

## Board wiring

| Parameter | Default | Purpose |
|---|---:|---|
| `dvo_clock_phase` | `-1` | `-1` uses the board option-ROM strap, `0` rising edge, `1` falling edge. |
| `sii9024_scl` | `12` | SM750 GPIO used for SiI9024A software-I2C clock. |
| `sii9024_sda` | `13` | SM750 GPIO used for SiI9024A software-I2C data. |

Changing these can prevent transmitter detection. Defaults match the tested
`SE-DP750A-HDMI`; they are not generic SM750 wiring.

## Transmitter diagnostics

These switches exist to reproduce individual hardware investigations. They are
not normal configuration and may blank or destabilize the link.

| Parameter | Default | Diagnostic effect |
|---|---:|---|
| `sii9024_dvi` | `0` | Force DVI signalling through the HDMI connector. |
| `sii9024_falling_edge` | `0` | Sample the 24-bit input bus on the falling pixel-clock edge. |
| `sii9024_tpi_totals` | `1` | Program TPI raster totals as documented by the programming guide and board ROM. |
| `sii9024_no_termination` | `0` | Disable internal TMDS source termination for an isolated electrical test. |
| `sii9024_force_termination` | `0` | Explicitly enable source termination, including in the ROM replay path. Do not combine with `sii9024_no_termination`. |
| `sii9024_clean_init` | `0` | Omit inherited board-ROM compatibility writes and use only documented TPI initialization. |
| `sii9024_rom_exact` | `0` | Replay the board's 720p option-ROM initialization order. Limited diagnostic modes only. |
| `sii9024_rom_hdmi` | `0` | With `sii9024_rom_exact`, replace the final DVI enable with HDMI and a valid AVI InfoFrame. |
| `sii9024_force_black` | `0` | With `sii9024_rom_exact`, replace incoming RGB with transmitter-generated black while retaining sync/TMDS. |

## Build-time defaults

One package supports every profile. Separate DKMS variants are unnecessary.
To compile different defaults:

```sh
make \
  SM750_DRM_SCANOUT_DEFAULT=rgb565-bbdither \
  SM750_DRM_DEFAULT_EDID_ONLY=1 \
  SM750_DRM_DEFAULT_SOFTSCALE_WIDE=0 \
  SM750_DRM_DEFAULT_SHARPEN=0 \
  SM750_DRM_DEFAULT_DISABLE_HARDWARE_CURSOR=0 \
  SM750_DRM_DEFAULT_ENABLE_DMA=0 \
  SM750_DRM_DEFAULT_ASYNC_UPDATES=1 \
  SM750_DRM_DEFAULT_MOTION_REUSE=1
```

`SM750_DRM_SCANOUT_DEFAULT` also accepts `xrgb8888` and `rgb565`.
