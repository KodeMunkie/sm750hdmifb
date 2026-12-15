/* SPDX-License-Identifier: GPL-2.0-only */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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

/* A row mask covering every changed row must give exactly the unmasked
 * result, without reading unmasked rows of now: poison them to prove it.
 */
static void check_masked(const u32 *now, const u32 *old, unsigned int width,
		unsigned int ow, int dx, int dy,
		const struct sm750_motion_vector *candidates, unsigned int count)
{
	u32 *poisoned = malloc(STRIDE * HEIGHT * sizeof(u32));
	u8 *full = calloc(OUTPUT * HEIGHT, 1), *masked = calloc(OUTPUT * HEIGHT, 1);
	struct sm750_motion_plan *a = calloc(1, sizeof(*a)), *b = calloc(1, sizeof(*b));
	struct sm750_motion_index *index = calloc(1, sizeof(*index));
	struct sm750_motion_vector va[SM750_MOTION_CONTENT_CANDIDATES];
	struct sm750_motion_vector vb[SM750_MOTION_CONTENT_CANDIDATES];
	u8 rows[HEIGHT];
	unsigned int y, i, na, nb, marked = 0;
	assert(poisoned && full && masked && a && b && index);
	memcpy(poisoned, now, STRIDE * HEIGHT * sizeof(u32));
	for (y = 0; y < HEIGHT; y++) {
		rows[y] = !sm750_motion_equal(now + (size_t)y * STRIDE,
			old + (size_t)y * STRIDE, width);
		marked += rows[y];
		if (!rows[y])
			for (i = 0; i < width; i++)
				poisoned[(size_t)y * STRIDE + i] = 0x00a5a5a5U ^ (i * 2654435761U);
	}
	assert(marked && marked < HEIGHT);
	sm750_motion_damage(now, old, width, HEIGHT, STRIDE, ow, 2, false, full);
	sm750_motion_damage_rows(poisoned, old, width, HEIGHT, STRIDE, ow, 2, false, rows, masked);
	for (y = 0; y < HEIGHT; y++)
		if (rows[y])
			assert(!memcmp(full + y * ow, masked + y * ow, ow));
		else
			for (i = 0; i < ow; i++) assert(!full[y * ow + i]);
	for (i = 0; i < count; i++)
		assert(sm750_motion_score(now, old, width, HEIGHT, STRIDE,
				candidates[i].x, candidates[i].y) ==
		       sm750_motion_score_rows(poisoned, old, width, HEIGHT, STRIDE, rows,
				candidates[i].x, candidates[i].y));
	na = sm750_motion_content_candidates(now, old, width, HEIGHT, STRIDE, index, va);
	nb = sm750_motion_content_candidates_rows(poisoned, old, width, HEIGHT, STRIDE,
		rows, index, vb);
	assert(na == nb && !memcmp(va, vb, na * sizeof(*va)));
	assert(sm750_motion_build(now, old, width, HEIGHT, STRIDE, ow, dx, dy, 0, full, a) ==
	       sm750_motion_build_rows(poisoned, old, width, HEIGHT, STRIDE, ow, rows,
			dx, dy, 0, masked, b));
	assert(a->count == b->count && a->pixels == b->pixels && a->dx == b->dx &&
	       a->dy == b->dy && a->remainder == b->remainder);
	assert(!memcmp(a->rects, b->rects, a->count * sizeof(*a->rects)));
	free(index); free(b); free(a); free(masked); free(full); free(poisoned);
}

static void check_motion(unsigned int width, int dx, int dy, int wx, int wy)
{
	u32 *old = calloc(STRIDE * HEIGHT, sizeof(u32));
	u32 *now = calloc(STRIDE * HEIGHT, sizeof(u32));
	u8 *needed = calloc(OUTPUT * HEIGHT, 1);
	struct sm750_motion_plan *plan = calloc(1, sizeof(*plan));
	struct sm750_motion_index *index = calloc(1, sizeof(*index));
	struct sm750_motion_vector candidates[SM750_MOTION_MAX_CANDIDATES];
	struct sm750_motion_vector content[SM750_MOTION_CONTENT_CANDIDATES];
	unsigned int n, i, best = 0, winner = 0;
	unsigned int ow = width < OUTPUT ? width : OUTPUT;
	assert(old && now && needed && plan && index);
	image(old, width, wx, wy, 0);
	image(now, width, wx + dx, wy + dy, 7);
	sm750_motion_damage(now, old, width, HEIGHT, STRIDE, ow, 2, false, needed);
	n = sm750_motion_candidates(candidates, dx, dy, dx, dy);
	assert(n <= SM750_MOTION_MAX_CANDIDATES);
	for (i = 0; i < n; i++) {
		unsigned int score = sm750_motion_score(now, old, width, HEIGHT,
			STRIDE, candidates[i].x, candidates[i].y);
		if (score > best) { best = score; winner = i; }
	}
	assert(best && candidates[winner].x == dx && candidates[winner].y == dy);
	n = sm750_motion_content_candidates(now, old, width, HEIGHT, STRIDE, index, content);
	assert(n && n <= SM750_MOTION_CONTENT_CANDIDATES);
	for (i = 0; i < n; i++)
		if (content[i].x == dx && content[i].y == dy) break;
	assert(i < n); /* Software cursor: the source image supplies the real vector. */
	assert(sm750_motion_build(now, old, width, HEIGHT, STRIDE, ow,
		dx, dy, 0, needed, plan));
	assert(plan->pixels >= SM750_MOTION_MIN_PIXELS);
	for (i = 0; i < plan->count; i++) {
		const struct sm750_motion_rect *r = &plan->rects[i];
		assert(r->x2 <= ow && r->y2 <= HEIGHT && r->x1 < r->x2 && r->y1 < r->y2);
		assert((int)r->x1 - plan->dx >= 0 && (int)r->x2 - plan->dx <= (int)ow);
		assert((int)r->y1 - plan->dy >= 0 && (int)r->y2 - plan->dy <= HEIGHT);
	}
	check_masked(now, old, width, ow, dx, dy, candidates, n ? n : 1);
	/* Identical images and cursor-only movement produce no reusable work. */
	sm750_motion_damage(old, old, width, HEIGHT, STRIDE, ow, 2, false, needed);
	assert(!sm750_motion_score(old, old, width, HEIGHT, STRIDE, dx, dy));
	assert(!sm750_motion_build(old, old, width, HEIGHT, STRIDE, ow,
		dx, dy, 0, needed, plan));
	assert(!sm750_motion_content_candidates(old, old, width, HEIGHT, STRIDE, index, content));
	/* Forced refinement covers the whole image even with identical sources. */
	sm750_motion_damage(old, old, width, HEIGHT, STRIDE, ow, 2, true, needed);
	for (i = 0; i < ow * HEIGHT; i++) assert(needed[i] == 1);
	free(index); free(plan); free(needed); free(now); free(old);
}

static void rounding(unsigned int width)
{
	int remainder = 0, total = 0;
	unsigned int ow = width < OUTPUT ? width : OUTPUT;
	for (int i = 0; i < (int)width; i++)
		total += sm750_motion_displacement(1, width, ow, &remainder);
	assert(total == (int)ow && remainder == 0);
	for (int i = 0; i < (int)width; i++)
		total += sm750_motion_displacement(-1, width, ow, &remainder);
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

static void padding_and_collisions(void)
{
	u32 a[SM750_MOTION_MIN_RUN], b[SM750_MOTION_MIN_RUN];
	struct sm750_motion_index *index = calloc(1, sizeof(*index));
	struct sm750_motion_vector vectors[SM750_MOTION_CONTENT_CANDIDATES];

	assert(index);
	for (unsigned int i = 0; i < SM750_MOTION_MIN_RUN; i++) {
		a[i] = 1000;
		b[i] = a[i] | 0xff000000U;
	}
	assert(sm750_motion_equal(a, b, SM750_MOTION_MIN_RUN));
	assert(sm750_motion_hash(a) == sm750_motion_hash(b));
	assert(!sm750_motion_content_candidates(b, a, SM750_MOTION_MIN_RUN, 1,
		SM750_MOTION_MIN_RUN, index, vectors));
	memcpy(b, a, sizeof(a));
	/* Construct a polynomial-hash collision. It must not prove RGB equality. */
	b[0]++; b[1] -= 33;
	assert(sm750_motion_hash(a) == sm750_motion_hash(b));
	assert(!sm750_motion_equal(a, b, SM750_MOTION_MIN_RUN));
	assert(!sm750_motion_content_candidates(a, b, 2561, 1, 2561, index, vectors));
	assert(!sm750_motion_content_candidates(a, b, SM750_MOTION_MIN_RUN, 1153,
		SM750_MOTION_MIN_RUN, index, vectors));
	free(index);
}

int main(void)
{
	unsigned int widths[] = {1280, 1366, 1920, 2048, 2464, 2560};
	for (unsigned int w = 0; w < sizeof(widths) / sizeof(widths[0]); w++) {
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
	padding_and_collisions();
	puts("Motion planner: content-derived vectors, damage row masks, 1280/1920 strides, clipping, padding, hash collisions and rational rounding passed");
	return 0;
}
