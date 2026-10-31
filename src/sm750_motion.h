/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef SM750_MOTION_H
#define SM750_MOTION_H

/* Pure planner shared with the userspace regression tests. No I/O or allocation.
 * Callers supply an immutable current image and the last committed source.
 */
#ifdef __KERNEL__
#include <linux/types.h>
#include <linux/string.h>
#else
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint32_t u32;
typedef uint8_t u8;
#endif

#define SM750_MOTION_MAX_RECTS 1024
#define SM750_MOTION_MAX_CANDIDATES 18
#define SM750_MOTION_MIN_RUN 64
#define SM750_MOTION_MIN_PIXELS 8192
#define SM750_MOTION_MAX_SHIFT 256
#define SM750_MOTION_SETTLE_MS 150

struct sm750_motion_vector { int x, y; };
struct sm750_motion_rect { unsigned int x1, x2, y1, y2; };
struct sm750_motion_plan {
	struct sm750_motion_rect rects[SM750_MOTION_MAX_RECTS];
	unsigned int count, pixels;
	int dx, dy, remainder;
};

static inline int sm750_motion_min(int a, int b) { return a < b ? a : b; }
static inline int sm750_motion_max(int a, int b) { return a > b ? a : b; }

static inline bool sm750_motion_vector_valid(int dx, int dy)
{
	return (dx || dy) && dx >= -SM750_MOTION_MAX_SHIFT &&
		dx <= SM750_MOTION_MAX_SHIFT && dy >= -SM750_MOTION_MAX_SHIFT &&
		dy <= SM750_MOTION_MAX_SHIFT;
}

static inline unsigned int sm750_motion_candidates(
		struct sm750_motion_vector *out, int cx, int cy, int px, int py)
{
	unsigned int count = 0, i, seed;
	int x, y;

	for (seed = 0; seed < 2; seed++) {
		int dx = seed ? px : cx, dy = seed ? py : cy;

		/* A stationary cursor is not evidence for a one-pixel move. */
		if (!sm750_motion_vector_valid(dx, dy))
			continue;
		for (y = -1; y <= 1; y++)
			for (x = -1; x <= 1; x++) {
				if (!sm750_motion_vector_valid(dx + x, dy + y))
					continue;
				for (i = 0; i < count; i++)
					if (out[i].x == dx + x && out[i].y == dy + y)
						break;
				if (i == count) {
					out[count].x = dx + x;
					out[count++].y = dy + y;
				}
			}
	}
	return count;
}

/* needed: 0 = unchanged, 1 = exact upload, 2 = proposed motion copy.
 * Compare source pixels rather than trusting the compositor's damage bounds.
 */
static inline void sm750_motion_damage(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride,
		unsigned int output_width, unsigned int margin, bool force, u8 *needed)
{
	unsigned int x, y;

	memset(needed, force ? 1 : 0, (size_t)output_width * height);
	if (force)
		return;
	for (y = 0; y < height; y++) {
		const u32 *n = now + (size_t)y * stride;
		const u32 *o = old + (size_t)y * stride;
		if (!memcmp(n, o, width * sizeof(*n)))
			continue;
		x = 0;
		while (x < width) {
			unsigned int start, end;
			int x1, x2;

			while (x < width && n[x] == o[x]) x++;
			start = x;
			while (x < width && n[x] != o[x]) x++;
			end = x;
			if (start == end) break;
			x1 = (int)(start * output_width / width) - (int)margin;
			x2 = (int)((end * output_width + width - 1) / width) + (int)margin;
			x1 = sm750_motion_max(x1, 0);
			x2 = sm750_motion_min(x2, output_width);
			memset(needed + (size_t)y * output_width + x1, 1, x2 - x1);
		}
	}
}

static inline unsigned int sm750_motion_score(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride, int dx, int dy)
{
	unsigned int score = 0;
	int x, y, left = sm750_motion_max(dx, 0);
	int right = sm750_motion_min(width, (int)width + dx);

	for (y = sm750_motion_max(dy, 0); y < sm750_motion_min(height, (int)height + dy); y += 16) {
		const u32 *n = now + (size_t)y * stride;
		const u32 *same = old + (size_t)y * stride;
		const u32 *shifted = old + (size_t)(y - dy) * stride;
		for (x = left; x + SM750_MOTION_MIN_RUN <= right; x += SM750_MOTION_MIN_RUN)
			if (memcmp(n + x, same + x, SM750_MOTION_MIN_RUN * sizeof(u32)) &&
			    !memcmp(n + x, shifted + x - dx, SM750_MOTION_MIN_RUN * sizeof(u32)))
				score++;
	}
	return score;
}

/* Signed nearest rounding with a retained rational remainder. */
static inline int sm750_motion_displacement(int dx, unsigned int width,
		unsigned int output_width, int *remainder)
{
	int numerator = dx * (int)output_width + *remainder;
	int physical = numerator >= 0 ?
		(numerator + (int)width / 2) / (int)width :
		-((-numerator + (int)width / 2) / (int)width);
	*remainder = numerator - physical * (int)width;
	return physical;
}

static inline bool sm750_motion_build(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride,
		unsigned int output_width, int dx, int dy, int remainder,
		u8 *needed, struct sm750_motion_plan *plan)
{
	int x, y, physical_dx;
	unsigned int i;

	plan->count = plan->pixels = 0;
	if (!sm750_motion_vector_valid(dx, dy)) return false;
	physical_dx = sm750_motion_displacement(dx, width, output_width, &remainder);
	plan->dx = physical_dx;
	plan->dy = dy;
	plan->remainder = remainder;
	for (y = sm750_motion_max(dy, 0); y < sm750_motion_min(height, (int)height + dy); y++) {
		const u32 *n = now + (size_t)y * stride;
		const u32 *same = old + (size_t)y * stride;
		const u32 *shifted = old + (size_t)(y - dy) * stride;
		int right = sm750_motion_min(width, (int)width + dx);

		x = sm750_motion_max(dx, 0);
		while (x < right) {
			int start, x1, x2;
			bool changed = false;

			while (x < right && n[x] != shifted[x - dx]) x++;
			start = x;
			while (x < right && n[x] == shifted[x - dx]) {
				changed |= n[x] != same[x];
				x++;
			}
			if (!changed || x - start < SM750_MOTION_MIN_RUN) continue;
			/* Keep filtering/sharpening boundaries on the exact path. */
			x1 = (start * (int)output_width + (int)width - 1) / (int)width + 2;
			x2 = x * (int)output_width / (int)width - 2;
			x1 = sm750_motion_max(x1, sm750_motion_max(physical_dx, 0));
			x2 = sm750_motion_min(x2, sm750_motion_min(output_width, (int)output_width + physical_dx));
			if (x2 <= x1) continue;
			for (i = x1; i < (unsigned int)x2; i++)
				if (needed[(size_t)y * output_width + i]) break;
			if (i == (unsigned int)x2) continue;
			/* Only the preceding row can extend a rectangle. */
			for (i = plan->count; i > 0; i--) {
				struct sm750_motion_rect *r = &plan->rects[i - 1];
				if (r->y2 == (unsigned int)y && r->x1 == (unsigned int)x1 && r->x2 == (unsigned int)x2) {
					r->y2++;
					break;
				}
			}
			if (!i) {
				struct sm750_motion_rect *r;
				if (plan->count == SM750_MOTION_MAX_RECTS) return false;
				r = &plan->rects[plan->count++];
				r->x1 = x1; r->x2 = x2; r->y1 = y; r->y2 = y + 1;
			}
			plan->pixels += x2 - x1;
		}
	}
	if (plan->pixels < SM750_MOTION_MIN_PIXELS) return false;
	/* Do not modify coverage until the entire bounded plan has been accepted. */
	for (i = 0; i < plan->count; i++) {
		const struct sm750_motion_rect *r = &plan->rects[i];
		unsigned int row;
		for (row = r->y1; row < r->y2; row++)
			memset(needed + (size_t)row * output_width + r->x1, 2, r->x2 - r->x1);
	}
	return true;
}
#endif
