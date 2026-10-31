/* SPDX-License-Identifier: GPL-2.0-only */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "../src/sm750_motion.h"

#define STRIDE 2560
#define HEIGHT 192
#define OUTPUT 2048

static void image(u32 *p, unsigned int width, int wx, int wy, unsigned int tick)
{
	int x, y;
	for (y = 0; y < HEIGHT; y++)
		for (x = 0; x < (int)width; x++) {
			u32 v = ((u32)x * 98317U + (u32)y * 2654435761U) & 0xffffffU;
			if (x >= wx && x < wx + 900 && y >= wy && y < wy + 140)
				v = ((u32)(x - wx) * 123457U ^ (u32)(y - wy) * 98765431U) & 0xffffffU;
			/* A changing widget inside the moving window must not be reused. */
			if (tick && x >= wx + 200 && x < wx + 230 && y >= wy + 30 && y < wy + 40)
				v ^= tick;
			p[(size_t)y * STRIDE + x] = v;
		}
}

static void check_motion(unsigned int width, int dx, int dy, int wx, int wy)
{
	u32 *old = calloc(STRIDE * HEIGHT, sizeof(u32));
	u32 *now = calloc(STRIDE * HEIGHT, sizeof(u32));
	u8 *needed = calloc(OUTPUT * HEIGHT, 1);
	struct sm750_motion_plan *plan = calloc(1, sizeof(*plan));
	struct sm750_motion_vector candidates[SM750_MOTION_MAX_CANDIDATES];
	unsigned int n, i, best = 0, winner = 0;
	assert(old && now && needed && plan);
	image(old, width, wx, wy, 0);
	image(now, width, wx + dx, wy + dy, 7);
	sm750_motion_damage(now, old, width, HEIGHT, STRIDE, OUTPUT, 2, false, needed);
	n = sm750_motion_candidates(candidates, dx, dy, dx, dy);
	assert(n <= SM750_MOTION_MAX_CANDIDATES);
	for (i = 0; i < n; i++) {
		unsigned int score = sm750_motion_score(now, old, width, HEIGHT,
			STRIDE, candidates[i].x, candidates[i].y);
		if (score > best) { best = score; winner = i; }
	}
	assert(best && candidates[winner].x == dx && candidates[winner].y == dy);
	assert(sm750_motion_build(now, old, width, HEIGHT, STRIDE, OUTPUT,
		dx, dy, 0, needed, plan));
	assert(plan->pixels >= SM750_MOTION_MIN_PIXELS);
	for (i = 0; i < plan->count; i++) {
		const struct sm750_motion_rect *r = &plan->rects[i];
		assert(r->x2 <= OUTPUT && r->y2 <= HEIGHT && r->x1 < r->x2 && r->y1 < r->y2);
		assert((int)r->x1 - plan->dx >= 0 && (int)r->x2 - plan->dx <= OUTPUT);
		assert((int)r->y1 - plan->dy >= 0 && (int)r->y2 - plan->dy <= HEIGHT);
	}
	/* Identical images and cursor-only movement produce no reusable work. */
	sm750_motion_damage(old, old, width, HEIGHT, STRIDE, OUTPUT, 2, false, needed);
	assert(!sm750_motion_score(old, old, width, HEIGHT, STRIDE, dx, dy));
	assert(!sm750_motion_build(old, old, width, HEIGHT, STRIDE, OUTPUT,
		dx, dy, 0, needed, plan));
	/* Forced refinement covers the whole image even with identical sources. */
	sm750_motion_damage(old, old, width, HEIGHT, STRIDE, OUTPUT, 2, true, needed);
	for (i = 0; i < OUTPUT * HEIGHT; i++) assert(needed[i] == 1);
	free(plan); free(needed); free(now); free(old);
}

static void rounding(unsigned int width)
{
	int remainder = 0, total = 0;
	for (int i = 0; i < (int)width; i++)
		total += sm750_motion_displacement(1, width, OUTPUT, &remainder);
	assert(total == OUTPUT && remainder == 0);
	for (int i = 0; i < (int)width; i++)
		total += sm750_motion_displacement(-1, width, OUTPUT, &remainder);
	assert(total == 0 && remainder == 0);
}

static void bounded_plan(void)
{
	u32 *old = calloc(STRIDE * HEIGHT, sizeof(u32));
	u32 *now = calloc(STRIDE * HEIGHT, sizeof(u32));
	u8 *needed = malloc(OUTPUT * HEIGHT);
	struct sm750_motion_plan *plan = calloc(1, sizeof(*plan));
	struct sm750_motion_vector candidates[SM750_MOTION_MAX_CANDIDATES];
	assert(old && now && needed && plan);
	for (unsigned int y = 0; y < HEIGHT; y++) {
		for (unsigned int x = 0; x < OUTPUT; x++)
			old[y * STRIDE + x] = y * STRIDE + x;
		for (unsigned int x = 0; x < OUTPUT; x++) {
			now[y * STRIDE + x] = x >= 15 ? old[y * STRIDE + x - 15] : 0xffffffffU;
			if ((x + y % 4) % 96 < 16) now[y * STRIDE + x] ^= 0xffffff;
		}
	}
	memset(needed, 1, OUTPUT * HEIGHT);
	assert(!sm750_motion_build(now, old, OUTPUT, HEIGHT, STRIDE, OUTPUT,
		15, 0, 0, needed, plan));
	assert(plan->count == SM750_MOTION_MAX_RECTS);
	for (unsigned int i = 0; i < OUTPUT * HEIGHT; i++) assert(needed[i] == 1);
	assert(sm750_motion_candidates(candidates, 15, 10, 50, 25) == 18);
	assert(!sm750_motion_candidates(candidates, 0, 0, 0, 0));
	free(plan); free(needed); free(now); free(old);
}

int main(void)
{
	unsigned int widths[] = {2048, 2464, 2560};
	for (unsigned int w = 0; w < 3; w++) {
		for (int dx = -15; dx <= 15; dx += 15)
			for (int dy = -10; dy <= 10; dy += 10)
				if (dx || dy) check_motion(widths[w], dx, dy, 400, 25);
		check_motion(widths[w], -15, -10, 0, 0);
		check_motion(widths[w], 15, 10, widths[w] - 900, HEIGHT - 140);
		rounding(widths[w]);
	}
	assert(!sm750_motion_vector_valid(0, 0));
	assert(!sm750_motion_vector_valid(257, 0));
	assert(!sm750_motion_vector_valid(0, -257));
	bounded_plan();
	puts("Motion planner: direction, clipping, changed content, stationary images and rational rounding passed");
	return 0;
}
