/* SPDX-License-Identifier: GPL-2.0-only */
/* Private implementation included after the shadow upload helpers. All DE
 * programming and motion snapshots are serialized by shadow_lock. Mode changes
 * cancel both works before changing geometry; the worker never takes DRM locks.
 */
static int sm750_motion_wait(struct sm750_drm_device *sdev)
{
	u32 value;

	return readl_poll_timeout(sdev->regs + SYSTEM_CTRL, value,
		!(value & SYSTEM_CTRL_DE_STATUS_BUSY) &&
		(value & SYSTEM_CTRL_DE_FIFO_EMPTY) &&
		(value & SYSTEM_CTRL_DE_MEM_FIFO_EMPTY), 5, 50000);
}

static bool sm750_motion_recover(struct sm750_drm_device *sdev)
{
	u32 value;
	int ret;

	lockdep_assert_held(&sdev->shadow_lock);
	sm750_enable_2d_engine(1);
	value = peek32(SYSTEM_CTRL);
	poke32(SYSTEM_CTRL, value | SYSTEM_CTRL_DE_ABORT);
	value = peek32(SYSTEM_CTRL);
	poke32(SYSTEM_CTRL, value & ~SYSTEM_CTRL_DE_ABORT);
	ret = sm750_motion_wait(sdev);
	sdev->motion.initialized = false;
	WRITE_ONCE(sdev->motion.blocked, !!ret);
	if (!ret)
		sm750_enable_2d_engine(0);
	else
		drm_err(&sdev->drm, "motion DE reset failed; uploads blocked until hardware recovery\n");
	return !ret;
}

static int sm750_motion_prepare(struct sm750_drm_device *sdev)
{
	u32 value;

	lockdep_assert_held(&sdev->shadow_lock);
	if (sdev->motion.initialized)
		return 0;
	if (!sm750_motion_recover(sdev))
		return -EIO;
	sm750_enable_2d_engine(1);
	writel(0xffffffffU, sdev->regs + SM750_DE_BASE + SM750_DE_MASKS);
	value = readl(sdev->regs + SM750_DE_BASE + SM750_DE_STRETCH_FORMAT);
	value &= ~(SM750_DE_STRETCH_FORMAT_PATTERN_XY |
		SM750_DE_STRETCH_FORMAT_PATTERN_Y_MASK |
		SM750_DE_STRETCH_FORMAT_PATTERN_X_MASK |
		SM750_DE_STRETCH_FORMAT_ADDRESSING_MASK |
		SM750_DE_STRETCH_FORMAT_SOURCE_HEIGHT_MASK |
		SM750_DE_STRETCH_FORMAT_PIXEL_MASK);
	value |= SM750_DE_STRETCH_FORMAT_PIXEL_16 | 0x3U;
	writel(value, sdev->regs + SM750_DE_BASE + SM750_DE_STRETCH_FORMAT);
	writel(0, sdev->regs + SM750_DE_BASE + SM750_DE_CLIP_TL);
	writel(0, sdev->regs + SM750_DE_BASE + SM750_DE_CLIP_BR);
	writel(0, sdev->regs + SM750_DE_BASE + SM750_DE_COLOR_COMPARE_MASK);
	writel(0, sdev->regs + SM750_DE_BASE + SM750_DE_COLOR_COMPARE);
	sdev->motion.initialized = true;
	return sm750_motion_wait(sdev);
}

static int sm750_motion_copy(struct sm750_drm_device *sdev,
		u32 src, u32 dst, u32 pitch, u32 sx, u32 sy, u32 dx, u32 dy,
		u32 width, u32 height)
{
	u64 src_end, dst_end;
	u32 pixels = pitch / sizeof(u16);
	int ret;

	lockdep_assert_held(&sdev->shadow_lock);
	if (!width || !height || !IS_ALIGNED(pitch, sizeof(u16)) ||
	    !IS_ALIGNED(src, 16) || !IS_ALIGNED(dst, 16) ||
	    !pixels || pixels > 0x1fffU || sx >= pixels || dx >= pixels ||
	    width > pixels - sx || width > pixels - dx ||
	    height > SM750_DRM_MAX_HEIGHT || sy > SM750_DRM_MAX_HEIGHT - height ||
	    dy > SM750_DRM_MAX_HEIGHT - height)
		return -EINVAL;
	src_end = (u64)src + ((u64)sy + height - 1) * pitch + (sx + width) * 2;
	dst_end = (u64)dst + ((u64)dy + height - 1) * pitch + (dx + width) * 2;
	/* Conservative disjoint allocations, including gaps before the rectangle. */
	if (src_end > sdev->cursor_offset || dst_end > sdev->cursor_offset ||
	    !((u64)src >= dst_end || (u64)dst >= src_end))
		return -EINVAL;
	ret = sm750_motion_wait(sdev);
	if (ret)
		return ret;
	writel(src, sdev->regs + SM750_DE_BASE + SM750_DE_WINDOW_SOURCE_BASE);
	writel(dst, sdev->regs + SM750_DE_BASE + SM750_DE_WINDOW_DESTINATION_BASE);
	writel((pixels << 16) | pixels, sdev->regs + SM750_DE_BASE + SM750_DE_PITCH);
	writel((pixels << 16) | pixels, sdev->regs + SM750_DE_BASE + SM750_DE_WINDOW_WIDTH);
	writel((sx << 16) | sy, sdev->regs + SM750_DE_BASE + SM750_DE_SOURCE);
	writel((dx << 16) | dy, sdev->regs + SM750_DE_BASE + SM750_DE_DESTINATION);
	writel((width << 16) | height, sdev->regs + SM750_DE_BASE + SM750_DE_DIMENSION);
	writel(SM750_DE_CONTROL_START | SM750_DE_CONTROL_LAST_PIXEL |
		SM750_DE_CONTROL_COMMAND_BITBLT | SM750_DE_CONTROL_ROP_SELECT |
		SM750_DE_ROP2_COPY, sdev->regs + SM750_DE_BASE + SM750_DE_CONTROL);
	return sm750_motion_wait(sdev);
}

/* Tiny hidden correctness check, not a throughput benchmark. Two 64x8 surfaces
 * lie beyond every scanout allocation. Exercise the final pixel and a subrect,
 * with sentinel pixels on every untouched boundary.
 */
static int sm750_motion_selftest(struct sm750_drm_device *sdev)
{
	u32 src = ALIGN(max3(sdev->scanout_offset, sdev->backbuffer_offset,
			      sdev->spare_offset) + sdev->scanout_frame_size, 16);
	u32 dst = src + 1024;
	u16 line[64], got[64];
	unsigned int x, y, phase;
	int ret;

	if ((u64)dst + 1024 > sdev->cursor_offset)
		return -ENOSPC;
	ret = sm750_motion_prepare(sdev);
	if (ret)
		return ret;
	for (y = 0; y < 8; y++) {
		for (x = 0; x < 64; x++) line[x] = 0x5a5a ^ (y * 64 + x);
		memcpy_toio(sdev->vram + src + y * 128, line, sizeof(line));
	}
	wmb();
	readw(sdev->vram + src);
	for (phase = 0; phase < 3; phase++) {
		for (x = 0; x < 64; x++) line[x] = 0xdead;
		for (y = 0; y < 8; y++)
			memcpy_toio(sdev->vram + dst + y * 128, line, sizeof(line));
		wmb();
		readw(sdev->vram + dst);
		ret = phase == 0 ? sm750_motion_copy(sdev, src, dst, 128, 63, 7, 63, 7, 1, 1) :
			phase == 1 ? sm750_motion_copy(sdev, src, dst, 128, 0, 0, 0, 0, 64, 8) :
			sm750_motion_copy(sdev, src, dst, 128, 7, 2, 11, 4, 17, 3);
		if (ret)
			return ret;
		for (y = 0; y < 8; y++) {
			memcpy_fromio(got, sdev->vram + dst + y * 128, sizeof(got));
			for (x = 0; x < 64; x++) {
				u16 expected = 0xdead;
				if (phase == 1 || (phase == 0 && x == 63 && y == 7))
					expected = 0x5a5a ^ (y * 64 + x);
				if (phase == 2 && x >= 11 && x < 28 && y >= 4 && y < 7)
					expected = 0x5a5a ^ ((y - 2) * 64 + x - 4);
				if (got[x] != expected)
					return -EIO;
			}
		}
	}
	sdev->motion.tested = true;
	drm_info(&sdev->drm, "motion reuse: offscreen BitBLT correctness check passed\n");
	return 0;
}

static void sm750_motion_free(void *data)
{
	struct sm750_drm_device *sdev = data;

	kvfree(sdev->motion.source);
	kvfree(sdev->motion.allocated_output);
	kvfree(sdev->motion.needed);
	kvfree(sdev->motion.plan);
	kvfree(sdev->motion.index);
	sdev->motion.source = NULL;
	sdev->motion.output = NULL;
	sdev->motion.allocated_output = NULL;
	sdev->motion.needed = NULL;
	sdev->motion.plan = NULL;
	sdev->motion.index = NULL;
}

static bool sm750_motion_allocate(struct sm750_drm_device *sdev)
{
	struct sm750_motion_state *m = &sdev->motion;
	size_t rows = SM750_DRM_MAX_HEIGHT;

	if (m->source)
		return true;
	m->source = kvcalloc(rows * SM750_DRM_MAX_WIDTH, sizeof(u32), GFP_KERNEL);
	m->output = kvcalloc(rows * SM750_DRM_PHYSICAL_MAX_WIDTH, sizeof(u16), GFP_KERNEL);
	m->allocated_output = m->output;
	m->needed = kvcalloc(rows * SM750_DRM_PHYSICAL_MAX_WIDTH, 1, GFP_KERNEL);
	m->plan = kvzalloc(sizeof(*m->plan), GFP_KERNEL);
	m->index = kvzalloc(sizeof(*m->index), GFP_KERNEL);
	if (!m->source || !m->output || !m->needed || !m->plan || !m->index) {
		sm750_motion_free(sdev);
		m->failed = true;
		atomic64_inc(&m->fallbacks);
		drm_warn(&sdev->drm, "motion allocation failed; retaining normal uploads\n");
		return false;
	}
	m->cursor = atomic64_read(&sdev->motion_cursor);
	return true;
}

static void sm750_motion_refine_work(struct work_struct *work)
{
	struct sm750_drm_device *sdev = container_of(to_delayed_work(work),
			struct sm750_drm_device, motion.refine_work);
	struct drm_rect full;

	/* The ordered queue serializes this callback with motion processing. */
	mutex_lock(&sdev->async_lock);
	if (!sdev->async_stopping && sdev->async_source_valid && sdev->motion.dirty) {
		full = (struct drm_rect){ 0, 0, sdev->shadow_source_width,
					 sdev->shadow_source_height };
		sm750_damage_add_bounded(sdev->async_damage, &sdev->async_damage_count, &full);
		queue_work(sdev->shadow_workqueue, &sdev->shadow_work);
	}
	mutex_unlock(&sdev->async_lock);
}

static void sm750_motion_exact(struct sm750_drm_device *sdev)
{
	struct drm_rect full = { 0, 0, sdev->shadow_source_width, sdev->shadow_source_height };

	/* motion.source holds only the rows copied for the current damage, so
	 * repaint from the complete mailbox source, as ordinary updates do.
	 */
	sdev->shadow_source_snapshot_valid = false;
	sdev->rgb565_scanout_snapshot_valid = false;
	sm750_shadow_source_rect_locked(sdev, NULL,
		SM750_DRM_MAX_WIDTH * sizeof(u32), true, &full);
	sm750_shadow_finish_uploads(sdev);
	sdev->motion.dirty = false;
	sdev->motion.remainder = 0;
}

/* Return true when the immutable motion path handled this mailbox generation.
 * Approximate pixels are conservatively tracked as a whole-frame dirty region;
 * refinement therefore also repairs copied pixels outside current damage.
 */
static noinline_for_stack bool sm750_motion_frame(struct sm750_drm_device *sdev,
		const struct drm_rect *rects, unsigned int count)
{
	struct sm750_motion_state *m = &sdev->motion;
	struct sm750_motion_vector candidates[SM750_MOTION_MAX_CANDIDATES];
	struct sm750_motion_vector content[SM750_MOTION_CONTENT_CANDIDATES];
	unsigned int width = sdev->shadow_source_width, height = sdev->shadow_source_height;
	unsigned int ow = sdev->softscale_active ? SM750_DRM_PHYSICAL_MAX_WIDTH : width;
	unsigned int i, y, best = 0, score;
	unsigned int candidate_count, selected = 0;
	u64 cursor;
	bool refine, reuse = false, enabled = READ_ONCE(motion_reuse);
	u16 *old_output = sdev->rgb565_scanout_snapshot;
	u8 *rows = m->rows;
	u64 area = 0;
	int dx, dy, ret;

	lockdep_assert_held(&sdev->shadow_lock);
	if (READ_ONCE(m->blocked))
		return true;
	if ((!enabled && !m->dirty) || m->failed || !sdev->rgb565 ||
	    !double_shadow || !sdev->backbuffer_ready ||
	    !sdev->shadow_source_snapshot_valid || !sdev->rgb565_scanout_snapshot_valid ||
	    !width || width > SM750_DRM_MAX_WIDTH || !height || height > SM750_DRM_MAX_HEIGHT ||
	    ow > SM750_DRM_PHYSICAL_MAX_WIDTH ||
	    sdev->scanout_pitch / sizeof(u16) < ow ||
	    sm750_get_chip_type() == SM750LE)
		return false;
	if (!sm750_motion_allocate(sdev))
		return false;
	cursor = atomic64_read(&sdev->motion_cursor);
	refine = m->dirty && (!enabled || time_after_eq(jiffies, m->deadline));

	/* Rows outside this generation's damage still equal the source snapshot:
	 * ordinary updates rely on the same invariant. Mark only damaged rows, so
	 * the copy, comparison and search below scale with the damage instead of
	 * the screen. Refinement repaints everything and keeps all rows.
	 */
	memset(rows, refine, height);
	for (i = 0; i < count && !refine; i++) {
		unsigned int x1 = clamp_t(int, rects[i].x1, 0, width);
		unsigned int x2 = clamp_t(int, rects[i].x2, 0, width);
		unsigned int y1 = clamp_t(int, rects[i].y1, 0, height);
		unsigned int y2 = clamp_t(int, rects[i].y2, 0, height);

		if (x1 >= x2 || y1 >= y2)
			continue;
		memset(rows + y1, 1, y2 - y1);
		area += (u64)(x2 - x1) * (y2 - y1);
	}
	/* Damage smaller than one accepted plan cannot repay a front-buffer seed.
	 * Leave it to the ordinary path without copying or comparing anything.
	 */
	if (!m->dirty && area * ow < (u64)SM750_MOTION_MIN_PIXELS * width) {
		m->cursor = cursor;
		return false;
	}
	mutex_lock(&sdev->async_lock);
	if (sdev->async_stopping || !sdev->async_source_valid) {
		mutex_unlock(&sdev->async_lock);
		return true;
	}
	for (y = 0; y < height; y++)
		if (rows[y])
			memcpy(m->source + (size_t)y * SM750_DRM_MAX_WIDTH,
				sdev->async_source + (size_t)y * SM750_DRM_MAX_WIDTH,
				width * sizeof(u32));
	mutex_unlock(&sdev->async_lock);
	sm750_motion_damage_rows(m->source, sdev->shadow_source_snapshot, width, height,
		SM750_DRM_MAX_WIDTH, ow, sdev->softscale_active ? (sharpen ? 2 : 1) : 0,
		refine, rows, m->needed);
	dx = clamp_t(s64, (s64)(s32)(cursor >> 32) - (s32)(m->cursor >> 32),
		-SM750_MOTION_MAX_SHIFT - 1, SM750_MOTION_MAX_SHIFT + 1);
	dy = clamp_t(s64, (s64)(s32)cursor - (s32)m->cursor,
		-SM750_MOTION_MAX_SHIFT - 1, SM750_MOTION_MAX_SHIFT + 1);
	candidate_count = enabled && !refine ?
		sm750_motion_candidates(candidates, dx, dy, m->dx, m->dy) : 0;
	for (i = 0; i < candidate_count; i++) {
		score = sm750_motion_score_rows(m->source, sdev->shadow_source_snapshot,
			width, height, SM750_DRM_MAX_WIDTH, rows,
			candidates[i].x, candidates[i].y);
		if (score > best) { best = score; selected = i; }
	}
	if (best) {
		dx = candidates[selected].x; dy = candidates[selected].y;
		reuse = sm750_motion_build_rows(m->source, sdev->shadow_source_snapshot,
			width, height, SM750_DRM_MAX_WIDTH, ow, rows, dx, dy,
			m->remainder, m->needed, m->plan);
	}
	if (!reuse && enabled && !refine && time_after_eq(jiffies, m->content_deadline)) {
		/* Software cursors never update the DRM cursor plane. Bootstrap from
		 * source content rather than requiring a previous successful vector.
		 */
		m->content_deadline = jiffies + msecs_to_jiffies(SM750_MOTION_CONTENT_INTERVAL_MS);
		atomic64_inc(&m->content_searches);
		candidate_count = sm750_motion_content_candidates_rows(m->source,
			sdev->shadow_source_snapshot, width, height,
			SM750_DRM_MAX_WIDTH, rows, m->index, content);
		atomic64_add(candidate_count, &m->content_proposals);
		best = 0;
		for (i = 0; i < candidate_count; i++) {
			score = sm750_motion_score_rows(m->source, sdev->shadow_source_snapshot,
				width, height, SM750_DRM_MAX_WIDTH, rows,
				content[i].x, content[i].y);
			if (score > best) { best = score; selected = i; }
		}
		if (best) {
			dx = content[selected].x; dy = content[selected].y;
			reuse = sm750_motion_build_rows(m->source, sdev->shadow_source_snapshot,
				width, height, SM750_DRM_MAX_WIDTH, ow, rows, dx, dy,
				m->remainder, m->needed, m->plan);
		}
	}
	if (!reuse && !m->dirty) {
		/* Preserve ordinary full-frame staging and its presentation policy. */
		m->cursor = cursor;
		return false;
	}
	/* Seed only when reuse is worthwhile; small exact updates remain direct. */
	if (reuse) {
		sm750_shadow_finish_uploads(sdev);
		if (!m->tested) {
			ret = sm750_motion_selftest(sdev);
			if (ret) goto fail;
		}
		ret = sm750_motion_copy(sdev, sdev->scanout_offset, sdev->backbuffer_offset,
			sdev->scanout_pitch, 0, 0, 0, 0, ow, height);
		if (ret) goto fail;
		memcpy(m->output, old_output,
			(size_t)SM750_DRM_PHYSICAL_MAX_WIDTH * height * sizeof(u16));
		for (i = 0; i < m->plan->count; i++) {
			const struct sm750_motion_rect *r = &m->plan->rects[i];
			ret = sm750_motion_copy(sdev, sdev->scanout_offset, sdev->backbuffer_offset,
				sdev->scanout_pitch, r->x1 - m->plan->dx, r->y1 - m->plan->dy,
				r->x1, r->y1, r->x2 - r->x1, r->y2 - r->y1);
			if (ret) goto fail;
			for (y = r->y1; y < r->y2; y++)
				memcpy(m->output + (size_t)y * SM750_DRM_PHYSICAL_MAX_WIDTH + r->x1,
					old_output + (size_t)(y - m->plan->dy) * SM750_DRM_PHYSICAL_MAX_WIDTH +
					r->x1 - m->plan->dx, (r->x2 - r->x1) * sizeof(u16));
		}
		sdev->rgb565_scanout_snapshot = m->output;
		sdev->shadow_upload_offset = sdev->backbuffer_offset;
	}
	sdev->staging_measure = false;
	sdev->dma_batch_limit = clamp_t(unsigned int, READ_ONCE(dma_batch_rows),
		1, SM750_DRM_DMA_BATCH_ROWS) * SM750_DRM_DMA_BATCH_ROW_SIZE;
	for (y = 0; y < height; y++) {
		unsigned int x = 0;
		const u32 *row = m->source + (size_t)y * SM750_DRM_MAX_WIDTH;

		if (!rows[y])
			continue;
		while (x < ow) {
			unsigned int start, end;
			while (x < ow && m->needed[(size_t)y * ow + x] != 1) x++;
			start = x;
			while (x < ow && m->needed[(size_t)y * ow + x] == 1) x++;
			end = x;
			if (start == end) break;
			if (sdev->softscale_active) {
				unsigned int sx1 = start * width / ow;
				unsigned int sx2 = DIV_ROUND_UP(end * width, ow);
				sm750_softscale_upload_span(sdev, row, y, sx1, min(sx2, width));
			} else {
				sm750_unscaled_upload_span(sdev, row + start, y, start, end - start);
			}
		}
		cond_resched();
	}
	sm750_shadow_finish_uploads(sdev);
	if (reuse) {
		if (!sm750_present_staged_frame(sdev)) {
			/* present() enabled mirroring: repair both possible scanouts. */
			m->output = old_output;
			m->failed = true;
			atomic64_inc(&m->fallbacks);
			sm750_motion_exact(sdev);
			return true;
		}
		m->output = old_output;
		m->dx = dx; m->dy = dy; m->remainder = m->plan->remainder;
		m->dirty = true;
		m->deadline = jiffies + msecs_to_jiffies(SM750_MOTION_SETTLE_MS);
		mod_delayed_work(sdev->shadow_workqueue, &m->refine_work,
			msecs_to_jiffies(SM750_MOTION_SETTLE_MS));
		atomic64_add(m->plan->pixels, &m->reused_pixels);
	} else if (refine) {
		m->dirty = false;
		m->dx = m->dy = m->remainder = 0;
		atomic64_inc(&m->refinements);
	}
	for (y = 0; y < height; y++)
		if (rows[y])
			memcpy(sdev->shadow_source_snapshot + (size_t)y * SM750_DRM_MAX_WIDTH,
				m->source + (size_t)y * SM750_DRM_MAX_WIDTH, width * sizeof(u32));
	m->cursor = cursor;
	return true;
fail:
	m->failed = true;
	atomic64_inc(&m->fallbacks);
	drm_warn(&sdev->drm, "motion reuse failed (%d); reverting to exact uploads\n", ret);
	if (sm750_motion_recover(sdev))
		sm750_motion_exact(sdev);
	return true;
}

static ssize_t motion_stats_show(struct device *dev,
		struct device_attribute *attr, char *buf)
{
	struct sm750_drm_device *sdev = dev_get_drvdata(dev);
	struct sm750_motion_state *m;

	if (!sdev) return -ENODEV;
	m = &sdev->motion;
	return sysfs_emit(buf, "requested=%u tested=%u failed=%u blocked=%u approximate=%u reused_pixels=%lld uploaded_bytes=%lld refinements=%lld fallbacks=%lld content_searches=%lld content_proposals=%lld\n",
		READ_ONCE(motion_reuse), READ_ONCE(m->tested), READ_ONCE(m->failed),
		READ_ONCE(m->blocked), READ_ONCE(m->dirty),
		atomic64_read(&m->reused_pixels), atomic64_read(&m->uploaded_bytes),
		atomic64_read(&m->refinements), atomic64_read(&m->fallbacks),
		atomic64_read(&m->content_searches), atomic64_read(&m->content_proposals));
}
static DEVICE_ATTR_RO(motion_stats);
static struct attribute *sm750_motion_attrs[] = { &dev_attr_motion_stats.attr, NULL };
static const struct attribute_group sm750_motion_group = { .attrs = sm750_motion_attrs };
