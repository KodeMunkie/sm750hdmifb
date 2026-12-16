#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run actual motion/worker bodies against an in-memory display and fake clock.

No module is loaded. The rendering adapter deliberately depends on screen
position so approximate copies differ from an exact settled image.
"""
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
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sm750_motion.h"
typedef uint16_t u16;
typedef uint64_t u64;
typedef int32_t s32;
typedef int64_t s64;
typedef long long atomic64_t;
struct work_struct { bool pending; };
struct delayed_work { struct work_struct work; unsigned long expires; };
struct drm_rect { int x1, y1, x2, y2; };
struct iosys_map { void *vaddr; };
#define IOSYS_MAP_INIT_VADDR(p) { .vaddr = (p) }
#define SM750_DRM_MAX_WIDTH 2560
#define SM750_DRM_MAX_HEIGHT 192
#define SM750_DRM_PHYSICAL_MAX_WIDTH 2048
#define SM750_DRM_MAX_DAMAGE_RECTS 32
#define SM750_DRM_DMA_BATCH_ROWS 128
#define SM750_DRM_DMA_BATCH_ROW_SIZE 4096
#define SM750LE 1
#define GFP_KERNEL 0
#define noinline_for_stack
#define READ_ONCE(v) (v)
#define WRITE_ONCE(v, x) ((v) = (x))
#define min(a,b) ((a) < (b) ? (a) : (b))
#define clamp_t(t,v,lo,hi) ((t)(v) < (t)(lo) ? (t)(lo) : ((t)(v) > (t)(hi) ? (t)(hi) : (t)(v)))
#define DIV_ROUND_UP(n,d) (((n)+(d)-1)/(d))
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define to_delayed_work(p) container_of(p, struct delayed_work, work)
#define drm_warn(...) ((void)0)
#define lockdep_assert_held(p) assert(*(p) == 1)
#define msecs_to_jiffies(n) (n)
#define time_after_eq(a,b) ((long)((a)-(b)) >= 0)
static unsigned long jiffies;
static bool motion_reuse = true, sharpen = true;
static unsigned int dma_batch_rows = 16;
static void mutex_lock(int *p) { assert(!*p); *p = 1; }
static void mutex_unlock(int *p) { assert(*p == 1); *p = 0; }
static void atomic64_set(atomic64_t *p, long long v) { *p = v; }
static long long atomic64_read(atomic64_t *p) { return *p; }
static void atomic64_inc(atomic64_t *p) { ++*p; }
static void atomic64_add(long long n, atomic64_t *p) { *p += n; }
static bool fail_allocation;
static void *kvcalloc(size_t n, size_t size, int flags) {
    (void)flags;
    if (fail_allocation) return NULL;
    return calloc(n, size);
}
static void *kvzalloc(size_t n, int flags) { return kvcalloc(n, 1, flags); }
#define kvfree free
static int sm750_get_chip_type(void) { return 0; }
static void queue_work(void *q, struct work_struct *w) { assert(q); w->pending = true; }
static void mod_delayed_work(void *q, struct delayed_work *w, unsigned long delay) {
    assert(q); w->work.pending = true; w->expires = jiffies + delay;
}
static struct delayed_work *rearm_on_cancel;
static void cancel_work_sync(struct work_struct *w) {
    if (rearm_on_cancel) { rearm_on_cancel->work.pending = true; rearm_on_cancel = NULL; }
    w->pending = false;
}
static void cancel_delayed_work_sync(struct delayed_work *w) { w->work.pending = false; }
static void (*row_hook)(void);
static void cond_resched(void) { if (row_hook) { void (*f)(void) = row_hook; row_hook = NULL; f(); } }
"""

DEVICE = r"""
struct sm750_drm_device {
    int drm, async_lock, shadow_lock;
    void *shadow_workqueue;
    struct work_struct shadow_work;
    struct sm750_motion_state motion;
    atomic64_t motion_cursor;
    u32 shadow_source_width, shadow_source_height, scanout_pitch;
    u32 scanout_offset, backbuffer_offset, spare_offset, shadow_upload_offset;
    u32 visible_offset;
    bool flip_pending;
    bool rgb565, backbuffer_ready, backbuffer_mirror, softscale_active;
    bool shadow_source_snapshot_valid, rgb565_scanout_snapshot_valid;
    bool staging_measure, async_stopping, async_source_valid;
    size_t dma_batch_limit;
    u32 *async_source, *shadow_source_snapshot;
    u16 *rgb565_scanout_snapshot;
    struct drm_rect async_damage[32];
    unsigned int async_damage_count;
    u16 *vram, *original_snapshot;
};
static int copy_calls, fail_copy_at, selftest_error;
static bool fail_flip, fail_recovery, triple, flip_lost;
static unsigned int writes;
static unsigned int output_width(const struct sm750_drm_device *s) { return s->softscale_active ? 2048 : s->shadow_source_width; }
static unsigned int physical_stride(const struct sm750_drm_device *s) { return s->scanout_pitch / 2; }
static int sm750_motion_selftest(struct sm750_drm_device *s) {
    if (selftest_error) return selftest_error;
    s->motion.tested = true; return 0;
}
static bool sm750_motion_recover(struct sm750_drm_device *s) {
    s->motion.blocked = fail_recovery; return !fail_recovery;
}
static int sm750_motion_copy(struct sm750_drm_device *s,
        u32 src, u32 dst, u32 pitch, u32 sx, u32 sy, u32 dx, u32 dy,
        u32 width, u32 height) {
    assert(!s->motion.blocked && s->shadow_lock);
    assert(src != dst && sx + width <= output_width(s) && dx + width <= output_width(s));
    assert(sy + height <= 192 && dy + height <= 192);
    assert(dst != s->visible_offset && dst != s->scanout_offset && src == s->scanout_offset);
    ++copy_calls;
    if (copy_calls == fail_copy_at) return -ETIMEDOUT;
    for (u32 y = 0; y < height; ++y)
        memcpy(s->vram + dst / 2 + (dy+y)*pitch/2 + dx,
               s->vram + src / 2 + (sy+y)*pitch/2 + sx, width * 2);
    return 0;
}
static u16 pixel(const u32 *row, unsigned int x, unsigned int y, unsigned int width, unsigned int ow) {
    unsigned int source = x * width / ow;
    unsigned int next = min(source + 1, width - 1);
    return (u16)((row[source] * 3U + row[next]) ^ (x * 73U + y * 59U));
}
static void render(struct sm750_drm_device *s, const u32 *row, unsigned int y,
        unsigned int x1, unsigned int x2) {
    assert(!s->motion.blocked);
    for (unsigned int x = x1; x < x2; x++) {
        u16 value = pixel(row, x, y, s->shadow_source_width, output_width(s));
        s->vram[s->shadow_upload_offset / 2 + y * physical_stride(s) + x] = value;
        if (s->backbuffer_mirror)
            s->vram[(s->shadow_upload_offset == s->scanout_offset ? s->backbuffer_offset : s->scanout_offset) / 2 + y * physical_stride(s) + x] = value;
        s->rgb565_scanout_snapshot[y * 2048 + x] = value;
        writes++;
    }
}
static void sm750_softscale_upload_span(struct sm750_drm_device *s, const u32 *row,
        unsigned int y, unsigned int x1, unsigned int x2) {
    unsigned int a = x1 * output_width(s) / s->shadow_source_width;
    unsigned int b = DIV_ROUND_UP(x2 * output_width(s), s->shadow_source_width);
    render(s, row, y, a > 2 ? a - 2 : 0, min(b + 2, output_width(s)));
}
static void sm750_unscaled_upload_span(struct sm750_drm_device *s, const u32 *row,
        unsigned int y, unsigned int x, unsigned int count) {
    render(s, row - x, y, x, x + count);
}
static void sm750_shadow_finish_uploads(struct sm750_drm_device *s) { (void)s; }
static void sm750_shadow_source_rect_locked(struct sm750_drm_device *s,
        const struct iosys_map *source, unsigned int pitch, bool async,
        const struct drm_rect *rect) {
    const u32 *pixels = async ? s->async_source : source->vaddr;
    assert(pitch == 2560 * 4);
    for (int y = rect->y1; y < rect->y2; y++) {
        render(s, pixels + y * 2560, y, 0, output_width(s));
        memcpy(s->shadow_source_snapshot + y * 2560, pixels + y * 2560,
               s->shadow_source_width * 4);
    }
    s->shadow_source_snapshot_valid = s->rgb565_scanout_snapshot_valid = true;
}
static void flip_failed(struct sm750_drm_device *s) {
    if (s->flip_pending) s->backbuffer_offset = s->spare_offset;
    s->flip_pending = s->backbuffer_ready = false; s->backbuffer_mirror = true;
    s->shadow_upload_offset = s->scanout_offset;
    s->shadow_source_snapshot_valid = s->rgb565_scanout_snapshot_valid = false;
}
/* With three buffers a flip stays pending until the next one is presented. */
static bool sm750_present_staged_frame(struct sm750_drm_device *s) {
    if (fail_flip) { flip_failed(s); return false; }
    u32 old = s->scanout_offset;
    if (s->flip_pending) s->visible_offset = old;
    s->scanout_offset = s->backbuffer_offset;
    if (triple) {
        s->backbuffer_offset = s->spare_offset; s->spare_offset = old;
        s->flip_pending = true;
    } else {
        s->backbuffer_offset = old; s->visible_offset = s->scanout_offset;
    }
    assert(s->backbuffer_offset != s->visible_offset && s->backbuffer_offset != s->scanout_offset);
    s->shadow_upload_offset = s->scanout_offset;
    return true;
}
static bool sm750_flip_settle(struct sm750_drm_device *s) {
    if (!s->flip_pending || !flip_lost) return true;
    flip_failed(s);
    return false;
}
static bool sm750_begin_staged_frame(struct sm750_drm_device *s,
        const struct drm_rect *r, unsigned int n, bool async) {
    (void)s; (void)r; (void)n; assert(async); return false;
}
static void sm750_damage_add_bounded(struct drm_rect *r, unsigned int *n, const struct drm_rect *full) {
    r[0] = *full; *n = 1;
}
"""

TESTS = r"""
static void image(struct sm750_drm_device *s, int wx, int wy) {
    for (unsigned int y = 0; y < 192; y++)
        for (unsigned int x = 0; x < s->shadow_source_width; x++) {
            u32 v = (x * 98317U + y * 2654435761U) & 0xffffffU;
            if ((int)x >= wx && (int)x < wx+900 && (int)y >= wy && (int)y < wy+140)
                v = ((x-wx)*123457U ^ (y-wy)*98765431U) & 0xffffffU;
            s->async_source[y*2560+x] = v;
        }
}
static void queued(struct sm750_drm_device *s) {
    s->async_damage_count = 1;
    s->async_damage[0] = (struct drm_rect){0,0,s->shadow_source_width,192};
    sm750_async_shadow_work(&s->shadow_work);
}
static unsigned int differences(struct sm750_drm_device *s, unsigned int offset) {
    unsigned int n = 0;
    for (unsigned int y = 0; y < 192; y++)
        for (unsigned int x = 0; x < output_width(s); x++)
            n += s->vram[offset/2 + y*physical_stride(s)+x] != pixel(s->async_source+y*2560,x,y,s->shadow_source_width,output_width(s));
    return n;
}
static void setup(struct sm750_drm_device *s, unsigned int width) {
    memset(s,0,sizeof(*s));
    selftest_error = fail_copy_at = copy_calls = 0;
    fail_flip = fail_recovery = fail_allocation = flip_lost = false; motion_reuse = true; jiffies = 0; writes = 0;
    s->shadow_source_width = width; s->shadow_source_height = 192; s->scanout_pitch = ((min(width,2048)*2+15)/16)*16;
    s->backbuffer_offset = s->scanout_pitch*192;
    s->spare_offset = triple ? 2 * s->backbuffer_offset : 0;
    s->rgb565 = s->backbuffer_ready = s->async_source_valid = true;
    s->softscale_active = width > 2048; s->shadow_workqueue = s;
    s->async_source = calloc(2560*192,4);
    s->shadow_source_snapshot = calloc(2560*192,4);
    s->rgb565_scanout_snapshot = s->original_snapshot = calloc(2048*192,2);
    s->vram = calloc(s->scanout_pitch*192*3,1);
    assert(s->async_source && s->shadow_source_snapshot && s->vram && s->original_snapshot);
    image(s,400,25); queued(s); queued(s); /* Establish source and cursor histories. */
}
static void teardown(struct sm750_drm_device *s) {
    sm750_async_quiesce(s);
    assert(!s->motion.refine_work.work.pending && !s->shadow_work.pending);
    sm750_motion_free(s);
    free(s->original_snapshot); free(s->shadow_source_snapshot); free(s->async_source); free(s->vram);
}
static void move(struct sm750_drm_device *s, int x, int y) {
    image(s,400+x,25+y);
    atomic64_set(&s->motion_cursor, ((u64)(u32)x << 32) | (u32)y);
    queued(s);
}
static void settle(struct sm750_drm_device *s) {
    jiffies = s->motion.deadline;
    assert(s->motion.refine_work.work.pending);
    s->motion.refine_work.work.pending = false;
    sm750_motion_refine_work(&s->motion.refine_work.work);
    assert(s->shadow_work.pending);
    s->shadow_work.pending = false;
    sm750_async_shadow_work(&s->shadow_work);
    assert(!s->motion.dirty && !differences(s,s->scanout_offset));
}
static void normal(unsigned int width, int dx, int dy) {
    struct sm750_drm_device s;
    setup(&s,width); writes = 0; move(&s,dx,dy);
    assert(s.motion.dirty && s.motion.reused_pixels > 8192 && s.motion.tested);
    assert(writes < output_width(&s)*192); /* Actual worker skips conversion for copied interiors. */
    unsigned long deadline = s.motion.deadline;
    jiffies = 80;
    s.async_source[5*2560+20] ^= 0xffffff;
    queued(&s); /* A clock/widget update cannot postpone settling. */
    assert(s.motion.deadline == deadline && s.motion.dirty);
    settle(&s);
    assert(s.motion.refinements == 1);
    move(&s,dx+15,dy+10);
    assert(s.motion.dirty);
    motion_reuse = false; /* No new application damage after disabling. */
    settle(&s);
    assert(s.motion.refinements == 2);
    teardown(&s);
}
static void queued_rect(struct sm750_drm_device *s, struct drm_rect r) {
    s->async_damage_count = 1;
    s->async_damage[0] = r;
    sm750_async_shadow_work(&s->shadow_work);
}
/* Damage below one plan's minimum never copies or compares the source. */
static void small_damage(unsigned int width) {
    struct sm750_drm_device s;
    setup(&s,width);
    memset(s.motion.source, 0x5a, 2560*192*4);
    long long searches = s.motion.content_searches, reused = s.motion.reused_pixels;
    assert(!s.motion.dirty);
    s.async_source[100*2560+30] ^= 0xffffff;
    jiffies += SM750_MOTION_CONTENT_INTERVAL_MS;
    queued_rect(&s,(struct drm_rect){30,100,31,101});
    for (unsigned int i=0; i<2560*192; i++) assert(s.motion.source[i] == 0x5a5a5a5aU);
    assert(!s.motion.dirty && s.motion.reused_pixels == reused &&
           s.motion.content_searches == searches);
    assert(!differences(&s,s.scanout_offset)); /* The ordinary path drew it. */
    teardown(&s);
}
/* A move reported as partial damage copies and inspects only damaged rows. */
static void partial_move(unsigned int width, bool cursor) {
    struct sm750_drm_device s;
    setup(&s,width);
    memset(s.motion.source, 0x5a, 2560*192*4);
    jiffies += SM750_MOTION_CONTENT_INTERVAL_MS;
    image(&s,415,35);
    if (cursor) atomic64_set(&s.motion_cursor, ((u64)15 << 32) | 10);
    writes = 0;
    queued_rect(&s,(struct drm_rect){400,25,1315,175});
    assert(s.motion.dirty && s.motion.reused_pixels > 8192);
    assert(writes < output_width(&s)*150);
    for (unsigned int y=0; y<192; y++)
        if (y < 25 || y >= 175)
            for (unsigned int x=0; x<width; x++) assert(s.motion.source[y*2560+x] == 0x5a5a5a5aU);
    for (unsigned int y=0; y<192; y++)
        if (y < 25 || y >= 175)
            for (unsigned int x=0; x<output_width(&s); x++)
                assert(s.vram[s.scanout_offset/2 + y*physical_stride(&s)+x] ==
                       pixel(s.async_source+y*2560,x,y,width,output_width(&s)));
    settle(&s);
    teardown(&s);
}
static void fractional(void) {
    struct sm750_drm_device s;
    setup(&s,2464);
    for (int x=1; x<=40; x++) { jiffies += 10; move(&s,x,0); }
    assert(s.motion.dirty && s.motion.reused_pixels > 8192);
    assert(s.motion.remainder >= -1232 && s.motion.remainder <= 1232);
    settle(&s); teardown(&s);
}
static void software_cursor(unsigned int width, int dx, int dy) {
    struct sm750_drm_device s;
    setup(&s,width);
    jiffies = SM750_MOTION_CONTENT_INTERVAL_MS;
    image(&s,400+dx,25+dy);
    /* No DRM cursor position event, and XRGB padding differs across frames. */
    for (unsigned int y=0; y<192; y++)
        for (unsigned int x=0; x<width; x++) s.async_source[y*2560+x] |= 0xff000000U;
    writes = 0; queued(&s);
    assert(!s.motion_cursor);
    assert(s.motion.dirty && s.motion.reused_pixels > 8192);
    assert(s.motion.content_searches && s.motion.content_proposals);
    assert(writes < output_width(&s)*192);
    settle(&s);
    assert(!s.motion.dirty && !differences(&s,s.scanout_offset));
    teardown(&s);
}
static void failure(int kind) {
    struct sm750_drm_device s;
    setup(&s,2464);
    if (kind == 0) selftest_error = -EIO;
    if (kind == 1) fail_copy_at = 2;
    if (kind == 2) fail_flip = true;
    if (kind == 3) { fail_copy_at = 2; fail_recovery = true; }
    move(&s,15,10);
    assert(s.motion.failed && s.motion.fallbacks == 1);
    if (kind == 3) {
        assert(s.motion.blocked);
        unsigned int before = writes; queued(&s); assert(writes == before);
    } else {
        assert(!s.motion.dirty && !differences(&s,s.scanout_offset));
        if (kind == 2) assert(!differences(&s,s.backbuffer_offset));
    }
    teardown(&s);
}
/* A queued frame never appears: any later update must repaint both candidates. */
static void lost_flip(unsigned int width) {
    struct sm750_drm_device s;
    setup(&s,width);
    move(&s,15,10); move(&s,30,20);
    assert(s.flip_pending && s.motion.dirty && s.visible_offset != s.scanout_offset);
    flip_lost = true;
    s.async_source[100*2560+30] ^= 0xffffff;
    queued_rect(&s,(struct drm_rect){30,100,31,101});
    assert(!s.backbuffer_ready && s.backbuffer_mirror && !s.flip_pending);
    assert(s.backbuffer_offset == s.visible_offset);
    assert(!differences(&s,s.scanout_offset) && !differences(&s,s.visible_offset));
    teardown(&s);
}
static struct sm750_drm_device *inject_device;
static void inject_new_source(void) {
    inject_device->async_source[0] ^= 0xffffffU;
    inject_device->async_damage_count = 1;
    inject_device->async_damage[0] = (struct drm_rect){0,0,1,1};
}
static void generation(void) {
    struct sm750_drm_device s;
    setup(&s,2560);
    inject_device = &s; row_hook = inject_new_source;
    move(&s,15,10); /* Inject a newer mailbox generation during conversion. */
    assert(s.motion.dirty);
    settle(&s); /* The later generation, not the frozen old source, must win. */
    teardown(&s);
}
static void scenarios(void) {
    unsigned int widths[] = {1280,1366,1920,2048,2464,2560};
    for (unsigned int w=0; w<sizeof(widths)/sizeof(widths[0]); w++)
        for (int dx=-15; dx<=15; dx+=15)
            for (int dy=-10; dy<=10; dy+=10)
                if (dx || dy) normal(widths[w],dx,dy);
    for (unsigned int w=0; w<sizeof(widths)/sizeof(widths[0]); w++) {
        software_cursor(widths[w],15,10);
        software_cursor(widths[w],-15,-10);
        software_cursor(widths[w],61,0);
        software_cursor(widths[w],0,80);
        software_cursor(widths[w],0,-80);
    }
    for (unsigned int w=0; w<sizeof(widths)/sizeof(widths[0]); w++) {
        small_damage(widths[w]);
        partial_move(widths[w], true);
        partial_move(widths[w], false);
    }
    fractional(); generation();
    struct sm750_drm_device shutdown;
    setup(&shutdown,2464); move(&shutdown,15,10);
    rearm_on_cancel = &shutdown.motion.refine_work; /* Running worker rearms during quiesce. */
    teardown(&shutdown);
    for (int kind=0; kind<4; kind++) failure(kind);
    struct sm750_drm_device s;
    setup(&s,2464); /* Recreate the lazy allocation failure without changing live prerequisites. */
    sm750_motion_free(&s); fail_allocation = true;
    move(&s,15,10);
    assert(s.motion.failed && !s.motion.source && !differences(&s,s.scanout_offset));
    teardown(&s);
}
int main(void) {
    scenarios();
    triple = true;
    scenarios();
    lost_flip(1920); lost_flip(2560);
    puts("Actual motion worker: two and three buffers, damage-row gating, software-cursor reuse, 1280/1366/1920 physical strides, exact settle, disable, generation races, failures and shutdown passed");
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
    impl = (ROOT / "src/sm750_motion_impl.h").read_text()
    start = driver.index("struct sm750_motion_state {")
    state = driver[start:driver.index("\n};", start) + 3]
    bodies = "\n".join(function(impl, name) for name in (
        "sm750_motion_free", "sm750_motion_allocate", "sm750_motion_refine_work",
        "sm750_motion_exact", "sm750_motion_frame"))
    bodies += function(driver, "sm750_async_shadow_work")
    bodies += function(driver, "sm750_async_quiesce")
    with tempfile.TemporaryDirectory(prefix="sm750-motion-runtime-") as folder:
        source = Path(folder) / "motion.c"
        binary = Path(folder) / "motion"
        source.write_text(PREFIX + state + DEVICE + bodies + TESTS)
        compiler = shlex.split(os.environ.get("CC", "cc"))
        subprocess.run(compiler + ["-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                                   "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                                   "-I", str(ROOT / "src"), str(source), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
