#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check that full-frame damage is only staged when much of the screen changed."""
from pathlib import Path
import os
import re
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

PREFIX = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define SM750_DRM_MAX_WIDTH 2560
#define SM750_DRM_DMA_BATCH_ROWS 128
#define SM750_DRM_DMA_BATCH_ROW_SIZE 4096
#define READ_ONCE(v) (v)
#define clamp_t(t,v,lo,hi) ((t)(v) < (t)(lo) ? (t)(lo) : ((t)(v) > (t)(hi) ? (t)(hi) : (t)(v)))
struct drm_rect { int x1, y1, x2, y2; };
static unsigned int dma_batch_rows = 16, locks;
static bool staging_timing;
static u64 ktime_get_ns(void) { return 1; }
static void mutex_lock(int *p) { assert(!*p); *p = 1; ++locks; }
static void mutex_unlock(int *p) { assert(*p == 1); *p = 0; }
struct sm750_drm_device {
    int async_lock;
    unsigned int staging_rows, staging_batches;
    size_t dma_batch_limit;
    u64 staging_bytes, staging_started_ns;
    bool staging_measure, backbuffer_ready, async_stopping;
    bool shadow_source_snapshot_valid, rgb565_scanout_snapshot_valid;
    u32 backbuffer_offset, shadow_upload_offset;
    u32 shadow_source_width, shadow_source_height;
    u32 *async_source, *shadow_source_snapshot;
};
"""

TESTS = r"""
#define HEIGHT 1080
static u32 now[2560 * HEIGHT], before[2560 * HEIGHT];
static bool staged(unsigned int rows, bool valid, bool async, int x2, bool stopping) {
    struct sm750_drm_device s = { .backbuffer_ready = true, .backbuffer_offset = 64,
        .shadow_source_snapshot_valid = valid, .rgb565_scanout_snapshot_valid = valid,
        .shadow_source_width = 2464, .shadow_source_height = HEIGHT,
        .async_source = now, .shadow_source_snapshot = before, .async_stopping = stopping };
    struct drm_rect full = { 0, 0, x2, HEIGHT };
    bool result;

    memcpy(now, before, sizeof(now));
    /* Change one pixel at the far edge of each row, spread from the bottom up. */
    for (unsigned int y = 0; y < rows; y++)
        now[(size_t)(HEIGHT - 1 - y) * 2560 + 2463] ^= 1;
    /* Columns outside the visible width must not count. */
    now[2464] ^= 1;
    locks = 0;
    result = sm750_begin_staged_frame(&s, &full, 1, async);
    assert(!s.async_lock);
    /* A frame left unstaged must keep its snapshots, or everything is resent. */
    assert(s.shadow_source_snapshot_valid == (result ? false : valid));
    assert(s.rgb565_scanout_snapshot_valid == (result ? false : valid));
    assert(s.shadow_upload_offset == (result ? 64u : 0u));
    return result;
}
int main(void) {
    assert(!staged(0, true, true, 2464, false));
    assert(!staged(64, true, true, 2464, false));
    assert(!staged(HEIGHT / 8, true, true, 2464, false));
    assert(staged(HEIGHT / 8 + 1, true, true, 2464, false));
    assert(staged(HEIGHT, true, true, 2464, false));
    assert(locks == HEIGHT / 8 + 1);
    assert(staged(0, false, true, 2464, false) && !locks);
    assert(staged(0, true, false, 2464, false) && !locks);
    assert(!staged(HEIGHT, true, true, 2463, false) && !locks);
    assert(!staged(HEIGHT, true, true, 2464, true));
    puts("Full-frame policy: small changes stay direct, large changes are staged");
    return 0;
}
"""


def function(text, name):
    match = re.search(r"^static [^\n]*\b" + name + r"\(", text, re.M)
    assert match, name
    end = text.index("\n}", match.start()) + 2
    return text[match.start():end] + "\n"


def main():
    driver = (ROOT / "src/sm750_drm.c").read_text()
    define = re.search(r"^#define SM750_DRM_SMALL_CHANGE_DIVISOR .*$", driver, re.M)
    assert define
    bodies = define.group(0) + "\n" + "".join(function(driver, name) for name in (
        "sm750_damage_is_full_frame", "sm750_async_change_is_small",
        "sm750_begin_staged_frame"))
    with tempfile.TemporaryDirectory(prefix="sm750-full-frame-") as folder:
        source = Path(folder) / "policy.c"
        binary = Path(folder) / "policy"
        source.write_text(PREFIX + bodies + TESTS)
        compiler = shlex.split(os.environ.get("CC", "cc"))
        subprocess.run(compiler + ["-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-Wno-sign-compare",
                                   "-fsanitize=address,undefined", str(source),
                                   "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
