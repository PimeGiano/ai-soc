#include "driver.h"

// Host graph header fixed at 0x01008000: magic, nops, ops_addr, mode.
// 24-word records: type, src0, src1, dst, H,W,C0,C1,R0,ORDER,M0,S0,M1,S1,
// descriptor, expected_hash, nbytes, layer_id, pool_size, pool_stride, roi_id, flags,0,0.
// The input domain is only 256 INT8 values. Build exact integer conversion
// tables once per operator instead of doing a 64-bit requantization per pixel.
static void conversion_table(int8_t table[256], uint32_t multiplier, uint32_t shift)
{
	for (int v = -128; v < 128; v++)
		table[(uint8_t)v] = det_requant(v, multiplier, shift);
}

// GCC may_alias permits aligned word accesses to the byte tensor storage.
typedef uint32_t tensor_word __attribute__((__may_alias__));

static int identity_scale(uint32_t multiplier, uint32_t shift)
{
	return shift < 31 && multiplier == (1u << shift);
}

static void converted_copy(
	int8_t *dst, const int8_t *src, uint32_t n, const int8_t table[256], int identity)
{
	while (n && (((uintptr_t)dst | (uintptr_t)src) & 3u)) {
		int8_t v = *src++;
		*dst++ = identity ? (v == -128 ? -127 : v) : table[(uint8_t)v];
		n--;
	}
	while (n >= 4) {
		uint32_t word = *(const tensor_word *)src;
		if (identity) {
			// Exact per-byte 0x80 -> 0x81 saturation, with no cross-byte carry.
			uint32_t t = word ^ 0x80808080u;
			uint32_t zero = ~(((t & 0x7f7f7f7fu) + 0x7f7f7f7fu) | t | 0x7f7f7f7fu);
			word |= (zero & 0x80808080u) >> 7;
		} else {
			word = (uint8_t)table[word & 255u] |
				((uint32_t)(uint8_t)table[(word >> 8) & 255u] << 8) |
				((uint32_t)(uint8_t)table[(word >> 16) & 255u] << 16) |
				((uint32_t)(uint8_t)table[word >> 24] << 24);
		}
		*(tensor_word *)dst = word;
		dst += 4;
		src += 4;
		n -= 4;
	}
	while (n--) {
		int8_t v = *src++;
		*dst++ = identity ? (v == -128 ? -127 : v) : table[(uint8_t)v];
	}
}

static void materialize(const uint32_t *o)
{
	const int8_t *a = (const int8_t *)o[1], *b = (const int8_t *)o[2];
	int8_t *y = (int8_t *)o[3];
	uint32_t h = o[4], w = o[5], c0 = o[6], c1 = o[7], r = o[8];
	int8_t low_table[256], high_table[256];
	int low_identity = identity_scale(o[10], o[11]);
	int high_identity = identity_scale(o[12], o[13]);
	if (!low_identity)
		conversion_table(low_table, o[10], o[11]);
	if (!high_identity)
		conversion_table(high_table, o[12], o[13]);

	for (uint32_t iy = 0; iy < h; iy++) {
		const int8_t *low_row = a + (iy / r) * (w / r) * c0;
		for (uint32_t ix = 0; ix < w; ix++) {
			const int8_t *low = low_row + (ix / r) * c0;
			const int8_t *high = b + (iy * w + ix) * c1;
			int8_t *dst = y + (iy * w + ix) * (c0 + c1);
			int8_t *low_dst = dst + (o[9] ? c1 : 0);
			int8_t *high_dst = dst + (o[9] ? 0 : c0);
			converted_copy(low_dst, low, c0, low_table, low_identity);
			converted_copy(high_dst, high, c1, high_table, high_identity);
		}
	}
}

static void pool(const uint32_t *o, int hardware)
{
	const int8_t *x = (const int8_t *)o[1];
	int8_t *y = (int8_t *)o[3];
	uint32_t h = o[4], w = o[5], c = o[6], k = o[18], st = o[19];
	uint32_t ho = (h + 1 - k) / st + 1, wo = (w + 1 - k) / st + 1;
	if (hardware && k == 2) {
		if (det_pool(o[1], o[3], h, w, c, st))
			die("pool accelerator");
		return;
	}

	for (uint32_t oy = 0; oy < ho; oy++)
		for (uint32_t ox = 0; ox < wo; ox++) {
			uint32_t iy = oy * st, ix = ox * st;
			const int8_t *top = x + (iy * w + ix) * c;
			int8_t *dst = y + (oy * wo + ox) * c;
			if (k == 2 && iy < h && ix < w) {
				// Hoist all spatial address arithmetic and border checks out
				// of the channel loop. Darknet pads right/bottom with -127.
				for (uint32_t ch = 0; ch < c; ch++) {
					int8_t v = top[ch];
					if (ix + 1 < w && top[c + ch] > v)
						v = top[c + ch];
					if (iy + 1 < h) {
						const int8_t *bottom = top + w * c;
						if (bottom[ch] > v)
							v = bottom[ch];
						if (ix + 1 < w && bottom[c + ch] > v)
							v = bottom[c + ch];
					}
					dst[ch] = v < -127 ? -127 : v;
				}
			} else {
				for (uint32_t ch = 0; ch < c; ch++) {
					int8_t v = -127;
					for (uint32_t ky = 0; ky < k; ky++)
						for (uint32_t kx = 0; kx < k; kx++)
							if (iy + ky < h && ix + kx < w) {
								int8_t t = x[((iy + ky) * w + ix + kx) * c + ch];
								if (t > v)
									v = t;
							}
					dst[ch] = v;
				}
			}
		}
}

static void slice(const uint32_t *o)
{
	const int8_t *x = (const int8_t *)o[1];
	int8_t *y = (int8_t *)o[3];

	for (uint32_t p = 0; p < o[4] * o[5]; p++)
		memcpy(y + p * o[7], x + p * o[6] + o[8], o[7]);
}

static void concat_pool(const uint32_t *o)
{
	uint32_t c0 = o[6], c1 = o[7], pitch = c0 + c1;
	if (det_pool_strided(o[1], o[3], o[4], o[5], c0, o[19], pitch, o[10], o[11]) ||
		det_pool_strided(o[2], o[3] + c0, o[4], o[5], c1, o[19], pitch, o[12], o[13]))
		die("concat pool accelerator");
}

extern void det_postprocess(const uint32_t *header);

static void upsample(const uint32_t *o)
{
	const int8_t *x = (const int8_t *)o[1];
	int8_t *y = (int8_t *)o[3];
	uint32_t h = o[4], w = o[5], c = o[6], r = o[8];
	int8_t table[256];
	int identity = identity_scale(o[10], o[11]);
	if (!identity)
		conversion_table(table, o[10], o[11]);

	for (uint32_t iy = 0; iy < h; iy++)
		for (uint32_t ix = 0; ix < w; ix++) {
			const int8_t *src = x + ((iy / r) * (w / r) + ix / r) * c;
			int8_t *dst = y + (iy * w + ix) * c;
			converted_copy(dst, src, c, table, identity);
		}
}

static int on_accelerator(const uint32_t *o, uint32_t mode)
{
	return mode != 2 && (o[0] == 1 || o[0] == 6 || (o[0] == 2 && o[18] == 2));
}

static void copy_tensor(uint32_t address, uint32_t bytes, int to_accel)
{
	if (det_copy(address, bytes, to_accel))
		die("tensor copy");
}

static void require_cpu_tensor(const uint32_t *ops, const uint32_t *current,
	uint32_t address, uint32_t mode)
{
	// No writes alias another tensor in the exported graph. Sources with
	// no producer are initialized in CPU memory by the input image.
	while (current != ops) {
		current -= 24;
		if (current[3] == address) {
			if (on_accelerator(current, mode))
				copy_tensor(address, current[16], 0);
			return;
		}
	}
}

enum { PIPE_MAGIC = 0x50495045u, INPUT_BYTES = 160 * 160 * 3, NO_DEVICE = 3 };
enum { PRE_BEGIN = 1, PRE_END, GRAPH_BEGIN, GRAPH_END, POST_BEGIN, POST_END,
	CPU_OP_BEGIN, CPU_OP_END, UPLOAD_BEGIN, UPLOAD_END, SLOT_WAIT, SLOT_RELEASE };
enum { INPUT, OP_BEGIN, CPU_INPUT0, CPU_INPUT1, CPU_EXEC, OP_END, POOL_SECOND, HEAD, FINISHED };

static struct {
	const uint32_t *h;
	uint32_t frame, op, head, stage, device;
} graph;
static uint32_t upload, ready_input;

static void event(unsigned kind, uint32_t frame)
{
	*(volatile uint32_t *)0x2000000cu = (frame << 8) | kind;
}

static void start_copy(uint32_t address, uint32_t size, int to_accel)
{
	det_copy_start(address, size, to_accel);
	graph.device = DEV_COPY;
}

static uint32_t hardware_source(const uint32_t *ops, const uint32_t *o, uint32_t address)
{
	while (o != ops) {
		o -= 24;
		if (o[3] == address)
			return on_accelerator(o, 0) ? o[16] : 0;
	}
	return 0;
}

static void submit_pool(const uint32_t *o, unsigned branch)
{
	uint32_t pitch = o[0] == 6 ? o[6] + o[7] : 0;
	uint32_t offset = branch ? o[6] : 0;
	if (det_pool_start(o[1 + branch], o[3] + offset, o[4], o[5], o[6 + branch],
		o[19], pitch, o[10 + 2 * branch], o[11 + 2 * branch]))
		die("pipeline pool submit");
}

static void service(void)
{
	if (graph.stage == FINISHED && upload == UINT32_MAX) return;
	uint32_t events = det_events();
	if (upload != UINT32_MAX && (events & (1u << DEV_COPY))) {
		det_complete(DEV_COPY);
		event(UPLOAD_END, upload);
		ready_input = upload;
		upload = UINT32_MAX;
		events &= ~(1u << DEV_COPY);
	}
	if (graph.device != NO_DEVICE) {
		if (!(events & (1u << graph.device)))
			return;
		det_complete(graph.device);
		if (graph.device == DEV_COPY && graph.stage == OP_BEGIN && graph.op == 0)
			event(UPLOAD_END, graph.frame);
		graph.device = NO_DEVICE;
	}

	const uint32_t *ops = (const uint32_t *)graph.h[2];
	while (graph.stage != FINISHED) {
		const uint32_t *o = ops + graph.op * 24;
		switch (graph.stage) {
		case INPUT:
			graph.stage = OP_BEGIN;
			if (ready_input != graph.frame) {
				event(UPLOAD_BEGIN, graph.frame);
				start_copy(graph.h[9], INPUT_BYTES, 1);
				return;
			}
			ready_input = UINT32_MAX;
			break;
		case OP_BEGIN:
			if (graph.op == graph.h[1]) {
				graph.stage = HEAD;
				break;
			}
			if (o[0] == 1) {
				graph.stage = OP_END;
				det_conv_start(o[14]);
				graph.device = DEV_CONV;
				return;
			}
			if (o[0] == 6 || (o[0] == 2 && o[18] == 2)) {
				graph.stage = o[0] == 6 ? POOL_SECOND : OP_END;
				submit_pool(o, 0);
				graph.device = DEV_POOL;
				return;
			}
			graph.stage = CPU_INPUT0;
			break;
		case POOL_SECOND:
			graph.stage = OP_END;
			submit_pool(o, 1);
			graph.device = DEV_POOL;
			return;
		case CPU_INPUT0:
		case CPU_INPUT1: {
			if (upload != UINT32_MAX) return;
			unsigned src = graph.stage == CPU_INPUT0 ? 1 : 2;
			graph.stage = src == 1 && o[0] == 3 ? CPU_INPUT1 : CPU_EXEC;
			uint32_t bytes = hardware_source(ops, o, o[src]);
			if (bytes) {
				start_copy(o[src], bytes, 0);
				return;
			}
			break;
		}
		case CPU_EXEC:
			event(CPU_OP_BEGIN, graph.frame);
			if (o[0] == 2) pool(o, 0);
			else if (o[0] == 3) materialize(o);
			else if (o[0] == 4) slice(o);
			else if (o[0] == 5) upsample(o);
			else die("pipeline operator");
			event(CPU_OP_END, graph.frame);
			graph.stage = OP_END;
			start_copy(o[3], o[16], 1);
			return;
		case OP_END:
			++graph.op;
			graph.stage = OP_BEGIN;
			break;
		case HEAD: {
			if (upload != UINT32_MAX) return;
			if (graph.head == graph.h[4]) {
				graph.stage = FINISHED;
				event(GRAPH_END, graph.frame);
				break;
			}
			const uint32_t *d = (const uint32_t *)graph.h[5] + 16 * graph.head++;
			start_copy(d[0], d[1] * d[2] * d[3], 0);
			return;
		}
		default: die("pipeline state");
		}
	}
}

static void prepare(const uint32_t *f, uint32_t dst, uint32_t frame, int overlap)
{
	event(PRE_BEGIN, frame);
	const uint8_t *rgb = (const uint8_t *)f[0];
	uint32_t w = f[1], h = f[2], longest = w > h ? w : h;
	uint32_t nw = 160 * w / longest, nh = 160 * h / longest;
	if (!nw) nw = 1;
	if (!nh) nh = 1;
	uint32_t ox = (160 - nw) / 2, oy = (160 - nh) / 2;
	int8_t *out = (int8_t *)dst;
	uint16_t xs[160];
	for (uint32_t x = 0; x < nw; ++x)
		xs[x] = (uint16_t)(x * w / nw);
	for (uint32_t y = 0; y < 160; ++y) {
		const uint8_t *row = y < oy || y >= oy + nh ? 0 : rgb + ((y - oy) * h / nh) * w * 3;
		for (uint32_t x = 0; x < 160; ++x) {
			if (overlap && !(x & 15)) service();
			if (row && x >= ox && x < ox + nw) {
				const uint8_t *p = row + xs[x - ox] * 3;
				for (unsigned c = 0; c < 3; ++c)
					*out++ = (int8_t)((127u * p[c] + 127u) / 255u);
			} else {
				*out++ = 64;
				*out++ = 64;
				*out++ = 64;
			}
		}
	}
	event(PRE_END, frame);
}

static void decode_frame(const uint32_t *header, const uint32_t *frame, uint32_t i, int overlap)
{
	uint32_t local[7];
	memcpy(local, header, sizeof local);
	local[6] = frame[3];
	event(POST_BEGIN, i);
	det_postprocess_work(local, overlap ? service : 0);
	event(POST_END, i);
}

static void run_batch(const uint32_t *h)
{
	const uint32_t *frames = (const uint32_t *)h[2];
	const uint32_t *slots[2] = {(const uint32_t *)h[3], (const uint32_t *)h[4]};
	uint32_t count = h[1];
	int overlap = h[8] == 0;
	upload = ready_input = UINT32_MAX;
	if (!count) die("empty batch");

	*(volatile uint32_t *)0x20000008u = 0x8000fffeu;
	prepare(frames, slots[0][9], 0, 0);
	for (uint32_t i = 0; i < count; ++i) {
		const uint32_t *slot = slots[i & 1], *other = slots[(i + 1) & 1];
		if (!overlap && i)
			prepare(frames + i * 4, slot[9], i, 0);
		graph.h = slot;
		graph.frame = i;
		graph.op = graph.head = 0;
		graph.stage = INPUT;
		graph.device = NO_DEVICE;
		event(GRAPH_BEGIN, i);
		service();
		if (overlap) {
			if (i) {
				if (i + 1 < count) event(SLOT_WAIT, i + 1);
				decode_frame(other, frames + (i - 1) * 4, i - 1, 1);
				if (i + 1 < count) event(SLOT_RELEASE, i + 1);
			}
			if (i + 1 < count) {
				prepare(frames + (i + 1) * 4, other[9], i + 1, 1);
				if (graph.stage != FINISHED && graph.device != DEV_COPY) {
					upload = i + 1;
					event(UPLOAD_BEGIN, upload);
					det_copy_start(other[9], INPUT_BYTES, 1);
				}
			}
		}
		while (graph.stage != FINISHED || upload != UINT32_MAX) {
			det_wait_event();
			service();
		}
		if (!overlap || i + 1 == count)
			decode_frame(slot, frames + i * 4, i, 0);
	}
	*(volatile uint32_t *)0x20000008u = 0x0000fffeu;
}

int main(void)
{
	const uint32_t *h = (const uint32_t *)0x01008000u;

	if (h[0] == PIPE_MAGIC) {
		run_batch(h);
		*(volatile uint32_t *)0x20000004u = 1;
		return 0;
	}
	if (h[0] != 0x44455431u)
		die("graph magic");

	if (*(volatile uint32_t *)(DET_BASE + DET_REG_VERSION) != DET_VERSION)
		die("version");
	const uint32_t *ops = (const uint32_t *)h[2];
	uint32_t mode = h[3], profile = h[7];
	int whole = profile == 1 || profile == 3, per_layer = profile >= 2;
	det_set_polling(h[8] != 0);

	if (whole) {
		det_fence();
		*(volatile uint32_t *)0x20000008u = 0x8000fffeu;
	}

	for (uint32_t i = 0; i < h[1]; i++) {
		const uint32_t *o = ops + i * 24;
		uint32_t roi = per_layer ? 0x1000 + i : o[20];

		if (roi && (!whole || per_layer)) {
			det_fence();
			*(volatile uint32_t *)0x20000008u = 0x80000000u | roi;
		}

		int hardware = on_accelerator(o, mode);
		if (!hardware && mode != 2) {
			require_cpu_tensor(ops, o, o[1], mode);
			if (o[0] == 3)
				require_cpu_tensor(ops, o, o[2], mode);
		}

		if (o[0] == 1) {
			if (mode == 2)
				det_cpu_conv((const uint32_t *)o[14]);
			else {
				int e = det_conv(o[14]);

				if (e) {
					num((uint32_t)-e);
					die("conv");
				}
			}
		} else if (o[0] == 2)
			pool(o, mode != 2);
		else if (o[0] == 3)
			materialize(o);
		else if (o[0] == 4)
			slice(o);
		else if (o[0] == 5)
			upsample(o);
		else if (o[0] == 6 && mode != 2)
			concat_pool(o);
		else
			die("op");

		if (!hardware && mode != 2)
			copy_tensor(o[3], o[16], 1);

		uint32_t end_roi = per_layer ? roi : o[21];
		if (end_roi && (!whole || per_layer)) {
			det_fence();
			*(volatile uint32_t *)0x20000008u = end_roi;
		}
	}

	if (whole) {
		det_fence();
		*(volatile uint32_t *)0x20000008u = 0x0000fffeu;
	}

	// Verification and printing are outside all measurement regions.
	for (uint32_t i = 0; i < h[1]; i++) {
		const uint32_t *o = ops + i * 24;

		if (on_accelerator(o, mode))
			copy_tensor(o[3], o[16], 0);

		if (det_hash((const int8_t *)o[3], o[16]) != o[15]) {
			text("layer ");
			num(o[17]);
			die("hash");
		}

		text("LAYER ");
		num(o[17]);
		text(" PASS\n");
	}

	det_fence();
	*(volatile uint32_t *)0x20000008u = 0x8000fffdu;
	det_postprocess(h);
	det_fence();
	*(volatile uint32_t *)0x20000008u = 0x0000fffdu;
	text("DETECTION GRAPH PASS\n");
	*(volatile uint32_t *)0x20000004u = 1;

	for (;;) {
	}
}
