#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise actual private DE programming against a register/VRAM model."""
from pathlib import Path
import os
import re
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PREFIX = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint64_t u64;
#define BIT(n) (1U << (n))
#include "ddk750_reg.h"
#include "sm750_de_regs.h"
#define SM750_DRM_MAX_HEIGHT 1152
#define max(a,b) ((a) > (b) ? (a) : (b))
#define max3(a,b,c) max(max(a,b),c)
#define ALIGN(n,a) (((n)+(a)-1)&~((a)-1))
#define IS_ALIGNED(n,a) (!((n)&((a)-1)))
#define WRITE_ONCE(v,x) ((v)=(x))
#define drm_err(...) ((void)0)
#define drm_info(...) ((void)0)
#define lockdep_assert_held(p) assert(*(p)==1)
struct sm750_drm_device {
    int drm, shadow_lock;
    unsigned char *regs, *vram;
    u32 cursor_offset, scanout_offset, backbuffer_offset, spare_offset, scanout_frame_size;
    struct { bool initialized, blocked, tested; } motion;
};
static struct sm750_drm_device *gpu;
static bool busy, reset_fails, hang_copy, omit_last, engine_enabled;
static unsigned int submissions;
static u32 raw(unsigned int reg) { u32 n; memcpy(&n,gpu->regs+reg,4); return n; }
static void store(unsigned int reg,u32 n) { memcpy(gpu->regs+reg,&n,4); }
static u32 readl(const unsigned char *p) {
    unsigned int reg = p-gpu->regs;
    if (reg == SYSTEM_CTRL) return (raw(reg) & ~(SYSTEM_CTRL_DE_STATUS_BUSY |
        SYSTEM_CTRL_DE_FIFO_EMPTY | SYSTEM_CTRL_DE_MEM_FIFO_EMPTY)) |
        (busy ? SYSTEM_CTRL_DE_STATUS_BUSY : SYSTEM_CTRL_DE_FIFO_EMPTY | SYSTEM_CTRL_DE_MEM_FIFO_EMPTY);
    return raw(reg);
}
static void writel(u32 value,unsigned char *p) {
    unsigned int reg = p-gpu->regs;
    store(reg,value);
    if (reg == SYSTEM_CTRL && (value & SYSTEM_CTRL_DE_ABORT) && !reset_fails) busy=false;
    if (reg == SM750_DE_BASE+SM750_DE_CONTROL && (value & SM750_DE_CONTROL_START)) {
        assert(engine_enabled && !busy);
        submissions++;
        if (hang_copy) { busy=true; return; }
        u32 pitch=raw(SM750_DE_BASE+SM750_DE_PITCH);
        assert((pitch>>16)==(pitch&65535));
        pitch=(pitch&65535)*2;
        u32 source=raw(SM750_DE_BASE+SM750_DE_WINDOW_SOURCE_BASE);
        u32 dest=raw(SM750_DE_BASE+SM750_DE_WINDOW_DESTINATION_BASE);
        u32 sp=raw(SM750_DE_BASE+SM750_DE_SOURCE), dp=raw(SM750_DE_BASE+SM750_DE_DESTINATION);
        u32 size=raw(SM750_DE_BASE+SM750_DE_DIMENSION);
        u32 width=size>>16,height=size&65535;
        assert((value&255)==SM750_DE_ROP2_COPY);
        for (u32 y=0;y<height;y++) {
            u32 bytes=width*2;
            if (omit_last && y==height-1) bytes-=2;
            memcpy(gpu->vram+dest+((dp&65535)+y)*pitch+(dp>>16)*2,
                   gpu->vram+source+((sp&65535)+y)*pitch+(sp>>16)*2,bytes);
        }
    }
}
static u32 peek32(unsigned int r) { return readl(gpu->regs+r); }
static void poke32(unsigned int r,u32 v) { writel(v,gpu->regs+r); }
static void sm750_enable_2d_engine(int enabled) { engine_enabled=enabled; }
#define readl_poll_timeout(addr,value,condition,delay,timeout) ((void)(delay),(void)(timeout),(value)=readl(addr),(condition)?0:-ETIMEDOUT)
#define memcpy_toio memcpy
#define memcpy_fromio memcpy
#define wmb() ((void)0)
static u16 readw(const unsigned char *p) { u16 n; memcpy(&n,p,2); return n; }
"""
TESTS = r"""
int main(void) {
    struct sm750_drm_device s = {.shadow_lock=1,.cursor_offset=16*1024*1024-1024,
        .backbuffer_offset=4423680,.scanout_frame_size=4423680};
    s.regs=calloc(2*1024*1024,1); s.vram=calloc(16*1024*1024,1); assert(s.regs && s.vram); gpu=&s;
    memset(s.vram,0xab,2*s.scanout_frame_size);
    assert(!sm750_motion_selftest(&s) && s.motion.tested);
    for (unsigned int i=0;i<2*s.scanout_frame_size;i++) assert(s.vram[i]==0xab);
    for (unsigned int i=0;i<s.scanout_frame_size;i++) s.vram[i]=(i*37U)^ (i>>12);
    assert(!sm750_motion_copy(&s,0,s.backbuffer_offset,4096,0,0,0,0,2048,1080));
    assert(!memcmp(s.vram,s.vram+s.backbuffer_offset,s.scanout_frame_size));
    unsigned int before=submissions;
    assert(sm750_motion_copy(&s,0,0,4096,0,0,1,1,64,8)==-EINVAL);
    assert(sm750_motion_copy(&s,0,s.backbuffer_offset,4096,2047,0,0,0,2,1)==-EINVAL);
    assert(sm750_motion_copy(&s,0,s.backbuffer_offset,4096,0,0,0,0,0,1)==-EINVAL);
    assert(sm750_motion_copy(&s,0,s.backbuffer_offset,4096,0,0,0,1152,1,1)==-EINVAL);
    assert(sm750_motion_copy(&s,0,s.cursor_offset,4096,0,0,0,0,64,1)==-EINVAL);
    assert(submissions==before);
    omit_last=true; s.motion.tested=false;
    assert(sm750_motion_selftest(&s)==-EIO && !s.motion.tested);
    omit_last=false; hang_copy=true;
    assert(sm750_motion_copy(&s,0,s.backbuffer_offset,4096,0,0,0,0,64,8)==-ETIMEDOUT);
    assert(sm750_motion_recover(&s) && !s.motion.blocked && !engine_enabled);
    assert(!sm750_motion_prepare(&s));
    busy=true; reset_fails=true;
    assert(!sm750_motion_recover(&s) && s.motion.blocked);
    free(s.vram); free(s.regs);
    puts("Actual motion engine: register programming, hidden boundaries, disjoint surfaces, timeout/reset and quirk rejection passed");
    return 0;
}
"""

# Transfers complete only when waited for, so reusing a busy staging buffer or
# letting a CPU write overtake a transfer corrupts the modelled VRAM.
UPLOAD_PREFIX = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define SM750_DRM_DMA_BATCH_ROW_SIZE (2048 * sizeof(u16))
#define SM750_DRM_DMA_STAGING_SIZE (128 * SM750_DRM_DMA_BATCH_ROW_SIZE)
#define IS_ALIGNED(n,a) (!((n)&((a)-1)))
#define READ_ONCE(v) (v)
#define atomic64_add(n,p) (*(p) += (n))
#define memcpy_toio(d,s,n) (cpu_bytes += (n), memcpy(d,s,n))
static size_t cpu_bytes, dma_bytes;
static unsigned int transfers, lose_irq_at, shadow_dma_min_bytes = 4096;
struct sm750_drm_device {
    struct { bool blocked; long long uploaded_bytes; } motion;
    bool shadow_dma_enabled, dma_irq_enabled, dma_row_upload, rgb565;
    bool shadow_write_pending, dma_active;
    u32 scanout_pitch, vram_size, dma_pending_destination, dma_active_destination;
    size_t dma_pending_size, dma_batch_limit, dma_active_size;
    unsigned int dma_fill_index, dma_active_index;
    void *dma_staging[2];
    u8 *vram;
};
static int sm750_dma_start(struct sm750_drm_device *s, unsigned int index, u32 destination, size_t size) {
    assert(!s->dma_active && size && size <= SM750_DRM_DMA_STAGING_SIZE);
    assert(IS_ALIGNED(size,4) && IS_ALIGNED(destination,4) && destination + size <= s->vram_size);
    s->dma_active = true; s->dma_active_index = index;
    s->dma_active_destination = destination; s->dma_active_size = size;
    return 0;
}
static int sm750_dma_wait_active(struct sm750_drm_device *s) {
    if (!s->dma_active) return 0;
    memcpy(s->vram + s->dma_active_destination, s->dma_staging[s->dma_active_index], s->dma_active_size);
    dma_bytes += s->dma_active_size; s->dma_active = false;
    if (++transfers == lose_irq_at) s->dma_irq_enabled = false;
    return 0;
}
"""
UPLOAD_TESTS = r"""
static void frame(unsigned int width, bool irq, bool fast, unsigned int lose, bool expect_dma) {
    struct sm750_drm_device s = { .shadow_dma_enabled = true, .dma_irq_enabled = irq,
        .dma_row_upload = fast, .rgb565 = true, .dma_batch_limit = 16 * 4096 };
    const unsigned int height = 1080;
    s.scanout_pitch = (width * 2 + 15) / 16 * 16;
    s.vram_size = s.scanout_pitch * height;
    s.vram = calloc(s.vram_size, 1);
    u8 *want = calloc(s.vram_size, 1), *row = malloc(width * 2);
    for (int i = 0; i < 2; i++) s.dma_staging[i] = malloc(SM750_DRM_DMA_STAGING_SIZE);
    assert(s.vram && want && row && s.dma_staging[0] && s.dma_staging[1]);
    cpu_bytes = dma_bytes = transfers = 0; lose_irq_at = lose;
    for (unsigned int y = 0; y < height; y++) {
        for (unsigned int i = 0; i < width * 2; i++) row[i] = (u8)(i * 31 + y * 17 + (y >> 8) + 1);
        memcpy(want + y * s.scanout_pitch, row, width * 2);
        sm750_shadow_upload_one(&s, y * s.scanout_pitch, row, width * 2);
        if (y % 100 == 50) { /* A small later span must win over the batched row. */
            memset(row, 0xee, 64);
            memcpy(want + y * s.scanout_pitch, row, 64);
            sm750_shadow_upload_one(&s, y * s.scanout_pitch, row, 64);
        }
    }
    sm750_dma_drain(&s);
    assert(!s.dma_active && !s.dma_pending_size && !memcmp(s.vram, want, s.vram_size));
    assert(expect_dma ? dma_bytes > 0 : !dma_bytes);
    if (expect_dma && !lose) assert(dma_bytes == (size_t)width * 2 * height && transfers < 90);
    if (lose) assert(cpu_bytes > dma_bytes); /* Polling never serves narrow rows. */
    free(s.vram); free(want); free(row); free(s.dma_staging[0]); free(s.dma_staging[1]);
}
int main(void) {
    frame(1920, true, true, 0, true);
    frame(1280, true, true, 0, true);
    frame(1920, true, true, 5, true);
    frame(1920, true, false, 0, false);
    frame(1920, false, true, 0, false);
    frame(1366, true, true, 0, false); /* Padded rows are not contiguous. */
    frame(2048, true, true, 0, true);
    frame(2048, false, false, 0, true);
    puts("Actual upload batching: narrow rows, gating, buffer reuse, ordering and lost interrupts passed");
    return 0;
}
"""


# The flip register latches only at a modelled refresh. Writing to the buffer on
# screen, showing an incomplete frame or losing the newest one fails the test.
FLIP_PREFIX = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define SM750_DRM_FB_ADDRESS 0
#define SM750_DRM_FB_ADDRESS_STATUS (1U << 31)
#define SM750_DRM_FB_ADDRESS_MASK 0x3fffff0U
#define SM750_DRM_FLIP_TIMEOUT_US 50000
#define READ_ONCE(v) (v)
#define mutex_lock(p) ((void)0)
#define mutex_unlock(p) ((void)0)
static void log_args(int unused, ...) { (void)unused; }
#define drm_info(dev, fmt, ...) log_args(0, __VA_ARGS__)
#define drm_err_ratelimited(...) ((void)0)
#define div_u64(a,b) ((a)/(b))
#define FRAME 4096
#define REFRESH 16667000ULL
static bool triple_buffer, dead;
static u64 now, next_refresh = REFRESH, waited;
static u32 reg, shown;
static int vram[3], newest, last_shown;
static void latch(void) {
    if (reg & SM750_DRM_FB_ADDRESS_STATUS) { reg &= ~SM750_DRM_FB_ADDRESS_STATUS; shown = reg; }
}
static void advance(u64 ns) {
    now += ns;
    while (now >= next_refresh) {
        next_refresh += REFRESH;
        if (dead) continue;
        latch();
        assert(vram[shown / FRAME] >= last_shown); /* Complete, never older. */
        last_shown = vram[shown / FRAME];
    }
}
static u64 ktime_get_ns(void) { return now; }
static u32 readl(const char *a) { (void)a; advance(1000); return reg; }
static void poke32(u32 a, u32 v) { (void)a; assert(!(reg & SM750_DRM_FB_ADDRESS_STATUS)); reg = v; }
#define readl_poll_timeout(a,v,cond,step,limit) ({ u64 s_ = now; int r_ = 0; \
    for (;;) { (v) = readl(a); if (cond) break; \
        if (now - s_ > (limit) * 1000ULL) { r_ = -ETIMEDOUT; break; } advance((step) * 1000ULL); } \
    waited += now - s_; r_; })
struct sm750_drm_device {
    int drm, mode_lock;
    char *regs;
    u64 staging_started_ns, staging_bytes, flip_queued_ns;
    u32 staging_batches, staging_rows, shadow_upload_offset, scanout_offset;
    u32 backbuffer_offset, spare_offset, scanout_frame_size;
    bool staging_measure, backbuffer_ready, backbuffer_mirror, spare_available, flip_pending;
    bool shadow_source_snapshot_valid, rgb565_scanout_snapshot_valid;
};
"""
FLIP_TESTS = r"""
static struct sm750_drm_device fresh(bool spare) {
    struct sm750_drm_device s = { .backbuffer_offset = FRAME, .spare_offset = spare ? 2 * FRAME : 0,
        .spare_available = spare, .backbuffer_ready = true };
    now = waited = 0; next_refresh = REFRESH; reg = shown = 0; dead = false;
    newest = last_shown = 0; memset(vram, 0, sizeof(vram));
    return s;
}
static void full(struct sm750_drm_device *s, u64 upload_ns) {
    assert(s->backbuffer_ready && s->backbuffer_offset != s->scanout_offset);
    /* Uploading must never touch what is, or is about to be, on screen. */
    assert(s->backbuffer_offset != shown);
    assert(!(reg & SM750_DRM_FB_ADDRESS_STATUS) ||
           s->backbuffer_offset != (reg & SM750_DRM_FB_ADDRESS_MASK));
    vram[s->backbuffer_offset / FRAME] = -1;
    advance(upload_ns);
    assert(s->backbuffer_offset != shown);
    vram[s->backbuffer_offset / FRAME] = ++newest;
    assert(sm750_present_staged_frame(s));
    assert(vram[s->scanout_offset / FRAME] == newest && s->shadow_upload_offset == s->scanout_offset);
}
static void small(struct sm750_drm_device *s) {
    assert(sm750_flip_settle(s));
    assert(vram[s->scanout_offset / FRAME] == newest);
    vram[s->scanout_offset / FRAME] = ++newest;
}
static u64 run(bool triple, u64 upload_ns) {
    struct sm750_drm_device s = fresh(true);
    triple_buffer = triple;
    for (int i = 0; i < 200; i++) full(&s, upload_ns);
    return now / 200;
}
static void lost(bool later_frame) {
    struct sm750_drm_device s = fresh(true);
    triple_buffer = true;
    full(&s, 1000000); advance(2 * REFRESH);
    u32 visible = shown;
    full(&s, 1000000);
    u32 queued = s.scanout_offset;
    dead = true;
    if (later_frame) assert(!sm750_present_staged_frame(&s));
    else { assert(sm750_flip_settle(&s)); advance(60000000); assert(!sm750_flip_settle(&s)); }
    assert(!s.backbuffer_ready && s.backbuffer_mirror && !s.flip_pending && !s.spare_available);
    assert(!s.shadow_source_snapshot_valid && !s.rgb565_scanout_snapshot_valid);
    /* Mirrored writes cover the frame on screen and the one still queued. */
    assert(s.scanout_offset == queued && s.backbuffer_offset == visible);
    assert(s.shadow_upload_offset == queued && sm750_flip_settle(&s));
}
int main(void) {
    struct sm750_drm_device s = fresh(true);
    srand(750);
    for (int i = 0; i < 20000; i++) { /* Mixed updates with the flag toggled live. */
        if (!(rand() % 50)) triple_buffer = !triple_buffer;
        if (rand() % 3) full(&s, rand() % 40000000); else small(&s);
        advance(rand() % 5 ? 0 : rand() % 40000000);
    }
    advance(2 * REFRESH);
    assert(vram[shown / FRAME] == newest);
    s = fresh(false); triple_buffer = true; /* No room: flag has no effect. */
    for (int i = 0; i < 50; i++) { full(&s, 5000000); assert(!s.flip_pending && s.scanout_offset < 2 * FRAME); }
    lost(true); lost(false);
    /* An upload slightly longer than one refresh needs two with two buffers. */
    u64 two = run(false, 20000000), three = run(true, 20000000);
    assert(two > 33000000 && three < 21000000);
    u64 fast = run(true, 5000000);
    assert(fast > 16000000 && fast < 17500000); /* Still paced by the refresh. */
    puts("Actual flip code: two/three buffers, live toggling, small updates, no space and lost flips passed");
    return 0;
}
"""


def flip_test():
    text = (ROOT / "src/sm750_drm.c").read_text()
    bodies = []
    for name in ("sm750_flip_wait", "sm750_flip_failed", "sm750_flip_settle",
                 "sm750_present_staged_frame"):
        start = re.search(r"^static [^\n]*\b" + name + r"\(", text, re.M).start()
        bodies.append(text[start:text.index("\n}", start) + 2])
    return FLIP_PREFIX + "\n".join(bodies) + FLIP_TESTS


def upload_test():
    text = (ROOT / "src/sm750_drm.c").read_text()
    bodies = []
    for name in ("sm750_dma_complete_active", "sm750_dma_submit_pending", "sm750_dma_drain",
                 "sm750_dma_narrow_row", "sm750_shadow_upload_one"):
        start = re.search(r"^static [^\n]*\b" + name + r"\(", text, re.M).start()
        bodies.append(text[start:text.index("\n}", start) + 2])
    return UPLOAD_PREFIX + "\n".join(bodies) + UPLOAD_TESTS


def main():
    text = (ROOT / "src/sm750_motion_impl.h").read_text()
    bodies = []
    for name in ("sm750_motion_wait", "sm750_motion_recover", "sm750_motion_prepare",
                 "sm750_motion_copy", "sm750_motion_selftest"):
        start = re.search(r"^static [^\n]*\b" + name + r"\(", text, re.M).start()
        bodies.append(text[start:text.index("\n}", start) + 2])
    with tempfile.TemporaryDirectory(prefix="sm750-motion-engine-") as folder:
        for name, program in (("engine", PREFIX + "\n".join(bodies) + TESTS),
                              ("upload", upload_test()), ("flip", flip_test())):
            source, binary = Path(folder) / (name + ".c"), Path(folder) / name
            source.write_text(program)
            compiler = shlex.split(os.environ.get("CC", "cc"))
            subprocess.run(compiler + ["-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                                       "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                                       "-I", str(ROOT / "src"), str(source), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
