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
#define SM750_MOTION_CONTENT_INTERVAL_MS 50
#define SM750_MOTION_CONTENT_CANDIDATES 8
#define SM750_MOTION_INDEX_BUCKETS 16384
#define SM750_MOTION_INDEX_NODES 65536
#define SM750_MOTION_CONTENT_VOTES 32

struct sm750_motion_vector { int x, y; };
struct sm750_motion_index_node {
	u32 hash, next;
	unsigned short x, y;
};
struct sm750_motion_vote {
	struct sm750_motion_vector vector;
	unsigned int count;
};
struct sm750_motion_index {
	u32 heads[SM750_MOTION_INDEX_BUCKETS];
	struct sm750_motion_index_node nodes[SM750_MOTION_INDEX_NODES];
	struct sm750_motion_vote votes[SM750_MOTION_CONTENT_VOTES];
	unsigned short rows[64];
	unsigned int count, row_count;
};
struct sm750_motion_rect { unsigned int x1, x2, y1, y2; };
struct sm750_motion_plan {
	struct sm750_motion_rect rects[SM750_MOTION_MAX_RECTS];
	unsigned int count, pixels;
	int dx, dy, remainder;
};

static inline int sm750_motion_min(int a, int b) { return a < b ? a : b; }
static inline int sm750_motion_max(int a, int b) { return a > b ? a : b; }

/* XRGB's upper byte is padding, not part of the displayed colour. */
static inline bool sm750_motion_same_rgb(u32 a, u32 b)
{
	return !((a ^ b) & 0xffffffU);
}

static inline bool sm750_motion_equal(const u32 *a, const u32 *b, unsigned int count)
{
	unsigned int i;

	if (!memcmp(a, b, count * sizeof(*a))) return true;
	for (i = 0; i < count; i++)
		if (!sm750_motion_same_rgb(a[i], b[i])) return false;
	return true;
}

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
/* Optional row mask: rows[y] == 0 promises that row y of now equals old.
 * Such rows contribute nothing to damage, scores, votes or plans, so every
 * *_rows function skips them without reading now. A NULL mask means all rows.
 * This lets the driver copy and compare only rows inside the current damage.
 */
static inline bool sm750_motion_row(const u8 *rows, unsigned int y)
{
	return !rows || rows[y];
}

static inline void sm750_motion_damage_rows(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride,
		unsigned int output_width, unsigned int margin, bool force,
		const u8 *rows, u8 *needed)
{
	unsigned int x, y;

	if (!rows) {
		memset(needed, force ? 1 : 0, (size_t)output_width * height);
		if (force)
			return;
	}
	for (y = 0; y < height; y++) {
		const u32 *n = now + (size_t)y * stride;
		const u32 *o = old + (size_t)y * stride;

		if (!sm750_motion_row(rows, y))
			continue;
		if (rows) {
			/* Unmasked rows of needed are never read. */
			memset(needed + (size_t)y * output_width, force ? 1 : 0,
			       output_width);
			if (force)
				continue;
		}
		if (sm750_motion_equal(n, o, width))
			continue;
		x = 0;
		while (x < width) {
			unsigned int start, end;
			int x1, x2;

			while (x < width && sm750_motion_same_rgb(n[x], o[x])) x++;
			start = x;
			while (x < width && !sm750_motion_same_rgb(n[x], o[x])) x++;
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

static inline void sm750_motion_damage(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride,
		unsigned int output_width, unsigned int margin, bool force, u8 *needed)
{
	sm750_motion_damage_rows(now, old, width, height, stride, output_width,
		margin, force, NULL, needed);
}

static inline unsigned int sm750_motion_score_rows(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride,
		const u8 *rows, int dx, int dy)
{
	unsigned int score = 0;
	int x, y, left = sm750_motion_max(dx, 0);
	int right = sm750_motion_min(width, (int)width + dx);

	for (y = sm750_motion_max(dy, 0); y < sm750_motion_min(height, (int)height + dy); y += 16) {
		const u32 *n = now + (size_t)y * stride;
		if (!sm750_motion_row(rows, y))
			continue;
		const u32 *same = old + (size_t)y * stride;
		const u32 *shifted = old + (size_t)(y - dy) * stride;
		for (x = left; x + SM750_MOTION_MIN_RUN <= right; x += SM750_MOTION_MIN_RUN)
			if (!sm750_motion_equal(n + x, same + x, SM750_MOTION_MIN_RUN) &&
			    sm750_motion_equal(n + x, shifted + x - dx, SM750_MOTION_MIN_RUN))
				score++;
	}
	return score;
}

static inline unsigned int sm750_motion_score(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride, int dx, int dy)
{
	return sm750_motion_score_rows(now, old, width, height, stride, NULL, dx, dy);
}

static inline u32 sm750_motion_hash(const u32 *row)
{
	u32 hash = 0;
	unsigned int i;

	for (i = 0; i < SM750_MOTION_MIN_RUN; i++)
		hash = hash * 33U + (row[i] & 0xffffffU);
	return hash;
}

static inline unsigned int sm750_motion_bucket(u32 hash)
{
	return (hash ^ (hash >> 16)) & (SM750_MOTION_INDEX_BUCKETS - 1);
}

static inline void sm750_motion_vote(struct sm750_motion_index *index, int dx, int dy)
{
	unsigned int i, empty = SM750_MOTION_CONTENT_VOTES;

	for (i = 0; i < SM750_MOTION_CONTENT_VOTES; i++) {
		struct sm750_motion_vote *v = &index->votes[i];
		if (!v->count) empty = i;
		else if (v->vector.x == dx && v->vector.y == dy) { v->count++; return; }
	}
	if (empty < SM750_MOTION_CONTENT_VOTES) {
		index->votes[empty].vector = (struct sm750_motion_vector){ dx, dy };
		index->votes[empty].count = 1;
		return;
	}
	/* Bounded heavy-hitter voting: repeated translations survive unrelated
	 * matches without an unbounded list of candidates or hash-chain walks.
	 */
	for (i = 0; i < SM750_MOTION_CONTENT_VOTES; i++) index->votes[i].count--;
}

static inline void sm750_motion_add_row(struct sm750_motion_index *index,
		unsigned int y, unsigned int height)
{
	unsigned int i;

	if (y >= height || index->row_count == 64) return;
	for (i = 0; i < index->row_count; i++)
		if (index->rows[i] == y) return;
	index->rows[index->row_count++] = y;
}

/* Source-derived hints for compositors which do not use the DRM cursor plane.
 * Index old 64-pixel runs every 32 columns and two rows. Search every column
 * of paired current rows, so arbitrary dx/dy are not restricted to that grid.
 * Hashes only propose candidates; all matches and the final copy plan compare
 * actual RGB pixels. Fixed index, 64 query rows, eight links per bucket and
 * eight returned vectors bound the work even on flat/repetitive images.
 */
static inline bool sm750_motion_row_same(const u32 *now, const u32 *old,
		unsigned int width, unsigned int stride, const u8 *rows, unsigned int y)
{
	return !sm750_motion_row(rows, y) ||
		sm750_motion_equal(now + (size_t)y * stride, old + (size_t)y * stride, width);
}

static inline unsigned int sm750_motion_content_candidates_rows(
		const u32 *now, const u32 *old, unsigned int width,
		unsigned int height, unsigned int stride, const u8 *rows,
		struct sm750_motion_index *index, struct sm750_motion_vector *out)
{
	u32 power = 1;
	unsigned int x, y, i, n = 0, step = (height + 15) / 16;

	index->row_count = index->count = 0;
	if (width < SM750_MOTION_MIN_RUN || width > 2560 ||
	    !height || height > 1152 || width > stride) return 0;
	for (y = 0; y < height; y += step) {
		unsigned int first = y, end = sm750_motion_min(y + step, height), last = end;
		while (first < end && sm750_motion_row_same(now, old, width, stride, rows, first))
			first++;
		if (first == end) continue;
		while (last > first + 1 &&
		       sm750_motion_row_same(now, old, width, stride, rows, last - 1))
			last--;
		sm750_motion_add_row(index, first, height);
		sm750_motion_add_row(index, first + 1, height);
		sm750_motion_add_row(index, last - 1, height);
		if (last > 1) sm750_motion_add_row(index, last - 2, height);
	}
	if (!index->row_count) return 0;
	memset(index->heads, 0, sizeof(index->heads));
	memset(index->votes, 0, sizeof(index->votes));
	for (i = 1; i < SM750_MOTION_MIN_RUN; i++) power *= 33U;
	for (y = 0; y < height; y += 2) {
		const u32 *row = old + (size_t)y * stride;
		u32 hash = sm750_motion_hash(row);

		for (x = 0; x + SM750_MOTION_MIN_RUN <= width; x++) {
			if (!(x & 31U)) {
				unsigned int bucket = sm750_motion_bucket(hash);
				struct sm750_motion_index_node *node;
				if (index->count == SM750_MOTION_INDEX_NODES) return 0;
				node = &index->nodes[index->count];
				node->hash = hash; node->x = x; node->y = y;
				node->next = index->heads[bucket];
				index->heads[bucket] = ++index->count;
			}
			if (x + SM750_MOTION_MIN_RUN < width)
				hash = (hash - (row[x] & 0xffffffU) * power) * 33U +
					(row[x + SM750_MOTION_MIN_RUN] & 0xffffffU);
		}
	}
	for (i = 0; i < index->row_count; i++) {
		const u32 *row, *same;
		u32 hash;

		y = index->rows[i];
		/* Neighbouring query rows may be outside the mask; they are unchanged. */
		if (!sm750_motion_row(rows, y))
			continue;
		row = now + (size_t)y * stride;
		same = old + (size_t)y * stride;
		hash = sm750_motion_hash(row);

		for (x = 0; x + SM750_MOTION_MIN_RUN <= width; x++) {
			u32 link = index->heads[sm750_motion_bucket(hash)];
			unsigned int visited = 0;

			while (link && visited++ < 8) {
				const struct sm750_motion_index_node *node = &index->nodes[link - 1];
				int dx = (int)x - node->x, dy = (int)y - node->y;
				link = node->next;
				if (node->hash != hash || !sm750_motion_vector_valid(dx, dy)) continue;
				if (sm750_motion_equal(row + x, same + x, SM750_MOTION_MIN_RUN)) break;
				if (sm750_motion_equal(row + x, old + (size_t)node->y * stride + node->x,
						SM750_MOTION_MIN_RUN))
					sm750_motion_vote(index, dx, dy);
			}
			if (x + SM750_MOTION_MIN_RUN < width)
				hash = (hash - (row[x] & 0xffffffU) * power) * 33U +
					(row[x + SM750_MOTION_MIN_RUN] & 0xffffffU);
		}
	}
	while (n < SM750_MOTION_CONTENT_CANDIDATES) {
		unsigned int best = 0;
		for (i = 1; i < SM750_MOTION_CONTENT_VOTES; i++)
			if (index->votes[i].count > index->votes[best].count) best = i;
		if (!index->votes[best].count) break;
		out[n++] = index->votes[best].vector;
		index->votes[best].count = 0;
	}
	return n;
}

static inline unsigned int sm750_motion_content_candidates(
		const u32 *now, const u32 *old, unsigned int width,
		unsigned int height, unsigned int stride,
		struct sm750_motion_index *index, struct sm750_motion_vector *out)
{
	return sm750_motion_content_candidates_rows(now, old, width, height,
		stride, NULL, index, out);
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

static inline bool sm750_motion_build_rows(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride,
		unsigned int output_width, const u8 *rows, int dx, int dy,
		int remainder, u8 *needed, struct sm750_motion_plan *plan)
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

		/* An unchanged row cannot contain a changed run. */
		if (!sm750_motion_row(rows, y))
			continue;
		x = sm750_motion_max(dx, 0);
		while (x < right) {
			int start, x1, x2;
			bool changed = false;

			while (x < right && !sm750_motion_same_rgb(n[x], shifted[x - dx])) x++;
			start = x;
			while (x < right && sm750_motion_same_rgb(n[x], shifted[x - dx])) {
				changed |= !sm750_motion_same_rgb(n[x], same[x]);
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

static inline bool sm750_motion_build(const u32 *now, const u32 *old,
		unsigned int width, unsigned int height, unsigned int stride,
		unsigned int output_width, int dx, int dy, int remainder,
		u8 *needed, struct sm750_motion_plan *plan)
{
	return sm750_motion_build_rows(now, old, width, height, stride,
		output_width, NULL, dx, dy, remainder, needed, plan);
}
#endif
