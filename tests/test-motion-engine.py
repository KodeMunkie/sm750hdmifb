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
#define ALIGN(n,a) (((n)+(a)-1)&~((a)-1))
#define IS_ALIGNED(n,a) (!((n)&((a)-1)))
#define WRITE_ONCE(v,x) ((v)=(x))
#define drm_err(...) ((void)0)
#define drm_info(...) ((void)0)
#define lockdep_assert_held(p) assert(*(p)==1)
struct sm750_drm_device {
    int drm, shadow_lock;
    unsigned char *regs, *vram;
    u32 cursor_offset, scanout_offset, backbuffer_offset, scanout_frame_size;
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


def main():
    text = (ROOT / "src/sm750_motion_impl.h").read_text()
    bodies = []
    for name in ("sm750_motion_wait", "sm750_motion_recover", "sm750_motion_prepare",
                 "sm750_motion_copy", "sm750_motion_selftest"):
        start = re.search(r"^static [^\n]*\b" + name + r"\(", text, re.M).start()
        bodies.append(text[start:text.index("\n}", start) + 2])
    with tempfile.TemporaryDirectory(prefix="sm750-motion-engine-") as folder:
        source, binary = Path(folder) / "engine.c", Path(folder) / "engine"
        source.write_text(PREFIX + "\n".join(bodies) + TESTS)
        compiler = shlex.split(os.environ.get("CC", "cc"))
        subprocess.run(compiler + ["-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                                   "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                                   "-I", str(ROOT / "src"), str(source), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
